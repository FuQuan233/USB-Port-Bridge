"""Single-worker client controller. The UI submits commands to the worker."""
import copy
import queue
import threading
import time
import uuid
from . import __version__
from .common import address, atomic_json, load_json

def new_config(client_prefix='win'):
    return {'version': 1, 'client_id': client_prefix + '_' + uuid.uuid4().hex[:16], 'revision': 0,
            'servers': {}, 'rules': {}, 'owned': {}}

class Controller:
    def __init__(self, path, adapter_factory, transport=None, client_prefix='win'):
        self.path = path
        self.cfg = load_json(path, None) or new_config(client_prefix)
        if self.cfg.get('version') != 1:
            raise RuntimeError('不支持的配置版本')
        for server in self.cfg.get('servers', {}).values():
            server.pop('token', None)
            server.pop('windows_host', None)
        for rule in self.cfg.get('rules', {}).values():
            rule.pop('force_instances', None)
        self.save()
        self.adapter = adapter_factory(self.cfg, self.save)
        from .socket_transport import SocketTransport
        self.transport = transport or SocketTransport()
        self.commands, self.updates = queue.Queue(), queue.Queue(maxsize=2)
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.exports, self.absent_since = {}, {}
        self.clock = time.monotonic
        self.reenumeration_grace = 1.5
        self.notifications = None
        self.notification_error = ''
        self.rows, self.ports, self.states, self.server_states = [], [], {}, {}
        self.previous, self.epochs = {}, {}
        self.error = ''
        self.action_error = ''

    def save(self):
        atomic_json(self.path, self.cfg)

    def submit(self, op, **args):
        self.commands.put((op, args))
        self.wake_event.set()

    def notify_device_change(self, _instance, _action):
        # usbipd's own claim/release cycles generate the same notifications.
        self.wake_event.set()

    def start_notifications(self, factory=None):
        if self.notifications:
            return
        try:
            if factory is None:
                from .device_events import DeviceNotifications
                factory = DeviceNotifications
            self.notifications = factory(self.notify_device_change)
        except Exception as exc:
            self.notification_error = str(exc)

    def apply_commands(self):
        while True:
            try:
                op, a = self.commands.get_nowait()
            except queue.Empty:
                break
            try:
                if op == 'server':
                    sid = a.get('id') or uuid.uuid4().hex
                    old = self.cfg['servers'].get(sid)
                    server = {k: a[k].strip() for k in ('name', 'host')}
                    server['host'] = address(server['host'])
                    server['port'] = int(a['port'])
                    if not server['name'] or not 1 <= server['port'] <= 65535:
                        raise ValueError('名称不能为空，端口须为 1–65535')
                    if ':' in server['host']:
                        raise ValueError('此版本请使用 IPv4 地址')
                    if old and any(sid in [r['target'], *r['cleanup']] for r in self.cfg['rules'].values()):
                        if any(old[k] != server[k] for k in ('host', 'port')):
                            raise ValueError('该服务器仍有关联规则；请先移除规则并等远端清理后再修改地址')
                    self.cfg['servers'][sid] = server
                elif op == 'delete_server':
                    sid = a['id']
                    if any(sid in [r['target'], *r['cleanup']] for r in self.cfg['rules'].values()):
                        raise ValueError('服务器仍有关联规则，请先移除映射并等待清理完成')
                    del self.cfg['servers'][sid]
                    self.server_states.pop(sid, None)
                elif op == 'map':
                    key, target = a['port'], a['target']
                    port = next((p for p in self.ports if p.key == key and p.supported), None)
                    if not port or target not in self.cfg['servers']:
                        raise ValueError('端口拓扑已变化或服务器不存在，请刷新后重试')
                    rule = self.cfg['rules'].get(key)
                    if not rule:
                        self.cfg['rules'][key] = {'id': uuid.uuid4().hex, 'target': target, 'cleanup': [],
                                                  'aliases': port.aliases, 'label': port.label, 'removing': False}
                    elif target != rule['target'] or rule['removing']:
                        if rule['target'] not in rule['cleanup']:
                            rule['cleanup'].append(rule['target'])
                        rule['target'], rule['removing'] = target, False
                elif op == 'remove':
                    rule = self.cfg['rules'][a['port']]
                    rule['removing'] = True
                    if rule['target'] not in rule['cleanup']:
                        rule['cleanup'].append(rule['target'])
                elif op == 'force':
                    rule = self.cfg['rules'].get(a['port'])
                    row = next((r for r in self.rows if r.get('port') == a['port']
                                and r.get('instance') == a['instance']), None)
                    if not rule or rule['removing'] or not row:
                        raise ValueError('请先建立映射，并选择当前插口上的设备')
                    if rule.get('force_pending'):
                        raise ValueError('强制绑定正在处理中')
                    if row.get('raw', {}).get('IsForced'):
                        raise ValueError('该设备已经处于强制绑定状态')
                    rule['force_pending'] = True
                    if rule['target'] not in rule['cleanup']:
                        rule['cleanup'].append(rule['target'])
                elif op.startswith('demo_') and hasattr(self.adapter, 'demo'):
                    self.adapter.demo(op)
                elif op != 'retry':
                    raise ValueError('未知操作')
                self.error = ''
                self.action_error = ''
                self.save()
            except Exception as exc:
                self.error = str(exc)
                self.action_error = self.error

    def sync(self, sid, devices):
        self.cfg['revision'] += 1
        self.save()  # Never reuse an acknowledged revision after restart.
        reply = self.transport.sync(self.cfg['servers'][sid], self.cfg['client_id'],
                                    {'revision': self.cfg['revision'], 'devices': devices})
        self.server_states[sid] = '在线' + (f" · {reply['error']}" if reply.get('error') else '')
        return reply

    def tick(self):
        self.error = self.action_error
        self.apply_commands()
        self.states = {}
        try:
            self.ports, self.rows = self.adapter.scan()
            scan_ok = True
        except Exception as exc:
            self.rows, scan_ok = [], False
            self.error = str(exc)
        by_port = {}
        for row in self.rows:
            if row.get('port'):
                by_port.setdefault(row['port'], []).append(row)
        # Epoch changes for a device replacement, bus renumber or an observed absence.
        now = self.clock()
        moved = {key for key, cached in self.exports.items() if any(
            r.get('instance') == cached['instance'] and r.get('port') and r['port'] != key for r in self.rows)}
        for key in self.cfg['rules']:
            if by_port.get(key):
                self.absent_since.pop(key, None)
            elif key in self.exports:
                self.absent_since.setdefault(key, now)
        current = {k: '|'.join(sorted(r['instance'] + ':' + r['busid'] for r in rows))
                   for k, rows in by_port.items()}
        for key, since in self.absent_since.items():
            if key not in moved and key in self.previous and now - since < self.reenumeration_grace:
                current.setdefault(key, self.previous[key])
        for key, value in current.items():
            if self.previous.get(key) != value:
                self.epochs[key] = uuid.uuid4().hex
        self.previous = current
        desired = {sid: [] for sid in self.cfg['servers']}
        keep = set()
        holding = set()
        for key, rule in list(self.cfg['rules'].items()):
            if rule['cleanup'] or rule['removing']:
                self.states[key] = '等待旧服务器确认解除'
                continue
            rows = by_port.get(key, [])
            port = next((p for p in self.ports if p.key == key), None)
            if not scan_ok:
                self.states[key] = '枚举失败，暂停导出'
            elif not port or not port.supported:
                self.states[key] = '等待原 hub / connector 拓扑恢复（不自动改绑）'
            elif not rows:
                self.states[key] = '等待插入设备 · 规则保留'
                cached = self.exports.get(key)
                if (cached and key not in moved and cached['target'] == rule['target'] and
                        now - self.absent_since.get(key, now) < self.reenumeration_grace):
                    # Keep the same request during usbipd's own brief port cycle.
                    # A real unplug is also detected by the USB data connection
                    # and Linux kernel; it does not require inventing a new epoch.
                    desired[rule['target']].append(cached['device'])
                    keep.add(cached['instance'])
                    holding.add(key)
                    self.states[key] = '等待插入设备 / 重枚举 · 暂时保留挂接'
            elif len(rows) != 1:
                self.states[key] = '同一 connector 出现多个设备，停止导出'
            else:
                row = rows[0]
                pending = rule.get('force_pending')
                try:
                    raw = row.get('raw', {})
                    if not raw.get('IsForced') and raw.get('PersistedGuid') and not pending:
                        # Upgrade an ordinary binding after the remote attachment
                        # is gone. This policy follows the physical connector.
                        rule['force_pending'] = True
                        rule['cleanup'].append(rule['target'])
                        self.save()
                        self.states[key] = '等待解除旧挂接后强制绑定'
                        continue
                    self.adapter.force_bind(row)
                    if pending:
                        rule.pop('force_pending', None)
                        self.action_error = ''
                        self.error = ''
                        self.save()
                    keep.add(row['instance'])
                    desired[rule['target']].append({'rule': rule['id'], 'busid': row['busid'],
                                                    'incarnation': self.epochs[key]})
                    self.exports[key] = {'target': rule['target'], 'instance': row['instance'],
                                         'device': desired[rule['target']][-1]}
                    self.states[key] = '等待远端挂接'
                except Exception as exc:
                    self.states[key] = '共享失败：' + str(exc)
                    if pending:
                        self.action_error = '强制绑定失败：' + str(exc)
                        self.error = self.action_error
        replies = {}
        # This worker never overlaps requests. A late request cannot race a newer generation.
        for sid in self.cfg['servers']:
            try:
                reply = self.sync(sid, desired[sid])
                replies[sid] = reply
                for key, rule in self.cfg['rules'].items():
                    if rule['target'] != sid or rule['cleanup'] or rule['removing']:
                        continue
                    wanted = next((d for d in desired[sid] if d['rule'] == rule['id']), None)
                    if wanted:
                        actual = [d for d in reply['actual'] if all(d.get(k) == v for k, v in wanted.items())]
                        if actual and key not in holding:
                            self.states[key] = '已挂接' if actual[0]['status'] == 'attached' else '挂接中'
                        if rule['id'] in reply.get('errors', {}):
                            self.states[key] = '远端错误：' + reply['errors'][rule['id']]
            except Exception as exc:
                self.server_states[sid] = '离线 / 错误：' + str(exc)
                for key, rule in self.cfg['rules'].items():
                    if rule['target'] == sid:
                        self.states[key] = '等待网络恢复 · ' + str(exc)
        for key, rule in list(self.cfg['rules'].items()):
            for sid in list(rule['cleanup']):
                reply = replies.get(sid)
                if reply and not reply.get('error') and not any(d['rule'] == rule['id'] for d in reply['actual']):
                    rule['cleanup'].remove(sid)
                    self.save()
            if rule['removing'] and not rule['cleanup']:
                del self.cfg['rules'][key]
                self.exports.pop(key, None)
                self.absent_since.pop(key, None)
                self.save()
        # Preserve a current binding until old remote state is acknowledged, to make transfer orderly.
        for key, rule in self.cfg['rules'].items():
            if rule['cleanup']:
                keep.update(r['instance'] for r in by_port.get(key, []))
        try:
            self.adapter.cleanup(keep)
        except Exception as exc:
            self.error = '本地共享清理失败（需管理员权限）：' + str(exc)
        snapshot = {'cfg': copy.deepcopy(self.cfg), 'rows': copy.deepcopy(self.rows),
                    'states': dict(self.states), 'servers': dict(self.server_states), 'error': self.error}
        from pathlib import Path
        status_path = Path(self.path).with_name(Path(self.path).stem + '-status.json')
        atomic_json(status_path, {'version': __version__, 'updated': time.time(), 'servers': self.server_states,
                                  'rules': self.states, 'error': self.error,
                                  'persistent_bindings': True,
                                  'device_notifications': bool(self.notifications and self.notifications.active),
                                  'notification_error': self.notification_error})
        if self.updates.full():
            try:
                self.updates.get_nowait()
            except queue.Empty:
                pass
        self.updates.put_nowait(snapshot)
        return snapshot

    def run(self):
        while not self.stop_event.is_set():
            self.wake_event.clear()  # Events during a tick remain set for the next pass.
            try:
                self.tick()
            except Exception as exc:
                self.error = str(exc)
            # Notifications/commands wake immediately; polling covers missed events
            # and devices that were not ready at their initial enumeration event.
            self.wake_event.wait(1)

    def shutdown(self):
        # Stop renewing remote leases. Rules persist for next launch.
        self.stop_event.set()
        self.wake_event.set()
        if self.notifications:
            try:
                self.notifications.close()
            except Exception:
                pass
        if hasattr(self.transport, 'close'):
            self.transport.close()

