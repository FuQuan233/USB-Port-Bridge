"""Linux USB/IP command adapter. Requires exclusive management of our host/busid pairs."""
from dataclasses import dataclass
from pathlib import Path
from .common import command, address, busid

@dataclass(frozen=True)
class Attached:
    port: int
    host: str
    busid: str
    status: int
    signature: str

class LinuxUsbip:
    def __init__(self, executable='/usr/sbin/usbip', sysfs='/sys/devices/platform/vhci_hcd.0',
                 records='/run/vhci_hcd', run=command):
        self.executable = executable
        self.sysfs, self.records, self.run = Path(sysfs), Path(records), run

    def snapshot(self):
        files = sorted(self.sysfs.glob('status*'))
        if not files:
            raise RuntimeError('找不到 vhci_hcd 状态；请安装匹配内核的 usbip 并执行 modprobe vhci-hcd')
        result = []
        for file in files:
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
                result.append(Attached(port, address(host), busid(remote), status, signature))
        return result

    def attach(self, host, remote):
        self.run([self.executable, 'attach', '--remote', address(host), '--busid', busid(remote)])

    def detach(self, item):
        # Recheck the exact kernel attachment immediately before detaching.
        if item in self.snapshot():
            self.run([self.executable, 'detach', '--port', str(item.port)])
