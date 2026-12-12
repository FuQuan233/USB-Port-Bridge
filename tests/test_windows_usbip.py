import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from bridge.windows_usbip import WindowsUsbip

GUID = '095435ca-f16f-439a-81b4-89bab503282d'
OTHER = '38d72ddc-7560-42b0-bf67-8118c8dd647b'

class WindowsAdapterTests(unittest.TestCase):
    def setup_adapter(self, owned=None):
        a = WindowsUsbip.__new__(WindowsUsbip)
        a.cfg = {'owned': owned or {}}
        a.exe = 'usbipd.exe'
        a.saved = 0
        a.save = lambda: setattr(a, 'saved', a.saved + 1)
        a.topology = SimpleNamespace(device_port=lambda _: SimpleNamespace(key='physical'))
        return a

    def row(self):
        return {'instance': 'USB_DEVICE', 'busid': '1-1', 'port': 'physical', 'raw': {}}

    def test_does_not_claim_preexisting_binding(self):
        a = self.setup_adapter()
        a.state = lambda: [{'InstanceId': 'USB_DEVICE', 'BusId': '1-1', 'PersistedGuid': GUID}]
        with patch('bridge.windows_usbip.command') as cmd:
            with self.assertRaisesRegex(RuntimeError, '其他工具'):
                a.ensure_bound(self.row())
            cmd.assert_not_called()

    def test_bind_intent_precedes_command_and_guid_is_persisted(self):
        a = self.setup_adapter()
        state = [{'InstanceId': 'USB_DEVICE', 'BusId': '1-1', 'PersistedGuid': None}]
        a.state = lambda: copy.deepcopy(state)
        def run(args):
            self.assertIn('USB_DEVICE', a.cfg['owned'])
            self.assertGreater(a.saved, 0)
            self.assertEqual(args, ['usbipd.exe', 'bind', '--busid', '1-1'])
            state[0]['PersistedGuid'] = GUID
        with patch('bridge.windows_usbip.command', side_effect=run):
            a.ensure_bound(self.row())
        self.assertEqual(a.cfg['owned']['USB_DEVICE'], GUID)

    def test_bind_rechecks_physical_connector(self):
        a = self.setup_adapter()
        a.state = lambda: [{'InstanceId': 'USB_DEVICE', 'BusId': '1-1', 'PersistedGuid': None}]
        a.topology.device_port = lambda _: SimpleNamespace(key='other-physical-port')
        with patch('bridge.windows_usbip.command') as cmd:
            with self.assertRaisesRegex(RuntimeError, '拓扑已变化'):
                a.ensure_bound(self.row())
            cmd.assert_not_called()

    def test_cleanup_only_own_bindings_and_handles_external_removal(self):
        a = self.setup_adapter({'USB_DEVICE': GUID, 'REMOVED': OTHER})
        a.state = lambda: [{'InstanceId': 'USB_DEVICE', 'PersistedGuid': GUID},
                            {'InstanceId': 'EXTERNAL', 'PersistedGuid': 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'}]
        with patch('bridge.windows_usbip.command') as cmd:
            a.cleanup(set())
            cmd.assert_called_once_with(['usbipd.exe', 'unbind', '--guid', GUID])
        self.assertFalse(a.cfg['owned'])

    def test_swap_during_bind_records_new_occupant_for_later_cleanup(self):
        a = self.setup_adapter()
        state = [{'InstanceId': 'USB_DEVICE', 'BusId': '1-1', 'PersistedGuid': None}]
        a.state = lambda: copy.deepcopy(state)
        def run(args):
            state[:] = [{'InstanceId': 'NEW_DEVICE', 'BusId': '1-1', 'PersistedGuid': GUID}]
        with patch('bridge.windows_usbip.command', side_effect=run):
            with self.assertRaises(RuntimeError):
                a.ensure_bound(self.row())
        self.assertEqual(a.cfg['owned']['NEW_DEVICE'], GUID)

    def test_force_bind_checks_ownership_and_updates_only_selected_device(self):
        a = self.setup_adapter({'USB_DEVICE': GUID})
        state = [{'InstanceId': 'USB_DEVICE', 'BusId': '1-1', 'PersistedGuid': GUID, 'IsForced': False}]
        a.state = lambda: copy.deepcopy(state)
        def run(args):
            self.assertEqual(args, ['usbipd.exe', 'bind', '--force', '--busid', '1-1'])
            state[0]['IsForced'] = True
        with patch('bridge.windows_usbip.command', side_effect=run) as cmd:
            a.force_bind(self.row())
            cmd.assert_called_once()
        self.assertEqual(a.cfg['owned']['USB_DEVICE'], GUID)

    def test_already_forced_does_not_run_command_again(self):
        a = self.setup_adapter({'USB_DEVICE': GUID})
        a.state = lambda: [{'InstanceId': 'USB_DEVICE', 'BusId': '1-1', 'PersistedGuid': GUID, 'IsForced': True}]
        with patch('bridge.windows_usbip.command') as cmd:
            a.force_bind(self.row())
            cmd.assert_not_called()

    def test_new_device_is_bound_with_force_on_first_command(self):
        a = self.setup_adapter()
        state = [{'InstanceId': 'USB_DEVICE', 'BusId': '1-1', 'PersistedGuid': None, 'IsForced': False}]
        a.state = lambda: copy.deepcopy(state)
        def run(args):
            self.assertEqual(args, ['usbipd.exe', 'bind', '--force', '--busid', '1-1'])
            self.assertIn('USB_DEVICE', a.cfg['owned'])
            state[0].update(PersistedGuid=GUID, IsForced=True)
        with patch('bridge.windows_usbip.command', side_effect=run) as cmd:
            a.force_bind(self.row())
            cmd.assert_called_once()

    def test_force_not_ready_is_an_error_without_ordinary_fallback(self):
        a = self.setup_adapter()
        state = [{'InstanceId': 'USB_DEVICE', 'BusId': '1-1', 'PersistedGuid': None, 'IsForced': False}]
        a.state = lambda: copy.deepcopy(state)
        def run(args):
            state[0]['PersistedGuid'] = GUID
        with patch('bridge.windows_usbip.command', side_effect=run) as cmd:
            with self.assertRaisesRegex(RuntimeError, '驱动尚未就绪'):
                a.force_bind(self.row())
            cmd.assert_called_once_with(['usbipd.exe', 'bind', '--force', '--busid', '1-1'])

    def test_failed_descriptor_placeholder_is_never_forced(self):
        a = self.setup_adapter()
        row = self.row()
        row['instance'] = 'USB\\VID_0000&PID_0002\\FAILED'
        a.state = lambda: [{'InstanceId': row['instance'], 'BusId': '1-1', 'PersistedGuid': None}]
        with patch('bridge.windows_usbip.command') as cmd:
            with self.assertRaisesRegex(RuntimeError, '设备描述符请求失败'):
                a.force_bind(row)
            cmd.assert_not_called()

if __name__ == '__main__':
    unittest.main()
