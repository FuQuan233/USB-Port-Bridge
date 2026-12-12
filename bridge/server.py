"""Socket desired-state coordinator; one serialized worker owns USB/IP mutations."""
import argparse
import logging
import signal
import threading
import time
from .common import atomic_json, load_json, identifier, address, busid
from .linux_usbip import LinuxUsbip

LOG = logging.getLogger('usb-port-bridge')

class State:
    def __init__(self, path, clients, adapter, clock=time.monotonic, lease=30):
        self.path, self.clients, self.adapter, self.clock, self.lease = path, clients, adapter, clock, lease
        self.lock = threading.RLock()
        self.data = load_json(path, {'clients': {}, 'claims': {}})
        self.deadlines = {}  # After restart, old desires have no valid lease.
        self.errors = {}
        self.global_error = ''
        self.failures = {}
        self.enumerating = {}

    def save(self):
        atomic_json(self.path, self.data)

    def accept(self, client, body):
        if not isinstance(body, dict) or set(body) != {'revision', 'devices'}:
            raise ValueError('Expected revision and devices')
        rev, devices = body['revision'], body['devices']
        if type(rev) is not int or not 0 < rev < 2**63 or not isinstance(devices, list) or len(devices) > 64:
            raise ValueError('Invalid revision or devices')
        normalized, seen, buses = [], set(), set()
        for d in devices:
            if not isinstance(d, dict) or set(d) != {'rule', 'busid', 'incarnation'}:
                raise ValueError('Invalid device')
            item = {'rule': identifier(d['rule']), 'busid': busid(d['busid']),
                    'incarnation': identifier(d['incarnation'])}
            if item['rule'] in seen or item['busid'] in buses:
                raise ValueError('Duplicate rule or busid')
            seen.add(item['rule']); buses.add(item['busid']); normalized.append(item)
        normalized.sort(key=lambda x: x['rule'])
        with self.lock:
            old = self.data['clients'].get(client, {'revision': 0})
            if rev < old['revision'] or (rev == old['revision'] and normalized != old.get('devices')):
                raise ValueError('Stale/conflicting revision; restore original client state or rotate client ID')
            self.data['clients'][client] = {'revision': rev, 'devices': normalized}
            self.save()  # Persist revision before accepting any side effect.
            self.deadlines[client] = self.clock() + self.lease
            # Sync replies describe freshly reconciled kernel state, not queued work.
            self.reconcile()
            return self.report(client)

    def wanted(self):
        desired = {}
        for client, spec in self.data['clients'].items():
            if client not in self.clients or self.deadlines.get(client, 0) <= self.clock():
                continue
            for d in spec['devices']:
                key = self.clients[client]['windows_host'] + '|' + d['busid']
                if key in desired:
                    raise RuntimeError('Conflicting ownership of a Windows busid')
                desired[key] = {'client': client, **d}
        return desired

    def retry_later(self, key, device, message):
        previous = self.failures.get(key)
        count = previous[2] + 1 if previous and previous[0] == device else 1
        self.errors[device['rule']] = message
        self.failures[key] = (device, self.clock() + min(30, 2 ** min(count, 5)), count, message)

    def reconcile(self):
        with self.lock:
            self.errors = {}
            self.global_error = ''
            # Bound work per pass so one unreachable export cannot starve all leases.
            budget = time.monotonic() + 3
            try:
                desired = self.wanted()
                attached = self.adapter.snapshot()
                # Remove expired, changed-mode, removed and migrated attachments first.
                for key, claim in list(self.data['claims'].items()):
                    matches = [a for a in attached if a.host + '|' + a.busid == key]
                    pending = any(a.status in (5, 6) and not (a.status == 6 and a.enumerated)
                                  for a in matches)
                    expired = False
                    if pending:
                        deadline = self.enumerating.setdefault(key, self.clock() + 15)
                        expired = self.clock() >= deadline
                    else:
                        self.enumerating.pop(key, None)
                    if desired.get(key) != claim or any(a.status not in (5, 6) for a in matches) or expired:
                        for a in matches:
                            self.adapter.detach(a)
                        remaining = self.adapter.snapshot()
                        if any(a.host + '|' + a.busid == key for a in remaining):
                            raise RuntimeError('等待内核解除旧挂接')
                        del self.data['claims'][key]
                        self.enumerating.pop(key, None)
                        if expired and desired.get(key) == claim:
                            self.retry_later(key, claim, 'Linux 未能在 15 秒内枚举 USB 设备，已解除并等待重试')
                        self.save()
                        if time.monotonic() >= budget:
                            return
                # Never replay an event: recompute live lease after potentially slow detach.
                desired = self.wanted()
                for key, d in desired.items():
                    if time.monotonic() >= budget:
                        return
                    try:
                        live = [a for a in self.adapter.snapshot() if a.host + '|' + a.busid == key]
                        if live and key not in self.data['claims']:
                            raise RuntimeError('设备已由外部 usbip 命令挂接，请先手动解除')
                        if len(live) > 1:
                            raise RuntimeError('发现重复挂接，停止导入')
                        if not live:
                            failure = self.failures.get(key)
                            if failure and failure[0] == d and self.clock() < failure[1]:
                                self.errors[d['rule']] = failure[3]
                                continue
                            self.data['claims'][key] = d
                            self.save()  # Write-ahead ownership survives attach/crash/timeout.
                            if self.deadlines.get(d['client'], 0) <= self.clock():
                                continue
                            self.adapter.attach(self.clients[d['client']]['windows_host'], d['busid'])
                        if live and all(a.status == 6 and a.enumerated for a in live):
                            self.failures.pop(key, None)
                    except Exception as exc:
                        self.retry_later(key, d, str(exc))
                self.global_error = ''
            except Exception as exc:
                self.global_error = str(exc)
                LOG.warning('reconcile: %s', exc)

    def report(self, client):
        live = self.adapter.snapshot()  # Failure must not acknowledge cleanup.
        claims = self.data['claims']
        actual = []
        for a in live:
            d = claims.get(a.host + '|' + a.busid)
            if d and d['client'] == client:
                actual.append({**d, 'port': a.port,
                               'status': 'attached' if a.status == 6 and a.enumerated else 'pending'})
        return {'revision': self.data['clients'].get(client, {}).get('revision', 0),
                'actual': actual, 'errors': self.errors, 'error': self.global_error, 'lease_seconds': self.lease}

