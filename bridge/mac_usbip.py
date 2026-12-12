"""macOS USB discovery and the loopback-only usbipd-mac helper."""
import hashlib
import os
from pathlib import Path
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from .common import busid
from .topology import Port

HELPER_PORT = 3241
HELPER_NAME = 'usbipd-bridge-mac'


def helper_error(stdout, stderr, fallback):
    """Prefer the USB backend's message over unrelated dynamic-loader output."""
    diagnostics = [line.strip() for line in (*stdout.splitlines(), *stderr.splitlines())
                   if line.strip() and not line.startswith('objc[')]
    errors = list(dict.fromkeys(line for line in diagnostics
                                if line.startswith(('Cannot share ', 'Error:'))))
    return '\n'.join(errors or diagnostics[-3:])[-1200:] or fallback


def port_path(location):
    """Use the same IOKit locationID encoding as the pinned helper."""
    if type(location) is not int or not 0 <= location <= 0xFFFFFFFF:
        raise ValueError('无效的 macOS USB 端口位置')
    bus = location >> 24
    ports = [(location >> shift) & 15 for shift in range(20, -1, -4)]
    while ports and not ports[-1]:
        ports.pop()
    if not ports or len(ports) > 4 or 0 in ports:
        raise ValueError('此 USB Hub 层级不能由 macOS USB/IP 后端共享')
    return busid(f'{bus}-' + '.'.join(map(str, ports)))


def inventory(data):
    """Return currently addressable IOKit devices, excluding hubs."""
    devices = {}
    duplicates = set()
    if not isinstance(data, list):
        raise RuntimeError('无法读取 macOS USB 拓扑')
    for item in data:
        if not isinstance(item, dict) or item.get('bDeviceClass') == 9:
            continue
        if not all(type(item.get(key)) is int and 0 < item[key] <= 0xffff
                   for key in ('idVendor', 'idProduct')):
            continue
        try:
            bus = port_path(item.get('locationID'))
        except ValueError:
            continue
        entry = item.get('sessionID') or item.get('IORegistryEntryID')
        if type(entry) is not int or entry <= 0:
            continue
        if bus in devices:
            duplicates.add(bus)
        identity = f"iokit-{entry:x}-{item['idVendor']:04x}:{item['idProduct']:04x}"
        name = item.get('USB Product Name') or item.get('IORegistryEntryName') or 'USB 设备'
        devices[bus] = (identity, str(name))
    return {bus: data for bus, data in devices.items() if bus not in duplicates}


class MacBackend:
    """Run a dedicated helper with a private binding list for this GUI process."""
    def __init__(self, executable=None):
        local = Path.home() / 'Library/Application Support/USB Port Bridge/bin' / HELPER_NAME
        root = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[1]))
        bundled = root / 'vendor' / HELPER_NAME
        executable = executable or next((str(path) for path in (bundled, local)
                                         if path.is_file() and os.access(path, os.X_OK)), None)
        executable = executable or shutil.which(HELPER_NAME)
        if not executable:
            raise RuntimeError('没有找到 macOS USB 后端，请先运行 deploy/build-macos-backend.sh')
        self.executable = executable
        self.run_dir = None
        self.process = None

    def environment(self):
        # This separate executable uses system libraries, including Swift.
        env = {key: value for key, value in os.environ.items() if not key.startswith('DYLD_')}
        return {**env, 'USBIPD_BRIDGE_STATE_DIR': self.run_dir.name, 'USBIPD_LOG_LEVEL': 'error'}

    def start(self):
        # Keep the Unix socket name short enough for Darwin's sockaddr_un.
        self.run_dir = tempfile.TemporaryDirectory(prefix='upb-', dir='/tmp')
        with open(Path(self.run_dir.name) / 'backend.log', 'wb') as log:
            self.process = subprocess.Popen([self.executable, 'daemon', '--foreground'],
                                            env=self.environment(), stdout=log, stderr=log)
        control = Path(self.run_dir.name) / 'control.sock'
        until = time.monotonic() + 8
        while self.process.poll() is None and time.monotonic() < until:
            if control.exists():
                return
            time.sleep(0.05)
        log = (Path(self.run_dir.name) / 'backend.log').read_text(errors='replace')
        raise RuntimeError('macOS USB 后端启动失败：' + helper_error('', log, '未收到后端启动确认'))

    def connect(self):
        if self.process is None or self.process.poll() is not None:
            raise ConnectionError('macOS USB 后端已退出，请重新打开客户端')
        return socket.create_connection(('127.0.0.1', HELPER_PORT), timeout=3)

    def change(self, operation, bus):
        if self.process is None or self.process.poll() is not None:
            raise RuntimeError('macOS USB 后端已退出，请重新打开客户端')
        try:
            result = subprocess.run([self.executable, operation, busid(bus)],
                                    env=self.environment(), capture_output=True,
                                    encoding='utf-8', errors='replace', timeout=8, check=False)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError('macOS USB 后端命令超时') from exc
        if result.returncode:
            raise RuntimeError(helper_error(result.stdout, result.stderr,
                                            f'USB 后端退出码 {result.returncode}'))

    def close(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.run_dir:
            self.run_dir.cleanup()


class MacUsbip:
    def __init__(self, backend, discover=None):
        self.backend = backend
        self.discover = discover or self.read_iokit
        self.bound = {}
        self.ready = set()

    @staticmethod
    def read_iokit():
        try:
            output = subprocess.check_output(
                ['/usr/sbin/ioreg', '-a', '-r', '-d', '1', '-c', 'IOUSBDevice'], timeout=5)
            return inventory(plistlib.loads(output))
        except (subprocess.SubprocessError, plistlib.InvalidFileException) as exc:
            raise RuntimeError('无法读取 macOS USB 拓扑') from exc

    def scan(self):
        ports, rows = [], []
        for bus, (instance, name) in self.discover().items():
            alias = 'IOKIT:' + bus
            port = Port(hashlib.sha256(alias.encode()).hexdigest()[:32], [alias], alias)
            ports.append(port)
            rows.append({'port': port.key, 'aliases': port.aliases, 'label': alias,
                         'busid': bus, 'name': name, 'instance': instance})
        return ports, rows

    def force_bind(self, row):
        # The common controller calls this adapter hook before advertising a device.
        # macOS shares IOKit interfaces using the helper's ordinary bind operation.
        bus, instance = row['busid'], row['instance']
        if self.bound.get(bus) == instance and bus in self.ready:
            return
        current = self.discover().get(bus)
        if current is None or current[0] != instance:
            raise RuntimeError('USB 设备已变化，等待重新枚举')
        if bus in self.bound:
            self.ready.discard(bus)
            self.backend.change('unbind', bus)
            del self.bound[bus]
        # Journal the intent even if a timed-out helper has already bound the device.
        self.bound[bus] = instance
        self.backend.change('bind', bus)
        current = self.discover().get(bus)
        if current is None or current[0] != instance:
            self.backend.change('unbind', bus)
            del self.bound[bus]
            raise RuntimeError('绑定时 USB 设备发生变化')
        self.ready.add(bus)

    def cleanup(self, keep):
        for bus, instance in list(self.bound.items()):
            if instance not in keep:
                self.ready.discard(bus)
                self.backend.change('unbind', bus)
                del self.bound[bus]
