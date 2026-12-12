"""Linux USB/IP command adapter. Requires exclusive management of our host/busid pairs."""
import re
from dataclasses import dataclass, field
from pathlib import Path
from .common import command, address, busid

@dataclass(frozen=True)
class Attached:
    port: int
    host: str
    busid: str
    status: int
    signature: str
    enumerated: bool = field(default=True, compare=False)

class LinuxUsbip:
    def __init__(self, executable='/usr/sbin/usbip', sysfs='/sys/devices/platform/vhci_hcd.0',
                 records='/run/vhci_hcd', run=command):
        self.executable = executable
        self.sysfs, self.records, self.run = Path(sysfs), Path(records), run

    def is_enumerated(self, controller, local_bus):
        match = re.fullmatch(r'([1-9][0-9]*)-[1-9][0-9]*(?:\.[1-9][0-9]*)*', local_bus)
        if not match:
            return False
        node = controller / f'usb{match[1]}' / local_bus
        return (node / 'idVendor').is_file() and (node / 'idProduct').is_file()

    def snapshot(self):
        files = sorted(file for file in self.sysfs.glob('status*')
                       if re.fullmatch(r'status(?:\.[1-9][0-9]*)?', file.name))
        if not files:
            raise RuntimeError('找不到 vhci_hcd 状态；请安装匹配内核的 usbip 并执行 modprobe vhci-hcd')
        result = []
        for file in files:
            controller = self.sysfs.with_suffix(file.suffix) if file.suffix else self.sysfs
            for line in file.read_text().splitlines()[1:]:
                p = line.split()
                if len(p) < 6 or p[0] not in ('hs', 'ss'):
                    raise RuntimeError('不支持的 vhci status 格式，停止操作以保护其他 USB 设备')
                port, status = int(p[1]), int(p[2])
                if status == 4:  # VDEV_ST_NULL; port records can be stale after detach.
                    continue
                record = self.records / f'port{port}'
                if not record.exists():
                    # A killed usbip command can have written sysfs but not its record.
                    # Do not acknowledge cleanup or retry attach into an unknown state.
                    raise RuntimeError(f'vhci port {port} 已占用但缺少来源记录；停止操作。请核实 usbip port 和 sysfs，恢复该端口的记录或确认后手动解除')
                fields = record.read_text().split()
                if len(fields) != 3:
                    raise RuntimeError(f'无法解析 {record}')
                host, service, remote = fields
                if service != '3240':
                    continue
                signature = ':'.join(p[4:])  # devid, socket, local busid identify port reuse.
                enumerated = status == 6 and len(p) > 6 and self.is_enumerated(controller, p[6])
                result.append(Attached(port, address(host), busid(remote), status, signature, enumerated))
        return result

    def attach(self, host, remote):
        self.run([self.executable, 'attach', '--remote', address(host), '--busid', busid(remote)])

    def detach(self, item):
        # Recheck the exact kernel attachment immediately before detaching.
        if item in self.snapshot():
            # usbip detach requires udev to resolve every status-006 device before
            # it can write this attribute. A failed enumeration has no udev device.
            (self.sysfs / 'detach').write_text(f'{item.port}\n', encoding='ascii')
            # The kernel detaches asynchronously. Keep the source record while the
            # port is occupied so the next reconciliation can still verify ownership.
            # usbip attach overwrites stale records when it reuses a free port.