def main():
    parser = argparse.ArgumentParser(description='USB Port Bridge Linux service')
    parser.add_argument('--config', default='/etc/usb-port-bridge/server.json')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    cfg = load_json(args.config)
    if not cfg:
        parser.error('请先创建 server.json，参见 deploy/server.example.json')
    listen = address(cfg['listen'])
    if ':' in listen:
        parser.error('此版本 Socket 监听使用 IPv4 地址')
    adapter = LinuxUsbip(cfg.get('usbip', '/usr/sbin/usbip'))
    # Hold a Linux advisory lock for the complete service lifetime, before cleanup.
    import fcntl
    from pathlib import Path
    state_path = Path(cfg.get('state', '/var/lib/usb-port-bridge/state.json'))
    state_path.parent.mkdir(parents=True, exist_ok=True)
    instance_lock = open(str(state_path) + '.lock', 'a')
    try:
        fcntl.flock(instance_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        parser.error('此状态文件已有运行中的服务实例')
    adapter.snapshot()  # Fail fast on missing module or incompatible status format.
    state = State(state_path, {}, adapter)
    from .socket_server import SocketService
    service = SocketService(state, listen, int(cfg.get('port', 8787)))
    state.reconcile()  # Clean crash leftovers; desires need a fresh live socket.
    stopping = threading.Event()
    def worker():
        while not stopping.wait(1):
            state.reconcile()
    threading.Thread(target=worker, daemon=True).start()
    def stop(*_):
        stopping.set()
        service.close()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        LOG.info('Socket v3 listening on %s:%s (no token or source IP restrictions)', *service.address)
        service.run()
    finally:
        stopping.set()
        with state.lock:
            state.deadlines.clear()
            state.reconcile()
        service.close()

if __name__ == '__main__':
    main()
