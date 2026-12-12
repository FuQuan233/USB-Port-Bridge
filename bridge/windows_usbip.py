import json
import os
import uuid
from .common import command, busid
from .topology import WindowsTopology

class WindowsUsbip:
    def __init__(self, cfg, save):
        self.cfg, self.save = cfg, save
        self.topology = WindowsTopology()
        from .bootstrap import find_usbipd
        self.exe = find_usbipd() or os.path.join(os.environ.get('ProgramFiles', 'C:\\Program Files'), 'usbipd-win', 'usbipd.exe')
        self.devices = []

    def state(self):
        value = json.loads(command([self.exe, 'state']))
        if not isinstance(value.get('Devices'), list):
            raise RuntimeError('不支持的 usbipd state 格式，请安装 usbipd-win 5.x')
        return value['Devices']

    def scan(self):
        ports = self.topology.scan()
        self.devices = self.state()
        rows = []
        learned = False
        for d in self.devices:
            if not d.get('BusId'):
                continue
            try:
                port = self.topology.device_port(d)
                if d['InstanceId'] in self.cfg.get('owned', {}):
                    journal = self.cfg.setdefault('owned_ports', {})
                    if journal.get(d['InstanceId']) != port.key and port.key in self.cfg.get('rules', {}):
                        journal[d['InstanceId']] = port.key
                        learned = True
                rows.append({'port': port.key, 'aliases': port.aliases, 'label': port.label,
                             'busid': busid(d['BusId']), 'name': d['Description'],
                             'instance': d['InstanceId'], 'raw': d, 'error': ''})
            except (RuntimeError, ValueError) as exc:
                rows.append({'port': '', 'busid': d['BusId'], 'name': d['Description'], 'error': str(exc)})
        if learned:
            self.save()
        return ports, rows

    def ensure_bound(self, row, force=False):
        owned = self.cfg.setdefault('owned', {})
        instance = row['instance']
        before = self.state()
        d = next((x for x in before if x['InstanceId'] == instance and x.get('BusId') == row['busid']), None)
        if not d or self.topology.device_port(d).key != row['port']:
            raise RuntimeError('共享前设备拓扑已变化，等待重新枚举')
        if instance.upper().startswith('USB\\VID_0000&PID_0002\\'):
            raise RuntimeError('设备描述符请求失败，等待 Windows 正确枚举；暂停驱动切换')
        if d.get('PersistedGuid'):
            if instance not in owned:
                raise RuntimeError('设备已由其他工具共享；请先 usbipd unbind，再由本程序管理')
            guid = str(uuid.UUID(d['PersistedGuid']))
            if owned[instance] != guid:
                owned[instance] = guid
                self.save()
            if self.cfg.setdefault('owned_ports', {}).get(instance) != row['port']:
                self.cfg['owned_ports'][instance] = row['port']
                self.save()
            if not force or d.get('IsForced'):
                return
        # Persist the bind intent before running usbipd, so a crash can recover ownership.
        owned.setdefault(instance, None)
        self.cfg.setdefault('owned_ports', {})[instance] = row['port']
        self.save()
        command([self.exe, 'bind', *(['--force'] if force else []), '--busid', busid(row['busid'])])
        after = self.state()
        # A plug/swap can happen during bind. Journal any newly bound occupant of the
        # selected logical bus; the next scan will validate its physical connector.
        previous_guids = {x.get('PersistedGuid') for x in before if x.get('PersistedGuid')}
        for item in after:
            if item.get('BusId') == row['busid'] and item.get('PersistedGuid') and item['PersistedGuid'] not in previous_guids:
                owned[item['InstanceId']] = str(uuid.UUID(item['PersistedGuid']))
        self.save()
        fresh = next((x for x in after if x['InstanceId'] == instance and x.get('BusId') == row['busid']), None)
        if not fresh or not fresh.get('PersistedGuid'):
            raise RuntimeError('共享后设备变化，等待下一轮核对')
        owned[instance] = str(uuid.UUID(fresh['PersistedGuid']))
        self.save()
        if self.topology.device_port(fresh).key != row['port']:
            raise RuntimeError('共享后设备拓扑已变化，等待重新枚举')
        if force and not fresh.get('IsForced'):
            raise RuntimeError('强制绑定后驱动尚未就绪，等待重试')

    def cleanup(self, keep):
        """Keep persistent bindings while their physical connector rule exists."""
        owned = self.cfg.setdefault('owned', {})
        journal = self.cfg.setdefault('owned_ports', {})
        rules = self.cfg.get('rules', {})
        devices = self.state() if owned else []
        existing = {d.get('PersistedGuid') for d in devices if d.get('PersistedGuid')}
        for instance in list(owned):
            if instance in keep:
                continue
            d = next((x for x in devices if x['InstanceId'] == instance), None)
            if rules:
                if d and d.get('BusId'):
                    try:
                        current_port = self.topology.device_port(d).key
                    except (RuntimeError, ValueError):
                        # Transient PnP/topology failure must not restore the driver.
                        continue
                    if current_port in rules:
                        if journal.get(instance) != current_port:
                            journal[instance] = current_port
                            self.save()
                        continue
                    if d.get('ClientIPAddress'):
                        # A moved device can still have an old remote attachment.
                        continue
                elif journal.get(instance) in rules or instance not in journal:
                    # Legacy absent entries have no reliable port identity yet.
                    # Retain them until seen again or all rules are removed.
                    continue
            guid = owned[instance] or (d.get('PersistedGuid') if d else None)
            if guid and guid in existing:
                command([self.exe, 'unbind', '--guid', str(uuid.UUID(guid))])
            del owned[instance]
            journal.pop(instance, None)
            self.save()

    def force_bind(self, row):
        # Every occupant of a mapped physical connector uses the forced driver.
        self.ensure_bound(row, force=True)
