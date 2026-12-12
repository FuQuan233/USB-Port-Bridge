import tempfile
import unittest
from pathlib import Path

from bridge.client import Controller
from bridge.mac_usbip import MacUsbip, helper_error, inventory, port_path
from bridge.server import State
from test_bridge import FakeUsbip


class MacUsbipTests(unittest.TestCase):
    def test_bind_error_survives_duplicate_swift_runtime_noise(self):
        warning = ('objc[99321]: Class SwiftNativeNSObject is implemented in both '
                   '/usr/lib/swift/libswiftCore.dylib and App/Frameworks/libswift_Concurrency.dylib')
        real = 'Error: Device binding failed: 20-2.1 is owned by AppleUSBDriver'
        self.assertEqual(helper_error(real, (warning + '\n') * 12, 'exit 1'), real)
        self.assertEqual(helper_error('', warning, 'exit 1'), 'exit 1')

    def test_iokit_port_paths_match_usbipd(self):
        self.assertEqual(port_path(0x14213000), '20-2.1.3')
        self.assertEqual(port_path(0x00100000), '0-1')
        for location in (None, 0x14000000, 0x14201000, 0x14212340):
            with self.assertRaises(ValueError):
                port_path(location)

    def test_inventory_skips_hub_and_ambiguous_paths(self):
        direct = {'locationID': 0x14200000, 'idVendor': 0x1234, 'idProduct': 1,
                  'sessionID': 93, 'USB Product Name': 'Probe'}
        other = {**direct, 'locationID': 0x14300000}
        hub = {**direct, 'locationID': 0x14400000, 'bDeviceClass': 9}
        self.assertEqual(inventory([direct, direct, other, hub]),
                         {'20-3': ('iokit-5d-1234:0001', 'Probe')})

    def test_replug_shares_same_path_and_server_accepts_dotted_bus(self):
        calls = []
        bus = '20-2.1.3'
        devices = {bus: ('first', 'Probe')}
        backend = type('TestBackend', (), {'change': lambda _, op, dev: calls.append((op, dev))})()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            linux = FakeUsbip()
            state = State(root / 'state.json', {'mac_test': {'windows_host': '127.0.0.1'}}, linux)

            class Transport:
                def sync(self, server, client, body):
                    return state.accept(client, body)

            controller = Controller(root / 'client.json', lambda *_: MacUsbip(backend, lambda: devices),
                                    Transport(), client_prefix='mac')
            self.assertTrue(controller.cfg['client_id'].startswith('mac_'))
            controller.cfg['client_id'] = 'mac_test'
            controller.submit('server', id='srv', name='Linux', host='127.0.0.1', port=8787)
            controller.tick()
            port = controller.rows[0]['port']
            controller.submit('map', port=port, target='srv')
            controller.tick()
            controller.tick()
            self.assertEqual(calls, [('bind', bus)])
            self.assertEqual(linux.live[0].busid, bus)
            devices[bus] = ('second', 'Bootloader')
            controller.tick()
            self.assertEqual(controller.rows[0]['port'], port)
            self.assertEqual(calls, [('bind', bus), ('unbind', bus), ('bind', bus)])
            self.assertEqual(controller.states[port], '已挂接')
            controller.submit('remove', port=port)
            controller.tick()
            self.assertFalse(linux.live)
            self.assertEqual(calls[-1], ('unbind', bus))

    def test_partial_bind_is_not_reported_as_ready(self):
        calls = []

        class Backend:
            def change(self, operation, bus):
                calls.append(operation)
                if len(calls) == 1:
                    raise RuntimeError('bind timed out')

        adapter = MacUsbip(Backend(), lambda: {'20-2.1': ('probe', 'Probe')})
        row = adapter.scan()[1][0]
        with self.assertRaisesRegex(RuntimeError, 'timed out'):
            adapter.force_bind(row)
        adapter.force_bind(row)
        self.assertEqual(calls, ['bind', 'unbind', 'bind'])
