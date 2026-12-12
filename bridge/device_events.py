"""Nonblocking Windows PnP notifications; USB work stays on the controller worker."""
import ctypes as C
import os

DWORD = C.c_uint32

class FilterUnion(C.Union):
    _fields_ = [('class_guid', C.c_ubyte * 16), ('handle', C.c_void_p),
                ('instance', C.c_uint16 * 200)]

class NotifyFilter(C.Structure):
    _fields_ = [('size', DWORD), ('flags', DWORD), ('kind', DWORD),
                ('reserved', DWORD), ('data', FilterUnion)]

class DeviceNotifications:
    def __init__(self, notify, api=None):
        self.notify = notify
        self.handle = C.c_void_p()
        self.active = False
        if api is None:
            if os.name != 'nt':
                raise OSError('Windows PnP notifications require Windows')
            api = C.WinDLL('cfgmgr32', use_last_error=True)
        self.api = api
        callback_type = getattr(C, 'WINFUNCTYPE', C.CFUNCTYPE)(
            DWORD, C.c_void_p, C.c_void_p, DWORD, C.c_void_p, DWORD)
        self.callback = callback_type(self._callback)
        self.api.CM_Register_Notification.argtypes = [C.POINTER(NotifyFilter), C.c_void_p,
                                                      callback_type, C.POINTER(C.c_void_p)]
        self.api.CM_Register_Notification.restype = DWORD
        self.api.CM_Unregister_Notification.argtypes = [C.c_void_p]
        self.api.CM_Unregister_Notification.restype = DWORD
        f = NotifyFilter()
        f.size, f.flags, f.kind = C.sizeof(f), 2, 2  # ALL_DEVICE_INSTANCES, DEVICEINSTANCE
        rc = self.api.CM_Register_Notification(C.byref(f), None, self.callback, C.byref(self.handle))
        if rc:
            raise OSError(f'CM_Register_Notification failed: {rc:#x}')
        self.active = True

    def _callback(self, handle, context, action, data, size):
        try:
            if action in (7, 8, 9) and data and size >= 10:
                # CM_NOTIFY_EVENT_DATA: DWORD FilterType, DWORD Reserved, WCHAR InstanceId[].
                raw = C.string_at(data + 8, min(int(size) - 8, 400))
                instance = raw[:len(raw) // 2 * 2].decode('utf-16-le', errors='ignore').split('\0', 1)[0]
                if instance.upper().startswith('USB\\'):
                    self.notify(instance, action)
        except Exception:
            pass  # A PnP callback must return promptly and never unwind into Windows.
        return 0

    def close(self):
        if self.active:
            rc = self.api.CM_Unregister_Notification(self.handle)
            if rc:
                raise OSError(f'CM_Unregister_Notification failed: {rc:#x}')
            self.active = False
