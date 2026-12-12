from pathlib import Path
from dataclasses import replace
import tempfile
import unittest
from bridge.client import Controller, DemoAdapter
from bridge.common import load_json, atomic_json
from bridge.linux_usbip import Attached, LinuxUsbip
from bridge.server import State
from bridge.topology import connector_groups, WindowsTopology

TOKEN = 'unit-test-token-' + 'x' * 40
CLIENT = 'windows_test'

class FakeUsbip:
    def __init__(self):
        self.live, self.calls = [], []
        self.fail = False
        self.timeout_after_attach = False
    def snapshot(self):
        return list(self.live)
    def attach(self, host, bus):
        self.calls.append(('attach', host, bus))
        if self.fail:
            raise RuntimeError('simulated network failure')
        assert not any(a.host == host and a.busid == bus for a in self.live), 'duplicate attach'
        self.live.append(Attached(len(self.live), host, bus, 6, 'kernel-' + str(len(self.calls))))
        if self.timeout_after_attach:
            raise RuntimeError('command timed out after kernel attach')
    def detach(self, item):
        self.calls.append(('detach', item.host, item.busid))
        self.live.remove(item)

class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.now = 100.0
        self.usb = FakeUsbip()
        self.clients = {CLIENT: {'windows_host': '127.0.0.1', 'token': TOKEN}}
        self.state = State(self.root / 'server.json', self.clients, self.usb, clock=lambda: self.now)
    def tearDown(self):
        self.temp.cleanup()
    def body(self, rev=1, bus='1-1', epoch='a'):
        return {'revision': rev, 'devices': [{'rule': 'rule1', 'busid': bus, 'incarnation': epoch}]}

