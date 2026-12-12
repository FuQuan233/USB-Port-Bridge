import copy
import ctypes as C
import os
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bridge.client import Controller, DemoAdapter, DemoTransport
from bridge.device_events import DeviceNotifications, NotifyFilter
from bridge.topology import Port
from bridge.windows_usbip import WindowsUsbip

GUID = '095435ca-f16f-439a-81b4-89bab503282d'
OTHER = '38d72ddc-7560-42b0-bf67-8118c8dd647b'

class PersistentBindingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'client.json'
        self.devices = [{'InstanceId': 'USB_DEVICE', 'BusId': '1-1',
                         'Description': 'test phone', 'PersistedGuid': None,
                         'IsForced': False, 'physical': 'physical'}]
        self.calls = []
        self.command_patch = patch('bridge.windows_usbip.command', side_effect=self.command)
        self.command_patch.start()
        self.controller = Controller(self.path, self.adapter, DemoTransport())
        self.controller.submit('server', id='one', name='test', host='127.0.0.2', port=8787)
        self.controller.submit('server', id='two', name='test2', host='127.0.0.3', port=8787)
        self.controller.tick()
        self.controller.submit('map', port='physical', target='one')
        self.controller.tick()

    def tearDown(self):
        self.controller.shutdown()
        self.command_patch.stop()
        self.tmp.cleanup()

    def adapter(self, cfg, save):
        a = WindowsUsbip.__new__(WindowsUsbip)
        a.cfg, a.save, a.exe = cfg, save, 'usbipd.exe'
        a.state = lambda: copy.deepcopy(self.devices)
        a.topology = SimpleNamespace(
            scan=lambda: [Port('physical', ['physical-alias'], 'physical')],
            device_port=lambda d: SimpleNamespace(key=d['physical'], aliases=['physical-alias'], label='test'))
        return a

    def command(self, args):
        self.calls.append(args)
        if args[1] == 'bind':
            self.assertIn('--force', args)
            d = next(d for d in self.devices if d.get('BusId') == args[-1])
            d['PersistedGuid'] = GUID if d['InstanceId'] == 'USB_DEVICE' else OTHER
            d['IsForced'] = True
        elif args[1] == 'unbind':
            d = next(d for d in self.devices if d.get('PersistedGuid') == args[-1])
            d.update(PersistedGuid=None, IsForced=False)

    def test_unplug_replug_keeps_driver_and_binding_without_commands(self):
        self.devices[0]['BusId'] = None
        self.controller.tick()
        self.assertIn('等待插入', self.controller.states['physical'])
        self.assertEqual(self.controller.cfg['owned']['USB_DEVICE'], GUID)
        self.assertEqual(self.controller.cfg['owned_ports']['USB_DEVICE'], 'physical')
        self.devices[0]['BusId'] = '1-1'
        self.controller.tick()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.controller.states['physical'], '已挂接')

    def test_mode_switch_retains_old_mode_and_reuses_it_when_returning(self):
        self.devices[0]['BusId'] = None
        self.devices.append({'InstanceId': 'USB_NEW_MODE', 'BusId': '1-5',
                             'Description': 'new mode', 'PersistedGuid': None,
                             'IsForced': False, 'physical': 'physical'})
        self.controller.tick()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.controller.cfg['owned']), 2)
        self.devices[1]['BusId'] = None
        self.devices[0]['BusId'] = '1-1'
        self.controller.tick()
        self.assertEqual(len(self.calls), 2)

    def test_remove_mapping_restores_absent_device_and_clears_journal(self):
        self.devices[0]['BusId'] = None
        self.controller.tick()
        self.controller.submit('remove', port='physical')
        self.controller.tick()
        self.assertEqual(self.calls[-1], ['usbipd.exe', 'unbind', '--guid', GUID])
        self.assertFalse(self.controller.cfg['owned'])
        self.assertFalse(self.controller.cfg['owned_ports'])

    def test_transient_scan_failure_does_not_unbind(self):
        def failed():
            raise RuntimeError('PnP rebuilding')
        self.controller.adapter.topology.scan = failed
        self.controller.adapter.topology.device_port = lambda d: failed()
        self.controller.tick()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.controller.cfg['owned']['USB_DEVICE'], GUID)

    def test_server_migration_does_not_switch_local_driver(self):
        self.controller.submit('map', port='physical', target='two')
        self.controller.tick(); self.controller.tick()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.controller.states['physical'], '已挂接')

    def test_restart_while_absent_retains_original_binding(self):
        self.devices[0]['BusId'] = None
        self.controller.tick()
        restarted = Controller(self.path, self.adapter, DemoTransport())
        restarted.tick()
        self.devices[0]['BusId'] = '1-1'
        restarted.tick()
        self.assertEqual(len(self.calls), 1)
        restarted.shutdown()

    def test_move_to_unmapped_port_releases_local_driver(self):
        self.devices[0]['physical'] = 'unmapped'
        self.controller.tick()
        self.assertEqual(self.calls[-1], ['usbipd.exe', 'unbind', '--guid', GUID])

    def test_claim_removal_notifications_do_not_change_incarnation_or_rebind(self):
        epoch = self.controller.epochs['physical']
        self.controller.notify_device_change('usb_device', 9)
        self.controller.notify_device_change('usb_device', 7)
        self.controller.notify_device_change('usb_device', 8)
        self.controller.tick()
        self.assertEqual(epoch, self.controller.epochs['physical'])
        self.assertEqual(len(self.calls), 1)

    def test_brief_claim_reenumeration_preserves_desire_and_epoch(self):
        epoch = self.controller.epochs['physical']
        self.devices[0]['BusId'] = None
        snapshot = self.controller.tick()
        self.assertIn('重枚举', snapshot['states']['physical'])
        self.devices[0]['BusId'] = '1-1'
        self.controller.tick()
        self.assertEqual(epoch, self.controller.epochs['physical'])
        self.assertEqual(len(self.calls), 1)

    def test_real_absence_beyond_grace_stops_exporting_and_changes_epoch(self):
        now = [100.0]
        self.controller.clock = lambda: now[0]
        epoch = self.controller.epochs['physical']
        self.devices[0]['BusId'] = None
        self.controller.tick()
        now[0] += 2
        self.controller.tick()
        self.assertNotIn('physical', self.controller.previous)
        self.devices[0]['BusId'] = '1-1'
        self.controller.tick()
        self.assertNotEqual(epoch, self.controller.epochs['physical'])
        self.assertEqual(len(self.calls), 1)

    def test_legacy_absent_entry_is_not_guessed_or_unbound(self):
        self.controller.cfg.pop('owned_ports')
        self.devices[0]['BusId'] = None
        self.controller.tick()
        self.assertEqual(len(self.calls), 1)
        self.controller.submit('remove', port='physical')
        self.controller.tick()
        self.assertEqual(self.calls[-1][1], 'unbind')

