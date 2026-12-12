"""Windows cfgmgr32 + documented hub IOCTL connector topology. No serial/VID/PID identity."""
import ctypes as C
from ctypes import wintypes as W
import hashlib
import os
import re
import struct
import uuid
from dataclasses import dataclass, field

class GUID(C.Structure):
    _fields_ = [('raw', C.c_ubyte * 16)]
    @classmethod
    def of(cls, value):
        return cls((C.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le))

class DEVPROPKEY(C.Structure):
    _fields_ = [('fmtid', GUID), ('pid', W.DWORD)]

HUB = GUID.of('f18a0e88-c30c-11d0-8815-00a0c906bed8')
LOCATION_PATHS = DEVPROPKEY(GUID.of('a45c254e-df1c-4efd-8020-67d146a850e0'), 37)
INSTANCE_ID = DEVPROPKEY(GUID.of('78c34fc8-104a-4aca-9ea4-524d52996e57'), 256)

def normalize_link(path):
    return path.lower().removeprefix('\\\\?\\').removeprefix('\\??\\')

@dataclass
class Port:
    key: str
    aliases: list
    label: str
    supported: bool = True
    reason: str = ''

def connector_groups(nodes):
    """Pure graph reducer; nodes key=(hub location path, port). Missing peers fail closed."""
    visited, result = set(), {}
    adjacency = {key: set(n['peers']) for key, n in nodes.items()}
    for key, peers in list(adjacency.items()):
        for peer in peers:
            if peer in adjacency:
                adjacency[peer].add(key)
    for start in nodes:
        if start in visited:
            continue
        stack, group = [start], set()
        while stack:
            item = stack.pop()
            if item in group:
                continue
            group.add(item)
            stack.extend(adjacency.get(item, set()) - group)
        visited.update(group)
        aliases = sorted(f'{hub}|PORT:{port}' for hub, port in group)
        supported = all(item in nodes and nodes[item]['ok'] for item in group)
        reason = '; '.join(sorted({nodes[i]['reason'] for i in group if i in nodes and nodes[i]['reason']}))
        if any(i not in nodes for i in group):
            reason = 'companion hub 不可识别，无法保证物理插口身份'
        key = hashlib.sha256('\n'.join(aliases).encode()).hexdigest()[:32]
        port = Port(key, aliases, ' / '.join(aliases), supported, reason)
        for item in group:
            result[item] = port
    return result

