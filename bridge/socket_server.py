"""Linux single-port socket listener and private loopback USB/IP bridges."""
import json
import logging
import queue
import socket
import threading
from .common import identifier
from .mux import MAGIC, SYNC, REPLY, Multiplexer, read_exact, read_json, send_json

LOG = logging.getLogger('usb-port-bridge.socket')

class LoopbackBridge:
    def __init__(self, host, session, port=3240):
        self.session, self.alive = session, True
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, port))
        self.sock.listen(16)
        self.address = self.sock.getsockname()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while self.alive:
            try:
                sock, _ = self.sock.accept()
            except OSError:
                return
            session = self.session()
            if session and session.mux.alive:
                try:
                    session.mux.open(sock)
                except Exception:
                    sock.close()
            else:
                sock.close()

    def close(self):
        self.alive = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

class ServerSession:
    def __init__(self, service, client, sock):
        self.service, self.client = service, client
        self.requests = queue.Queue(maxsize=2)
        self.mux = Multiplexer(sock, self.control, on_close=self.disconnected)

    def start(self):
        threading.Thread(target=self.worker, daemon=True).start()
        self.mux.start()

    def control(self, kind, raw):
        if kind != SYNC:
            raise ValueError('无效控制请求')
        body = json.loads(raw)
        self.requests.put_nowait(body)

    def worker(self):
        while self.mux.alive:
            try:
                body = self.requests.get(timeout=1)
            except queue.Empty:
                continue
            revision = body.get('revision') if isinstance(body, dict) else 0
            try:
                with self.service.state.lock:
                    if not self.mux.alive or self.service.sessions.get(self.client) is not self:
                        return
                    result = self.service.state.accept(self.client, body)
            except Exception as exc:
                result = {'revision': revision, 'error': str(exc)}
            try:
                self.mux.send(REPLY, payload=json.dumps(result, separators=(',', ':')).encode())
            except Exception:
                self.mux.close()

    def disconnected(self):
        # Never expire a replacement session's new lease.
        with self.service.state.lock:
            if self.service.sessions.get(self.client) is self:
                self.service.sessions.pop(self.client, None)
                self.service.state.deadlines.pop(self.client, None)
        LOG.info('Client disconnected: %s', self.client)

class SocketService:
    def __init__(self, state, listen, port, endpoint=None, bridge_port=3240):
        self.state, self.endpoint, self.bridge_port = state, endpoint, bridge_port
        self.sessions, self.bridges = {}, {}
        self.alive = True
        self.handshakes = threading.BoundedSemaphore(16)
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((listen, port))
        self.sock.listen(16)
        self.address = self.sock.getsockname()
        # Recreate persisted endpoint ownership so crash leftovers can be cleaned.
        for client, host in state.data.get('endpoints', {}).items():
            self.state.clients[client] = {'windows_host': host}

    def register(self, client):
        with self.state.lock:
            endpoints = self.state.data.setdefault('endpoints', {})
            if client not in endpoints:
                if len(endpoints) >= 256:
                    raise RuntimeError('客户端数量已达上限')
                used = set(endpoints.values())
                index = next(i for i in range(1, 65535) if f'127.77.{i//256}.{i%256}' not in used)
                endpoints[client] = self.endpoint(index) if self.endpoint else f'127.77.{index//256}.{index%256}'
                self.state.save()
            host = endpoints[client]
            self.state.clients[client] = {'windows_host': host}
            if client not in self.bridges:
                self.bridges[client] = LoopbackBridge(host, lambda c=client: self.sessions.get(c), self.bridge_port)

    def run(self):
        while self.alive:
            try:
                sock, peer = self.sock.accept()
            except OSError:
                return
            if not self.handshakes.acquire(False):
                sock.close()
                continue
            threading.Thread(target=self.handshake, args=(sock, peer), daemon=True).start()

    def handshake(self, sock, peer):
        session = None
        try:
            sock.settimeout(5)
            if read_exact(sock, 4) != MAGIC:
                raise ValueError('需要 USB Port Bridge 0.3 Socket 客户端')
            hello = read_json(sock)
            if not isinstance(hello, dict) or set(hello) != {'client', 'version'} or hello['version'] != 3:
                raise ValueError('Socket 协议版本不匹配')
            client = identifier(hello['client'])
            self.register(client)
            session = ServerSession(self, client, sock)
            with self.state.lock:
                previous = self.sessions.get(client)
                self.sessions[client] = session
                if previous:
                    previous.mux.close()
            send_json(sock, {'ok': True, 'version': 3})
            session.start()
            LOG.info('Socket client connected: %s from %s', client, peer[0])
        except Exception as exc:
            LOG.info('Socket handshake failed: %s', exc)
            if session:
                session.mux.close()
            sock.close()
        finally:
            self.handshakes.release()

    def close(self):
        self.alive = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        for session in list(self.sessions.values()):
            session.mux.close()
        for bridge in list(self.bridges.values()):
            bridge.close()
