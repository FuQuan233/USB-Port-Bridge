import json
import os
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
import unittest
from bridge.client import Controller, DemoAdapter
from bridge.mux import Multiplexer, MAGIC, HEADER, MAX_FRAME, DATA, read_exact
from bridge.server import State
from bridge.socket_server import SocketService
from bridge.socket_transport import SocketTransport
from test_bridge import FakeUsbip

def eventually(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError('Condition did not converge')

class MuxTests(unittest.TestCase):
    def setUp(self):
        self.a, self.b = socket.socketpair()
        self.targets = []
        self.controls = []
        def target():
            local, peer = socket.socketpair()
            self.targets.append(peer)
            return local
        self.server = Multiplexer(self.a, lambda kind, raw: self.controls.append(raw))
        self.client = Multiplexer(self.b, lambda kind, raw: self.controls.append(raw), on_open=target)
        self.server.start(); self.client.start()
        self.sockets = []
    def tearDown(self):
        self.server.close(); self.client.close()
        for s in self.sockets + self.targets:
            s.close()
    def channel(self):
        local, peer = socket.socketpair()
        peer.settimeout(10)
        self.sockets.append(peer)
        self.server.open(local)
        count = len(self.sockets)
        eventually(lambda: len(self.targets) == count)
        self.targets[-1].settimeout(10)
        return peer, self.targets[-1]
    def test_bidirectional_large_payload_with_credit_and_half_close(self):
        src, dst = self.channel()
        data = os.urandom(2 * 1024 * 1024)
        result = []
        def receiver():
            result.append(read_exact(dst, len(data)))
            self.assertEqual(dst.recv(1), b'')
            dst.sendall(b'complete')
            dst.shutdown(socket.SHUT_WR)
        t = threading.Thread(target=receiver)
        t.start()
        src.sendall(data)
        src.shutdown(socket.SHUT_WR)
        self.assertEqual(read_exact(src, 8), b'complete')
        self.assertEqual(src.recv(1), b'')
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(result, [data])
    def test_two_device_channels_do_not_mix_data(self):
        a, aa = self.channel(); b, bb = self.channel()
        a.sendall(b'first'); b.sendall(b'second')
        self.assertEqual(read_exact(aa, 5), b'first')
        self.assertEqual(read_exact(bb, 6), b'second')
        aa.sendall(b'1'); bb.sendall(b'2')
        self.assertEqual(a.recv(1), b'1'); self.assertEqual(b.recv(1), b'2')
    def test_backpressured_channel_does_not_block_control(self):
        a, aa = self.channel()
        # Fill the per-stream window while the destination deliberately does not read.
        threading.Thread(target=lambda: self.safe_send(a, b'x' * (1024 * 1024)), daemon=True).start()
        from bridge.mux import SYNC
        self.server.send(SYNC, payload=b'control-still-live')
        eventually(lambda: b'control-still-live' in self.controls)
        self.assertTrue(self.server.alive and self.client.alive)
    @staticmethod
    def safe_send(sock, data):
        try:
            sock.sendall(data)
        except OSError:
            pass
    def test_session_disconnect_closes_device_streams(self):
        a, aa = self.channel()
        self.client.close()
        self.assertEqual(a.recv(1), b'')
        self.assertEqual(aa.recv(1), b'')
    def test_oversize_frame_is_rejected(self):
        self.b.sendall(HEADER.pack(DATA, 1, MAX_FRAME + 1))
        eventually(lambda: not self.server.alive)

class SocketControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.adapter = FakeUsbip()
        self.state = State(self.root/'state.json', {}, self.adapter)
        self.service = SocketService(self.state, '127.0.0.1', 0, endpoint=lambda i:'127.0.0.1', bridge_port=0)
        self.thread = threading.Thread(target=self.service.run, daemon=True)
        self.thread.start()
        self.transport = SocketTransport()
        self.server = {'name':'Socket server', 'host':'127.0.0.1', 'port':self.service.address[1]}
    def tearDown(self):
        self.transport.close()
        self.service.close()
        # A closed socket handshake/reconcile can still be writing its journal.
        for _ in range(50):
            if not self.service.sessions:
                break
            time.sleep(.01)
        self.temp.cleanup()
    def body(self, revision, bus='1-1', epoch='a'):
        return {'revision':revision,'devices':[{'rule':'rule1','busid':bus,'incarnation':epoch}]}
    def test_no_token_no_source_ip_needed_and_connection_reused(self):
        result = self.transport.sync(self.server, 'automatic_id', self.body(1))
        self.assertEqual(result['actual'][0]['status'], 'attached')
        session = next(iter(self.transport.sessions.values()))
        result = self.transport.sync(self.server, 'automatic_id', self.body(2))
        self.assertIs(session, next(iter(self.transport.sessions.values())))
        self.assertEqual(len(self.adapter.calls), 1)
    def test_socket_disconnect_expires_lease_and_reconnect_uses_latest(self):
        self.transport.sync(self.server, 'automatic_id', self.body(1))
        self.transport.close()
        eventually(lambda: not self.state.deadlines)
        self.state.reconcile()
        self.assertFalse(self.adapter.live)
        self.transport.sync(self.server, 'automatic_id', self.body(2, '1-13', 'new'))
        self.assertEqual(self.adapter.live[0].busid, '1-13')
    def test_stale_control_revision_is_rejected(self):
        self.transport.sync(self.server, 'automatic_id', self.body(2))
        with self.assertRaisesRegex(RuntimeError, 'Stale'):
            self.transport.sync(self.server, 'automatic_id', self.body(1))

    def test_control_snapshot_failure_keeps_usb_stream_and_socket_alive(self):
        target, application = socket.socketpair()
        application.settimeout(5)
        transport = SocketTransport(target=lambda: target)
        local = None
        try:
            transport.sync(self.server, 'automatic_id', {'revision': 1, 'devices': []})
            session = next(iter(transport.sessions.values()))
            local = socket.create_connection(self.service.bridges['automatic_id'].address, timeout=5)
            local.sendall(b'a')
            self.assertEqual(application.recv(1), b'a')
            original = self.adapter.snapshot
            def failed_snapshot():
                raise RuntimeError('temporary missing vhci record')
            self.adapter.snapshot = failed_snapshot
            with self.assertRaisesRegex(RuntimeError, 'missing vhci record'):
                transport.sync(self.server, 'automatic_id', {'revision': 2, 'devices': []})
            self.assertTrue(session.mux.alive)
            local.sendall(b'b')
            self.assertEqual(application.recv(1), b'b')
            self.adapter.snapshot = original
            transport.sync(self.server, 'automatic_id', {'revision': 3, 'devices': []})
            self.assertIs(session, next(iter(transport.sessions.values())))
        finally:
            if local:
                local.close()
            transport.close()
            application.close()
    def test_client_controller_without_credentials(self):
        c = Controller(self.root/'client.json', DemoAdapter, self.transport)
        c.submit('server', id='socket', **self.server)
        c.tick()
        c.submit('map', port='demo-connector', target='socket'); c.tick()
        self.assertEqual(c.states['demo-connector'], '已挂接')
        self.assertNotIn('token', c.cfg['servers']['socket'])
        self.assertNotIn('windows_host', c.cfg['servers']['socket'])
        c.submit('remove', port='demo-connector'); c.tick()
        self.assertFalse(self.adapter.live)
    def test_usb_loopback_payload_uses_same_outbound_socket(self):
        target, application = socket.socketpair()
        application.settimeout(5)
        transport = SocketTransport(target=lambda: target)
        try:
            transport.sync(self.server, 'automatic_id', {'revision':1,'devices':[]})
            bridge = self.service.bridges['automatic_id']
            local = socket.create_connection(bridge.address, timeout=5)
            try:
                local.sendall(b'USB import bytes')
                self.assertEqual(read_exact(application, 16), b'USB import bytes')
                application.sendall(b'USB reply')
                self.assertEqual(read_exact(local, 9), b'USB reply')
                self.assertEqual(len(transport.sessions), 1)
            finally:
                local.close()
        finally:
            transport.close(); application.close()

if __name__ == '__main__':
    unittest.main()