class ServerTests(Fixture):
    def test_idempotent_sync_and_persistence(self):
        body = self.body()
        self.state.accept(CLIENT, body)
        for _ in range(8):
            self.state.accept(CLIENT, body)
        self.assertEqual(len(self.usb.calls), 1)
        self.assertEqual(load_json(self.state.path)['clients'][CLIENT]['revision'], 1)

    def test_empty_port_keeps_revision_and_detaches(self):
        self.state.accept(CLIENT, self.body())
        result = self.state.accept(CLIENT, {'revision': 2, 'devices': []})
        self.assertFalse(result['actual'])
        self.assertEqual(self.usb.calls[-1][0], 'detach')

    def test_stale_generation_and_conflicting_replay_rejected(self):
        self.state.accept(CLIENT, self.body(5))
        with self.assertRaises(ValueError):
            self.state.accept(CLIENT, self.body(4, epoch='old'))
        with self.assertRaises(ValueError):
            self.state.accept(CLIENT, self.body(5, epoch='changed'))
        self.assertEqual(len(self.usb.calls), 1)

    def test_quick_mode_changes_same_bus_detach_before_attach(self):
        for rev in range(1, 12):
            self.state.accept(CLIENT, self.body(rev, epoch='mode' + str(rev)))
        self.assertEqual([c[0] for c in self.usb.calls], ['attach'] + ['detach', 'attach'] * 10)
        self.assertEqual(len(self.usb.live), 1)

    def test_bus_changes_does_not_leave_old_port(self):
        self.state.accept(CLIENT, self.body())
        self.state.accept(CLIENT, self.body(2, bus='1-13', epoch='super'))
        self.assertEqual([(a.host, a.busid) for a in self.usb.live], [('127.0.0.1', '1-13')])

    def test_lease_and_fresh_network_recovery(self):
        self.state.accept(CLIENT, self.body())
        self.now += 31
        self.state.reconcile()
        self.assertFalse(self.usb.live)
        self.state.accept(CLIENT, self.body(2, bus='2-8', epoch='current'))
        self.assertEqual(self.usb.live[0].busid, '2-8')

    def test_restart_cleans_owned_kernel_state_requires_new_lease(self):
        self.state.accept(CLIENT, self.body())
        restarted = State(self.state.path, self.clients, self.usb, clock=lambda: self.now)
        restarted.reconcile()
        self.assertFalse(self.usb.live)
        restarted.accept(CLIENT, self.body(2))
        self.assertEqual(len(self.usb.live), 1)

    def test_timeout_after_attach_is_adopted_once(self):
        self.usb.timeout_after_attach = True
        result = self.state.accept(CLIENT, self.body())
        self.assertTrue(result['errors'])
        self.state.accept(CLIENT, self.body(2))
        self.assertEqual(len(self.usb.calls), 1)

    def test_failed_import_backs_off_but_new_incarnation_retries(self):
        self.usb.fail = True
        self.state.accept(CLIENT, self.body())
        self.state.accept(CLIENT, self.body(2))
        self.assertEqual(len(self.usb.calls), 1)
        self.now += 2.1
        self.state.accept(CLIENT, self.body(3))
        self.assertEqual(len(self.usb.calls), 2)
        self.usb.fail = False
        self.state.accept(CLIENT, self.body(4, epoch='new-device'))
        self.assertEqual(len(self.usb.live), 1)

    def test_unknown_attachment_is_never_detached(self):
        self.usb.attach('127.0.0.1', '1-1')
        result = self.state.accept(CLIENT, self.body())
        self.assertTrue(result['errors'])
        self.state.accept(CLIENT, {'revision': 2, 'devices': []})
        self.assertEqual(len(self.usb.live), 1)
        self.assertEqual(len(self.usb.calls), 1)

    def test_kernel_error_is_reconciled(self):
        self.state.accept(CLIENT, self.body())
        a = self.usb.live[0]
        self.usb.live[0] = Attached(a.port, a.host, a.busid, 7, a.signature)
        self.state.reconcile()
        self.assertEqual([x[0] for x in self.usb.calls], ['attach', 'detach', 'attach'])

    def test_initial_notassigned_state_waits_for_enumeration(self):
        self.state.accept(CLIENT, self.body())
        a = self.usb.live[0]
        self.usb.live[0] = Attached(a.port, a.host, a.busid, 5, a.signature)
        for revision in range(2, 8):
            self.now += 1
            report = self.state.accept(CLIENT, self.body(revision))
            self.assertEqual(report['actual'][0]['status'], 'pending')
        self.assertEqual([x[0] for x in self.usb.calls], ['attach'])
        self.usb.live[0] = a
        self.assertEqual(self.state.accept(CLIENT, self.body(8))['actual'][0]['status'], 'attached')

    def test_pending_device_can_be_removed_without_waiting_for_enumeration(self):
        self.state.accept(CLIENT, self.body())
        a = self.usb.live[0]
        self.usb.live[0] = Attached(a.port, a.host, a.busid, 5, a.signature)
        self.state.accept(CLIENT, {'revision': 2, 'devices': []})
        self.assertFalse(self.usb.live)

    def test_vhci_used_without_enumeration_is_pending_then_detached(self):
        self.state.accept(CLIENT, self.body())
        self.usb.live[0] = replace(self.usb.live[0], enumerated=False)
        self.assertEqual(self.state.accept(CLIENT, self.body(2))['actual'][0]['status'], 'pending')
        self.now += 16
        report = self.state.accept(CLIENT, self.body(3))
        self.assertFalse(report['actual'])
        self.assertIn('枚举', report['errors']['rule1'])
        self.assertEqual([entry[0] for entry in self.usb.calls], ['attach', 'detach'])

    def test_vhci_used_becomes_attached_when_device_enumerates(self):
        self.state.accept(CLIENT, self.body())
        live = self.usb.live[0]
        self.usb.live[0] = replace(live, enumerated=False)
        self.assertEqual(self.state.accept(CLIENT, self.body(2))['actual'][0]['status'], 'pending')
        self.usb.live[0] = live
        self.assertEqual(self.state.accept(CLIENT, self.body(3))['actual'][0]['status'], 'attached')
        self.assertEqual([entry[0] for entry in self.usb.calls], ['attach'])

    def test_stuck_enumeration_has_bounded_timeout_and_retry_backoff(self):
        self.state.accept(CLIENT, self.body())
        a = self.usb.live[0]
        self.usb.live[0] = Attached(a.port, a.host, a.busid, 5, a.signature)
        self.state.accept(CLIENT, self.body(2))
        self.now += 16
        report = self.state.accept(CLIENT, self.body(3))
        self.assertEqual([x[0] for x in self.usb.calls], ['attach', 'detach'])
        self.assertIn('15 秒', report['errors']['rule1'])

    def test_rejects_injection_and_duplicate_bus(self):
        for bus in ['--help', '1-1;reboot', '../etc/passwd', 'host:3240', '1-1\n']:
            with self.assertRaises(ValueError):
                self.state.accept(CLIENT, self.body(bus=bus))
        body = self.body()
        body['devices'].append({'rule': 'another', 'busid': '1-1', 'incarnation': 'a'})
        with self.assertRaises(ValueError):
            self.state.accept(CLIENT, body)

