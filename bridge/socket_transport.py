import json
import socket
import threading
from .common import address, identifier
from .mux import MAGIC, SYNC, REPLY, Multiplexer, send_json, read_json

class RemoteStateError(RuntimeError):
    """A valid control error must not tear down unrelated live USB streams."""
    pass

class ClientSession:
    def __init__(self, server, client, target=None):
        self.request_lock = threading.Lock()
        self.event = threading.Event()
        self.reply, self.revision = None, None
        sock = socket.create_connection((address(server['host']), int(server['port'])), timeout=5)
        try:
            sock.sendall(MAGIC)
            send_json(sock, {'client': identifier(client), 'version': 3})
            reply = read_json(sock)
            if reply != {'ok': True, 'version': 3}:
                raise RuntimeError(reply.get('error', 'Socket 服务版本不匹配'))
        except Exception:
            sock.close()
            raise
        self.mux = Multiplexer(sock, self.control,
                               on_open=target or (lambda: socket.create_connection(('127.0.0.1', 3240), timeout=3)),
                               on_close=self.event.set)
        self.mux.start()

    def control(self, kind, raw):
        if kind != REPLY:
            raise ValueError('无效控制响应')
        reply = json.loads(raw)
        if reply.get('revision') != self.revision:
            raise ValueError('控制响应修订号不匹配')
        self.reply = reply
        self.event.set()

    def sync(self, body):
        with self.request_lock:
            self.reply, self.revision = None, body['revision']
            self.event.clear()
            self.mux.send(SYNC, payload=json.dumps(body, separators=(',', ':')).encode())
            if not self.event.wait(20) or not self.mux.alive:
                self.mux.close()
                raise ConnectionError(self.mux.error or 'Socket 连接超时，正在重新连接')
            if not self.reply or 'actual' not in self.reply:
                if self.reply and isinstance(self.reply.get('error'), str):
                    raise RemoteStateError(self.reply['error'])
                raise ValueError('无效状态响应')
            return self.reply

class SocketTransport:
    def __init__(self, target=None):
        self.sessions, self.target = {}, target

    def sync(self, server, client, body):
        key = (server['host'], int(server['port']), client)
        session = self.sessions.get(key)
        if not session or not session.mux.alive:
            session = ClientSession(server, client, self.target)
            self.sessions[key] = session
        try:
            return session.sync(body)
        except RemoteStateError:
            raise
        except Exception:
            session.mux.close()
            self.sessions.pop(key, None)
            raise

    def close(self):
        for session in list(self.sessions.values()):
            session.mux.close()
        self.sessions.clear()
