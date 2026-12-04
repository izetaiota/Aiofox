"""Test doubles for proxies, both on 127.0.0.1 with a port of their own.

``ForwardProxy`` answers as an HTTP forward proxy: it relays absolute-form
requests to their target and writes down what it was asked for. ``Socks5Server``
answers as a SOCKS5 server without authentication. ``HangingUpProxy`` and
``ClosedProxy`` are proxies that cannot be used.
"""
import socket
import socketserver
import threading

from urllib.parse import urlsplit

_REFUSED = b'HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n'


def _closed_port():
    """A port nothing listens on: a proxy there refuses every connection."""
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def _serve(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return thread


class _ForwardHandler(socketserver.BaseRequestHandler):
    """One request, relayed to its target; the answer comes back as it is."""

    def handle(self):
        conn = self.request
        conn.settimeout(10)
        data = b''
        while b'\r\n\r\n' not in data:
            chunk = conn.recv(4096)
            if not chunk:
                return
            data += chunk
        head, _, rest = data.partition(b'\r\n\r\n')
        lines = head.decode('latin-1').split('\r\n')
        method, target, version = lines[0].split(' ', 2)
        headers = [line for line in lines[1:]
                   if not line.lower().startswith(('proxy-', 'connection'))]
        parts = urlsplit(target)
        path = (parts.path or '/') + (f'?{parts.query}' if parts.query else '')
        self.server.log.append((method, path))
        if any(path.startswith(prefix) for prefix in self.server.refuses):
            self.server.refused += 1
            conn.sendall(_REFUSED)
            return
        length = next((int(line.split(':', 1)[1]) for line in headers
                       if line.lower().startswith('content-length')), 0)
        try:
            upstream = socket.create_connection((parts.hostname, parts.port or 80), timeout=10)
        except OSError:
            conn.sendall(_REFUSED)
            return
        with upstream:
            upstream.settimeout(10)
            relay = [f'{method} {path} {version}'] + headers + ['Connection: close']
            upstream.sendall('\r\n'.join(relay).encode('latin-1') + b'\r\n\r\n' + rest[:length])
            while True:
                chunk = upstream.recv(65536)
                if not chunk:
                    break
                conn.sendall(chunk)
        conn.close()


class ForwardProxy(socketserver.ThreadingTCPServer):
    """An HTTP forward proxy.

    ``log`` has a (method, path) entry per request relayed. A path that starts
    with one of ``refuses`` is answered with 502 instead, as a proxy that
    cannot reach its target would.
    """

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address=('127.0.0.1', 0)):
        super().__init__(address, _ForwardHandler)
        self.log = []
        self.refuses = ()
        self.refused = 0
        self.thread = _serve(self)
        self.port = self.server_address[1]
        self.url = f'http://127.0.0.1:{self.port}'

    def close(self):
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=5)


def _pump(source, target):
    """All one socket gives, to the other, until one of them closes."""
    try:
        while True:
            chunk = source.recv(65536)
            if not chunk:
                break
            target.sendall(chunk)
    except OSError:
        pass
    finally:
        for sock in (source, target):
            try:
                sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass


class _SocksHandler(socketserver.BaseRequestHandler):
    """One CONNECT request, relayed to its target both ways."""

    def handle(self):
        conn = self.request
        conn.settimeout(10)

        def read(count):
            data = b''
            while len(data) < count:
                chunk = conn.recv(count - len(data))
                if not chunk:
                    raise ConnectionError('the client left')
                data += chunk
            return data

        try:
            version, methods = read(2)
            read(methods)
            conn.sendall(b'\x05\x00')  # no authentication
            version, command, _, kind = read(4)
            if kind == 1:
                host = socket.inet_ntoa(read(4))
            elif kind == 4:
                host = socket.inet_ntop(socket.AF_INET6, read(16))
            else:
                host = read(read(1)[0]).decode('idna')
            port = int.from_bytes(read(2), 'big')
            self.server.log.append((host, port))
            upstream = socket.create_connection((host, port), timeout=10)
        except (OSError, ValueError):
            # refused: the reply says so, with no address in it
            conn.sendall(b'\x05\x05\x00\x01' + b'\x00' * 6)
            return
        with upstream:
            upstream.settimeout(10)
            conn.sendall(b'\x05\x00\x00\x01' + b'\x00' * 6)
            threading.Thread(target=_pump, args=(conn, upstream), daemon=True).start()
            _pump(upstream, conn)


class Socks5Server(socketserver.ThreadingTCPServer):
    """A SOCKS5 server without authentication.

    ``log`` has a (host, port) entry per connection asked for: requests that
    follow each other on one connection count once.
    """

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address=('127.0.0.1', 0)):
        super().__init__(address, _SocksHandler)
        self.log = []
        self.thread = _serve(self)
        self.port = self.server_address[1]
        self.url = f'socks5://127.0.0.1:{self.port}'

    def close(self):
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=5)


class _HangUpHandler(socketserver.BaseRequestHandler):
    """Accepts the connection, and that is all: the client gets nothing and an end."""

    def handle(self):
        self.server.hung_up += 1


class HangingUpProxy(socketserver.ThreadingTCPServer):
    """A proxy that is there but hangs up on every client: nothing answers it, and at once.

    (A port nothing listens on refuses the connection too, but on Windows only
    after a couple of seconds of trying.)
    """

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address=('127.0.0.1', 0)):
        super().__init__(address, _HangUpHandler)
        self.hung_up = 0
        self.thread = _serve(self)
        self.port = self.server_address[1]
        self.url = f'http://127.0.0.1:{self.port}'

    def close(self):
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=5)


class ClosedProxy:
    """A proxy that is not there: its port refuses every connection."""

    def __init__(self):
        self.port = _closed_port()
        self.url = f'http://127.0.0.1:{self.port}'

    @staticmethod
    def close():
        pass
