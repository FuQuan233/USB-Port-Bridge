"""One outbound TCP socket multiplexes control and flow-controlled USB streams."""
import json
import queue
import socket
import struct
import threading

MAGIC = b'UPB3'
HEADER = struct.Struct('!BII')
SYNC, REPLY, OPEN, DATA, CLOSE, CREDIT, FIN = range(1, 8)
MAX_FRAME = 65536
WINDOW = 262144
MAX_STREAMS = 32

def read_exact(sock, size):
    parts = bytearray()
    while len(parts) < size:
        data = sock.recv(size - len(parts))
        if not data:
            raise ConnectionError('Socket 连接已断开')
        parts.extend(data)
    return bytes(parts)

def send_json(sock, value):
    data = json.dumps(value, separators=(',', ':')).encode('utf-8')
    if len(data) > 4096:
        raise ValueError('握手过大')
    sock.sendall(struct.pack('!I', len(data)) + data)

def read_json(sock):
    size = struct.unpack('!I', read_exact(sock, 4))[0]
    if not 0 < size <= 4096:
        raise ValueError('握手长度无效')
    return json.loads(read_exact(sock, size))

class Stream:
    def __init__(self, owner, channel, sock):
        self.owner, self.channel, self.sock = owner, channel, sock
        self.credit, self.remaining = WINDOW, WINDOW
        self.condition = threading.Condition()
        self.alive = True
        self.read_done = self.write_done = False
        self.queue = queue.Queue(maxsize=128)

    def start(self):
        self.sock.settimeout(None)
        if self.sock.family in (socket.AF_INET, socket.AF_INET6):
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        threading.Thread(target=self.reader, daemon=True).start()
        threading.Thread(target=self.writer, daemon=True).start()

    def reader(self):
        try:
            while self.alive and self.owner.alive:
                with self.condition:
                    while self.alive and self.owner.alive and not self.credit:
                        self.condition.wait(1)
                    if not self.alive or not self.owner.alive:
                        return
                    size = min(32768, self.credit)
                data = self.sock.recv(size)
                if not data:
                    self.read_done = True
                    self.owner.send(FIN, self.channel)
                    if self.write_done:
                        self.owner.drop(self.channel, False)
                    return
                with self.condition:
                    self.credit -= len(data)
                self.owner.send(DATA, self.channel, data)
        except (OSError, ConnectionError):
            self.owner.drop(self.channel)

    def writer(self):
        try:
            while self.alive and self.owner.alive:
                try:
                    data = self.queue.get(timeout=1)
                except queue.Empty:
                    continue
                if data is None:
                    self.write_done = True
                    try:
                        self.sock.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    if self.read_done:
                        self.owner.drop(self.channel, False)
                    return
                self.sock.sendall(data)
                with self.condition:
                    self.remaining += len(data)
                self.owner.send(CREDIT, self.channel, struct.pack('!I', len(data)))
        except (OSError, ConnectionError):
            self.owner.drop(self.channel)

    def receive(self, data):
        with self.condition:
            if not data or len(data) > self.remaining:
                raise ValueError('USB 数据超过流量窗口')
            self.remaining -= len(data)
        try:
            self.queue.put_nowait(data)
        except queue.Full:
            raise ValueError('USB 数据分片过多')

    def add_credit(self, data):
        if len(data) != 4:
            raise ValueError('窗口更新无效')
        amount = struct.unpack('!I', data)[0]
        with self.condition:
            if not amount or self.credit + amount > WINDOW:
                raise ValueError('窗口更新越界')
            self.credit += amount
            self.condition.notify_all()

    def close(self):
        self.alive = False
        with self.condition:
            self.condition.notify_all()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

class Multiplexer:
    def __init__(self, sock, control, on_open=None, on_close=None):
        self.sock, self.control, self.on_open, self.on_close = sock, control, on_open, on_close
        self.sock.settimeout(30)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if self.sock.family in (socket.AF_INET, socket.AF_INET6):
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.write_lock, self.stream_lock = threading.RLock(), threading.RLock()
        self.streams, self.next_channel = {}, 1
        self.alive = True
        self.error = ''

    def start(self):
        threading.Thread(target=self.reader, daemon=True).start()

    def send(self, kind, channel=0, payload=b''):
        if len(payload) > MAX_FRAME:
            raise ValueError('Socket 帧过大')
        with self.write_lock:
            if not self.alive:
                raise ConnectionError(self.error or 'Socket 已断开')
            self.sock.sendall(HEADER.pack(kind, channel, len(payload)) + payload)

    def open(self, sock):
        with self.stream_lock:
            if len(self.streams) >= MAX_STREAMS or not self.alive:
                sock.close()
                raise ConnectionError('USB 通道不可用或数量已达上限')
            channel = self.next_channel
            self.next_channel += 1
            if channel >= 2**32:
                raise ConnectionError('通道编号已用尽，请重新连接')
            stream = Stream(self, channel, sock)
            self.streams[channel] = stream
        self.send(OPEN, channel)
        stream.start()
        return channel

    def drop(self, channel, notify=True):
        with self.stream_lock:
            stream = self.streams.pop(channel, None)
        if stream:
            stream.close()
            if notify and self.alive:
                try:
                    self.send(CLOSE, channel)
                except OSError:
                    self.close()

    def reader(self):
        try:
            while self.alive:
                kind, channel, size = HEADER.unpack(read_exact(self.sock, HEADER.size))
                if size > MAX_FRAME:
                    raise ValueError('Socket 帧过大')
                data = read_exact(self.sock, size) if size else b''
                if kind in (SYNC, REPLY):
                    if channel:
                        raise ValueError('控制通道编号无效')
                    self.control(kind, data)
                elif kind == OPEN:
                    if not channel or data or not self.on_open:
                        raise ValueError('不允许的 USB 通道请求')
                    with self.stream_lock:
                        if channel in self.streams or len(self.streams) >= MAX_STREAMS:
                            raise ValueError('重复或过多的 USB 通道')
                    try:
                        # The Windows callback can only connect to local usbipd;
                        # no peer-supplied destination or arbitrary TCP forwarding.
                        target = self.on_open()
                    except OSError:
                        self.send(CLOSE, channel)
                        continue
                    stream = Stream(self, channel, target)
                    with self.stream_lock:
                        self.streams[channel] = stream
                    stream.start()
                elif kind == CLOSE:
                    if not channel or data:
                        raise ValueError('关闭帧无效')
                    self.drop(channel, False)
                elif kind == FIN:
                    if not channel or data:
                        raise ValueError('结束帧无效')
                    with self.stream_lock:
                        stream = self.streams.get(channel)
                    if stream:
                        stream.queue.put_nowait(None)
                elif kind in (DATA, CREDIT):
                    with self.stream_lock:
                        stream = self.streams.get(channel)
                    # Late frames after a close are discarded, never reused.
                    if stream:
                        stream.receive(data) if kind == DATA else stream.add_credit(data)
                else:
                    raise ValueError('未知 Socket 帧类型')
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.close()

    def close(self):
        with self.stream_lock:
            if not self.alive:
                return
            self.alive = False
            streams, self.streams = list(self.streams.values()), {}
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        for stream in streams:
            stream.close()
        if self.on_close:
            self.on_close()