class TopologyTests(unittest.TestCase):
    def test_usb_location_path_can_coexist_with_acpi_path(self):
        topology = WindowsTopology.__new__(WindowsTopology)
        topology.property = lambda *_: ['PCIROOT(0)#PCI(1400)#USBROOT(0)', 'ACPI(_SB_)#ACPI(XHC_)#ACPI(RHUB)']
        self.assertEqual(topology.location(1), 'PCIROOT(0)#PCI(1400)#USBROOT(0)')
    def test_companion_is_one_connector_independent_of_device(self):
        a, b = ('PCIROOT#USBROOT', 1), ('PCIROOT#USBROOT', 13)
        n = {a: {'peers': [b], 'ok': True, 'reason': ''}, b: {'peers': [a], 'ok': True, 'reason': ''}}
        ports = connector_groups(n)
        self.assertEqual(ports[a].key, ports[b].key)
        self.assertEqual(ports[a].key, connector_groups(dict(reversed(list(n.items()))))[a].key)
        self.assertTrue(ports[a].supported)
    def test_missing_companion_fails_closed(self):
        a, b = ('hub2', 1), ('hub3', 1)
        ports = connector_groups({a: {'peers': [b], 'ok': True, 'reason': ''}})
        self.assertFalse(ports[a].supported)
    def test_unsupported_peer_fails_entire_group(self):
        a, b = ('hub2', 1), ('hub3', 1)
        ports = connector_groups({a: {'peers': [b], 'ok': True, 'reason': ''},
                                  b: {'peers': [], 'ok': False, 'reason': 'driver unsupported'}})
        self.assertFalse(ports[a].supported)

class AdapterTests(Fixture):
    def adapter(self):
        sysfs, records = self.root / 'sys', self.root / 'run'
        sysfs.mkdir(); records.mkdir()
        (sysfs / 'status').write_text('hub port sta spd dev sockfd local_busid\nhs 000 006 003 00010002 123 2-1\nhs 001 004 000 00000000 0 0-0\n')
        (records / 'port0').write_text('127.0.0.1 3240 1-1\n')
        (records / 'port1').write_text('127.0.0.1 3240 1-2\n')
        calls = []
        adapter = LinuxUsbip('/test/usbip', sysfs, records, run=lambda args: calls.append(args))
        return adapter, sysfs, records, calls
    def test_sysfs_ignores_stale_runtime_records(self):
        adapter, _, _, calls = self.adapter()
        live = adapter.snapshot()
        self.assertEqual(len(live), 1)
        adapter.detach(live[0])
        self.assertFalse(calls)
        self.assertEqual((adapter.sysfs / 'detach').read_text(), '0\n')
        self.assertTrue((adapter.records / 'port0').is_file())
    def test_detach_rechecks_port_reuse(self):
        adapter, sysfs, _, calls = self.adapter()
        live = adapter.snapshot()
        path = sysfs / 'status'
        path.write_text(path.read_text().replace('123 2-1', '456 2-2'))
        adapter.detach(live[0])
        self.assertFalse(calls)
        self.assertFalse((sysfs / 'detach').exists())
    def test_snapshot_requires_published_usb_device(self):
        adapter, sysfs, _, _ = self.adapter()
        self.assertFalse(adapter.snapshot()[0].enumerated)
        device = sysfs / 'usb2' / '2-1'
        device.mkdir(parents=True)
        for name in ('idVendor', 'idProduct'):
            (device / name).write_text('1234')
        self.assertTrue(adapter.snapshot()[0].enumerated)
    def test_no_sysfs_explains_missing_module(self):
        with self.assertRaisesRegex(RuntimeError, 'vhci_hcd'):
            LinuxUsbip(sysfs=self.root / 'missing').snapshot()
    def test_occupied_kernel_port_without_record_fails_closed(self):
        adapter, _, records, calls = self.adapter()
        (records / 'port0').unlink()
        with self.assertRaisesRegex(RuntimeError, '来源记录'):
            adapter.snapshot()
        self.assertFalse(calls)

class StateTransport:
    def __init__(self, states):
        self.states, self.offline = states, set()
    def sync(self, server, client, body):
        if server['host'] in self.offline:
            raise OSError('network offline')
        return self.states[server['host']].accept(client, body)