class Function:
    def __init__(self, call):
        self.call = call
    def __call__(self, *args):
        return self.call(*args)

class NotificationTests(unittest.TestCase):
    def api(self, rc=0):
        def register(f, context, callback, handle):
            self.f = NotifyFilter.from_buffer_copy(C.string_at(f, C.sizeof(NotifyFilter)))
            self.cb = callback
            C.cast(handle, C.POINTER(C.c_void_p)).contents.value = 123
            return rc
        self.closed = []
        return SimpleNamespace(CM_Register_Notification=Function(register),
                               CM_Unregister_Notification=Function(lambda h: self.closed.append(h.value) or 0))

    def test_register_usb_instance_events_callback_and_close_once(self):
        received = []
        n = DeviceNotifications(lambda *args: received.append(args), api=self.api())
        self.assertEqual(C.sizeof(NotifyFilter), 416)
        self.assertEqual((self.f.size, self.f.flags, self.f.kind), (416, 2, 2))
        data = struct.pack('<II', 2, 0) + 'USB\\VID_1234\0'.encode('utf-16-le')
        b = C.create_string_buffer(data)
        self.assertEqual(self.cb(None, None, 9, C.addressof(b), len(data)), 0)
        self.assertEqual(received, [('USB\\VID_1234', 9)])
        self.cb(None, None, 0, C.addressof(b), len(data))
        self.assertEqual(len(received), 1)
        n.close(); n.close()
        self.assertEqual(self.closed, [123])

    def test_ignore_non_usb_and_callback_exceptions(self):
        def fail(*args):
            raise ValueError('consumer failed')
        n = DeviceNotifications(fail, api=self.api())
        for instance in ('PCI\\123', 'USB\\123'):
            data = struct.pack('<II', 2, 0) + (instance + '\0').encode('utf-16-le')
            b = C.create_string_buffer(data)
            self.assertEqual(self.cb(None, None, 8, C.addressof(b), len(data)), 0)
        n.close()

    def test_registration_failure_is_reported(self):
        with self.assertRaisesRegex(OSError, 'CM_Register_Notification'):
            DeviceNotifications(lambda *args: None, api=self.api(rc=3))

    @unittest.skipUnless(os.name == 'nt', 'Windows native API')
    def test_actual_windows_registration_and_unregistration(self):
        n = DeviceNotifications(lambda *args: None)
        self.assertTrue(n.active)
        n.close()
        self.assertFalse(n.active)

    def test_worker_wakes_for_device_event_without_poll_delay(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = Controller(Path(tmp) / 'client.json', DemoAdapter, DemoTransport())
            observed = threading.Event()
            c.tick = observed.set
            worker = threading.Thread(target=c.run)
            worker.start()
            try:
                self.assertTrue(observed.wait(1))
                observed.clear()
                c.notify_device_change('USB\\123', 8)
                self.assertTrue(observed.wait(.4))
            finally:
                c.shutdown()
                worker.join(1)
            self.assertFalse(worker.is_alive())

    def test_notification_failure_keeps_polling_and_commands_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = Controller(Path(tmp) / 'client.json', DemoAdapter, DemoTransport())
            def failed(notify):
                raise OSError('notifications unavailable')
            c.start_notifications(failed)
            self.assertIn('unavailable', c.notification_error)
            c.submit('retry')
            self.assertTrue(c.wake_event.is_set())
            c.tick()
            c.shutdown()

if __name__ == '__main__':
    unittest.main()