class DemoAdapter:
    """Explicit simulation mode: never loads USB drivers or opens the network."""
    def __init__(self, cfg, save):
        from .topology import Port
        self.port = Port('demo-connector', ['PCIROOT(DEMO)#USBROOT(0)|PORT:1',
                                             'PCIROOT(DEMO)#USBROOT(0)|PORT:5'], '演示物理插口 1（USB2 + USB3）')
        self.present, self.mode = True, 0
    def scan(self):
        rows = [{'port': self.port.key, 'aliases': self.port.aliases, 'label': self.port.label,
                 'busid': '1-1' if not self.mode else '1-5', 'instance': 'demo-device-' + str(self.mode),
                 'name': '模拟 USB 设备 ' + str(self.mode + 1), 'error': '',
                 'raw': {'IsForced': ('demo-device-' + str(self.mode)) in getattr(self, 'forced_instances', set())}}] if self.present else []
        return [self.port], rows
    def ensure_bound(self, row):
        pass
    def cleanup(self, keep):
        pass
    def force_bind(self, row):
        if row['instance'] in getattr(self, 'forced_instances', set()):
            return
        self.force_calls = getattr(self, 'force_calls', 0) + 1
        if not hasattr(self, 'forced_instances'):
            self.forced_instances = set()
        self.forced_instances.add(row['instance'])
    def demo(self, op):
        if op == 'demo_plug':
            self.present = not self.present
        elif op == 'demo_swap':
            self.present, self.mode = True, 1 - self.mode

class DemoTransport:
    def sync(self, server, client, body):
        return {'revision': body['revision'], 'actual': [{**d, 'status': 'attached', 'port': i}
                for i, d in enumerate(body['devices'])], 'errors': {}, 'error': '', 'lease_seconds': 30}