class ClientTests(Fixture):
    def controller(self):
        c = Controller(self.root / 'client.json', DemoAdapter)
        c.clock = lambda: self.now
        clients = {c.cfg['client_id']: {'windows_host': '127.0.0.1', 'token': TOKEN}}
        self.one, self.two = FakeUsbip(), FakeUsbip()
        states = {host: State(self.root / (name + '.json'), clients, adapter, clock=lambda: self.now)
                  for host, name, adapter in [('127.0.0.2', 'one', self.one), ('127.0.0.3', 'two', self.two)]}
        self.transport = StateTransport(states)
        c.transport = self.transport
        for sid, host in [('one', '127.0.0.2'), ('two', '127.0.0.3')]:
            c.submit('server', id=sid, name=sid, host=host, windows_host='127.0.0.1', port=8787, token=TOKEN)
        c.tick()
        c.submit('map', port='demo-connector', target='one'); c.tick()
        return c
    def test_rule_survives_empty_port_and_restart(self):
        c = self.controller()
        c.submit('demo_plug'); c.tick()
        self.now += 2
        c.tick()
        self.assertFalse(self.one.live)
        self.assertIn('等待插入', c.states['demo-connector'])
        self.assertIn('demo-connector', load_json(c.path)['rules'])
        restarted = Controller(c.path, DemoAdapter, self.transport)
        restarted.tick()
        self.assertEqual(len(self.one.live), 1)
    def test_migration_waits_for_old_server_ack(self):
        c = self.controller()
        self.transport.offline.add('127.0.0.2')
        c.submit('map', port='demo-connector', target='two'); c.tick(); c.tick()
        self.assertFalse(self.two.live)
        self.assertTrue(c.cfg['rules']['demo-connector']['cleanup'])
        self.transport.offline.clear()
        c.tick()
        self.assertFalse(self.one.live)
        self.assertFalse(self.two.live)  # New owner waits for next fresh scan.
        c.tick()
        self.assertEqual(len(self.two.live), 1)
    def test_delete_rule_waits_then_stops_exporting(self):
        c = self.controller()
        self.transport.offline.add('127.0.0.2')
        c.submit('remove', port='demo-connector'); c.tick()
        self.assertIn('demo-connector', c.cfg['rules'])
        self.transport.offline.clear(); c.tick(); c.tick()
        self.assertFalse(c.cfg['rules'])
        self.assertFalse(self.one.live)
    def test_network_recovery_uses_current_device(self):
        c = self.controller()
        self.transport.offline.add('127.0.0.2')
        c.submit('demo_swap'); c.tick()
        self.transport.offline.clear(); c.tick()
        self.assertEqual(len(self.one.live), 1)
        self.assertEqual(self.one.live[0].busid, '1-5')
    def test_force_action_waits_for_detach_before_driver_change(self):
        c = self.controller()
        c.adapter.forced_instances.clear()
        c.submit('force', port='demo-connector', instance='demo-device-0')
        c.tick()
        self.assertFalse(self.one.live)
        self.assertEqual(c.adapter.force_calls, 1)
        c.tick()
        self.assertEqual(c.adapter.force_calls, 2)
        self.assertEqual(len(self.one.live), 1)
        self.assertNotIn('force_pending', c.cfg['rules']['demo-connector'])
    def test_pending_force_follows_mapped_connector_when_device_changes(self):
        c = self.controller()
        c.adapter.forced_instances.clear()
        c.submit('force', port='demo-connector', instance='demo-device-0')
        c.tick()
        c.submit('demo_swap'); c.tick()
        self.assertEqual(c.adapter.force_calls, 2)
        self.assertNotIn('force_pending', c.cfg['rules']['demo-connector'])
        self.assertIn('demo-device-1', c.adapter.forced_instances)
        self.assertEqual(self.one.live[0].busid, '1-5')
    def test_force_requires_existing_mapping_and_current_device(self):
        c = self.controller()
        c.submit('force', port='demo-connector', instance='stale-device')
        c.tick()
        self.assertEqual(c.adapter.force_calls, 1)
        self.assertIn('选择当前', c.error)
    def test_mapped_port_always_forces_replug_and_different_device(self):
        c = self.controller()
        self.assertEqual(c.adapter.force_calls, 1)
        c.submit('demo_plug'); c.tick()
        c.adapter.forced_instances.clear()  # Local unbind on absence restored its driver.
        c.submit('demo_plug'); c.tick()
        self.assertEqual(c.adapter.force_calls, 2)
        c.submit('demo_swap'); c.tick()
        self.assertEqual(c.adapter.force_calls, 3)
        self.assertIn('demo-device-1', c.adapter.forced_instances)
        self.assertNotIn('force_instances', c.cfg['rules']['demo-connector'])
    def test_already_forced_mapping_does_not_switch_driver_each_poll(self):
        c = self.controller()
        for _ in range(4):
            c.tick()
        self.assertEqual(c.adapter.force_calls, 1)
        self.assertEqual(len(self.one.live), 1)
    def test_usbipd_own_restart_notifications_do_not_create_detach_attach_loop(self):
        c = self.controller()
        for _ in range(8):
            c.notify_device_change('demo-device-0', 9)
            c.notify_device_change('demo-device-0', 8)
            c.tick()
        c.submit('demo_plug'); c.tick()  # The brief absence during a claim port cycle.
        c.submit('demo_plug'); c.tick()
        self.assertEqual([call[0] for call in self.one.calls], ['attach'])
        self.assertEqual(c.adapter.force_calls, 1)
    def test_existing_ordinary_binding_waits_for_remote_ack_then_forces(self):
        c = self.controller()
        c.adapter.forced_instances.clear()
        scan = c.adapter.scan
        def ordinary_scan():
            ports, rows = scan()
            rows[0]['raw']['PersistedGuid'] = 'ordinary-binding'
            return ports, rows
        c.adapter.scan = ordinary_scan
        self.transport.offline.add('127.0.0.2')
        c.tick(); c.tick()
        self.assertEqual(c.adapter.force_calls, 1)
        self.assertTrue(c.cfg['rules']['demo-connector']['cleanup'])
        self.transport.offline.clear()
        c.tick()
        self.assertFalse(self.one.live)
        self.assertEqual(c.adapter.force_calls, 1)
        c.tick()
        self.assertEqual(c.adapter.force_calls, 2)
        self.assertEqual(len(self.one.live), 1)
    def test_force_failure_never_exports_ordinary_device_and_retries(self):
        c = self.controller()
        force = c.adapter.force_bind
        def failed_force(row):
            raise RuntimeError('driver not ready')
        c.adapter.force_bind = failed_force
        c.submit('demo_swap'); c.tick()
        self.assertFalse(self.one.live)
        self.assertIn('driver not ready', c.states['demo-connector'])
        c.adapter.force_bind = force
        c.tick()
        self.assertEqual(self.one.live[0].busid, '1-5')
        self.assertIn('demo-device-1', c.adapter.forced_instances)
    def test_pending_force_recovery_clears_previous_driver_error(self):
        c = self.controller()
        c.cfg['rules']['demo-connector']['force_pending'] = True
        force = c.adapter.force_bind
        def failed(row):
            raise RuntimeError('driver not ready')
        c.adapter.force_bind = failed
        c.tick()
        self.assertIn('driver not ready', c.error)
        c.adapter.force_bind = force
        c.tick()
        self.assertEqual(c.error, '')
        self.assertEqual(c.action_error, '')
    def test_unmapped_port_is_not_forced_after_rule_removal(self):
        c = self.controller()
        c.submit('remove', port='demo-connector'); c.tick()
        c.submit('demo_swap'); c.tick()
        self.assertEqual(c.adapter.force_calls, 1)
        self.assertFalse(self.one.live)
    def test_legacy_rule_uses_port_policy_after_restart(self):
        c = self.controller()
        c.cfg['rules']['demo-connector']['force_instances'] = ['old-device']
        c.save()
        restarted = Controller(c.path, DemoAdapter, self.transport)
        restarted.adapter.demo('demo_swap')
        restarted.tick()
        self.assertNotIn('force_instances', restarted.cfg['rules']['demo-connector'])
        self.assertIn('demo-device-1', restarted.adapter.forced_instances)
    def test_cannot_delete_active_server_or_edit_address(self):
        c = self.controller()
        c.submit('delete_server', id='one'); c.tick()
        self.assertIn('one', c.cfg['servers'])
        self.assertIn('关联规则', c.error)
        c.submit('server', id='one', name='new', host='127.0.0.8', windows_host='127.0.0.1', port=8787, token=TOKEN)
        c.tick()
        self.assertEqual(c.cfg['servers']['one']['host'], '127.0.0.2')

if __name__ == '__main__':
    unittest.main()