class WindowsTopology:
    def __init__(self):
        if os.name != 'nt':
            raise RuntimeError('Windows topology is only available on Windows')
        self.cm = C.WinDLL('cfgmgr32', use_last_error=True)
        self.k = C.WinDLL('kernel32', use_last_error=True)
        # Declare pointer-sized types explicitly; Python defaults truncate 64-bit handles.
        self.k.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
        self.k.CreateFileW.restype = W.HANDLE
        self.k.CloseHandle.argtypes = [W.HANDLE]
        self.k.DeviceIoControl.argtypes = [W.HANDLE, W.DWORD, C.c_void_p, W.DWORD,
                                          C.c_void_p, W.DWORD, C.POINTER(W.DWORD), C.c_void_p]
        self.cm.CM_Locate_DevNodeW.argtypes = [C.POINTER(W.DWORD), W.LPWSTR, W.DWORD]
        self.cm.CM_Get_Parent.argtypes = [C.POINTER(W.DWORD), W.DWORD, W.DWORD]
        self.cm.CM_Get_Device_IDW.argtypes = [W.DWORD, W.LPWSTR, W.ULONG, W.ULONG]
        self.cm.CM_Get_DevNode_PropertyW.argtypes = [W.DWORD, C.POINTER(DEVPROPKEY), C.POINTER(W.ULONG),
                                                    C.c_void_p, C.POINTER(W.ULONG), W.ULONG]
        self.cm.CM_Get_Device_Interface_PropertyW.argtypes = [W.LPCWSTR, C.POINTER(DEVPROPKEY),
                                                             C.POINTER(W.ULONG), C.c_void_p,
                                                             C.POINTER(W.ULONG), W.ULONG]
        self.cm.CM_Get_Device_Interface_List_SizeW.argtypes = [C.POINTER(W.ULONG), C.POINTER(GUID), W.LPCWSTR, W.ULONG]
        self.cm.CM_Get_Device_Interface_ListW.argtypes = [C.POINTER(GUID), W.LPCWSTR, W.LPWSTR, W.ULONG, W.ULONG]
        self.cm.CM_Get_DevNode_Registry_PropertyW.argtypes = [W.DWORD, W.ULONG, C.POINTER(W.ULONG),
                                                            C.c_void_p, C.POINTER(W.ULONG), W.ULONG]

    def locate(self, instance):
        node = W.DWORD()
        if not instance or self.cm.CM_Locate_DevNodeW(C.byref(node), instance, 0):
            raise RuntimeError('设备节点已消失')
        return node.value

    def property(self, target, key, interface=False):
        buffer = C.create_string_buffer(16384)
        size, kind = W.ULONG(len(buffer)), W.ULONG()
        func = self.cm.CM_Get_Device_Interface_PropertyW if interface else self.cm.CM_Get_DevNode_PropertyW
        rc = func(target, C.byref(key), C.byref(kind), buffer, C.byref(size), 0)
        if rc:
            raise RuntimeError(f'Windows 拓扑属性不可用 (CM={rc})')
        return buffer.raw[:size.value].decode('utf-16-le').rstrip('\0').split('\0')

    def location(self, node):
        paths = self.property(node, LOCATION_PATHS)
        # A complete location path anchors the connector to the host's PCI/USB topology.
        paths = [p.upper() for p in paths if 'USBROOT(' in p.upper()]
        if not paths:
            raise RuntimeError('hub 未提供稳定 USB LocationPaths')
        return sorted(paths)[0]

    def ioctl(self, handle, function, data=b'', size=8192):
        buffer = C.create_string_buffer(size)
        buffer[:len(data)] = data
        returned = W.DWORD()
        code = (0x22 << 16) | (function << 2)
        if not self.k.DeviceIoControl(handle, code, buffer, size, buffer, size, C.byref(returned), None):
            raise C.WinError(C.get_last_error())
        return buffer.raw[:returned.value]

    def scan(self):
        size = W.ULONG()
        rc = self.cm.CM_Get_Device_Interface_List_SizeW(C.byref(size), C.byref(HUB), None, 0)
        if rc:
            raise RuntimeError(f'无法枚举 USB hubs (CM={rc})')
        buffer = C.create_unicode_buffer(max(size.value, 2))
        if self.cm.CM_Get_Device_Interface_ListW(C.byref(HUB), None, buffer, len(buffer), 0):
            raise RuntimeError('USB hub 列表正在变化，等待下一轮')
        links = ''.join(buffer).rstrip('\0').split('\0')
        hubs, nodes, self.hub_locations = {}, {}, {}
        for link in filter(None, links):
            try:
                instance = self.property(link, INSTANCE_ID, True)[0]
                node = self.locate(instance)
                location = self.location(node)
                hubs[normalize_link(link)] = (link, location)
                self.hub_locations[node] = location
            except RuntimeError:
                continue
        for link, location in hubs.values():
            handle = self.k.CreateFileW(link, 0, 3, None, 3, 0, None)
            if handle == C.c_void_p(-1).value:
                continue
            try:
                info = self.ioctl(handle, 277, size=128)
                if len(info) < 6:
                    continue
                count = struct.unpack_from('<H', info, 4)[0]
                if not 0 < count <= 255:
                    continue
                for number in range(1, count + 1):
                    peers, ok, reason = [], True, ''
                    try:
                        for index in range(16):
                            data = self.ioctl(handle, 278, struct.pack('<IIIHH', number, 0, 0, index, 0))
                            if len(data) < 18:
                                raise RuntimeError('connector properties 返回过短')
                            _, actual, flags, _, companion = struct.unpack_from('<IIIHH', data)
                            if actual > len(data):
                                raise RuntimeError('connector properties 过大')
                            if not flags & 1:
                                raise RuntimeError('驱动未标记为用户可插拔 connector')
                            if not companion:
                                break
                            name = data[16:].decode('utf-16-le').rstrip('\0')
                            peer = hubs.get(normalize_link(name))
                            if not peer:
                                raise RuntimeError('companion hub 尚未就绪或不支持 LocationPaths')
                            peers.append((peer[1], companion))
                            if not flags & 4:  # single companion on xHCI
                                break
                        else:
                            raise RuntimeError('companion 数量超出安全上限')
                    except (OSError, RuntimeError) as exc:
                        ok, reason = False, f'物理插口识别不受支持：{exc}'
                    nodes[location, number] = {'peers': peers, 'ok': ok, 'reason': reason}
            except OSError:
                pass
            finally:
                self.k.CloseHandle(handle)
        self.ports = connector_groups(nodes)
        return list({p.key: p for p in self.ports.values()}.values())

    def device_port(self, device):
        # During USB/IP ownership, query the currently present stub's parent/port.
        node = self.locate(device.get('StubInstanceId') or device['InstanceId'])
        parent = W.DWORD()
        if self.cm.CM_Get_Parent(C.byref(parent), node, 0):
            raise RuntimeError('无法取得 USB parent hub')
        location = self.hub_locations.get(parent.value)
        if not location:
            raise RuntimeError('parent hub 的 connector 拓扑不受支持')
        buf, size, kind = C.create_unicode_buffer(1024), W.ULONG(2048), W.ULONG()
        if self.cm.CM_Get_DevNode_Registry_PropertyW(node, 0xE, C.byref(kind), buf, C.byref(size), 0):
            raise RuntimeError('无法读取当前 USB 逻辑端口')
        match = re.fullmatch(r'Port_#(\d+).Hub_#(\d+)', buf.value)
        if not match:
            raise RuntimeError('当前设备不支持标准 hub 端口地址')
        port = self.ports.get((location, int(match[1])))
        if not port or not port.supported:
            raise RuntimeError(port.reason if port else '物理 connector 不可识别')
        return port
