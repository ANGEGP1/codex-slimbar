"""macOS route selection for the bundled proxy's outbound TCP sockets.

The pinned Python 3.12 / mitmproxy runtime opens server sockets with
asyncio.open_connection. Use a dedicated event loop in this process only:
both TLS-inspected and opaque connections go through the same dialer. No
second listener, shell invocation, global proxy changes or stored URL history.
"""
import asyncio
import contextvars
import ipaddress
import json
import os
import re
import socket
import subprocess


class RouteError(OSError):
    def __init__(self, code=70):
        self.code = code
        super().__init__("System proxy route unavailable")


def hostname(value):
    if not isinstance(value, str) or not value or len(value) > 255:
        raise RouteError()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        encoded = value.encode("idna").decode("ascii")
        if len(encoded) > 253 or not re.fullmatch(r"[a-zA-Z0-9_.-]+", encoded):
            raise RouteError()
        return encoded


def authority(host, port):
    if not (type(port) is int and 0 < port <= 65535):
        raise RouteError()
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def resolve(helper, scheme, host, port):
    # Only the origin is needed. Never send paths, headers or query strings.
    url = scheme + "://" + authority(hostname(host), port) + "/\n"
    try:
        result = subprocess.run([helper], input=url.encode("ascii"), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=7, check=False)
        obj = json.loads(result.stdout)
        if not isinstance(obj, dict):
            raise RouteError()
        if result.returncode or "error" in obj:
            code = str(obj.get("error", ""))
            if "pac" in code or "wpad" in code:
                raise RouteError(71)
            if "auth" in code or "credential" in code:
                raise RouteError(72)
            raise RouteError()
        kind = obj.get("type")
        if kind == "direct":
            return (kind, None, None)
        if kind not in ("http", "socks"):
            raise RouteError()
        proxy = hostname(obj.get("host"))
        number = obj.get("port")
        authority(proxy, number)
        return (kind, proxy, number)
    except RouteError:
        raise
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
        raise RouteError() from None


def is_self(ip, port, listener):
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return port == listener and (addr.is_loopback or addr.is_unspecified)


def preflight(helper, listener):
    # Validate routing and reachability of the chosen proxy. No requests to
    # the destination service or login credentials are needed at startup.
    kind, proxy, port = resolve(helper, "https", "chatgpt.com", 443)
    if proxy is not None:
        try:
            with socket.create_connection((proxy, port), timeout=2) as sock:
                if is_self(sock.getpeername()[0], port, listener):
                    raise RouteError(73)
        except RouteError:
            raise
        except OSError:
            raise RouteError(74) from None
    return kind


async def receive(loop, sock, n):
    buf = bytearray()
    while len(buf) < n:
        part = await loop.sock_recv(sock, n - len(buf))
        if not part:
            raise RouteError(74)
        buf.extend(part)
    return bytes(buf)


async def http_tunnel(loop, sock, host, port):
    target = authority(host, port).encode("ascii")
    await loop.sock_sendall(sock, b"CONNECT " + target + b" HTTP/1.1\r\nHost: " + target + b"\r\n\r\n")
    # Never consume a byte of the destination protocol after the CONNECT reply.
    head = bytearray()
    while not head.endswith(b"\r\n\r\n"):
        if len(head) >= 16384:
            raise RouteError(74)
        head.extend(await receive(loop, sock, 1))
    status = head.partition(b"\r\n")[0].split()
    if len(status) < 2 or status[0] not in (b"HTTP/1.0", b"HTTP/1.1") or status[1] != b"200":
        raise RouteError(72 if status[1:2] == [b"407"] else 74)


async def socks_tunnel(loop, sock, host, port):
    # SOCKS5, no authentication. Resolve the target at the configured proxy.
    await loop.sock_sendall(sock, b"\x05\x01\x00")
    if await receive(loop, sock, 2) != b"\x05\x00":
        raise RouteError(72)
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        name = host.encode("ascii")
        target = bytes((3, len(name))) + name
    else:
        target = bytes((1 if addr.version == 4 else 4,)) + addr.packed
    await loop.sock_sendall(sock, b"\x05\x01\x00" + target + port.to_bytes(2, "big"))
    reply = await receive(loop, sock, 4)
    if reply[:3] != b"\x05\x00\x00":
        raise RouteError(74)
    n = {1: 4, 4: 16}.get(reply[3])
    if reply[3] == 3:
        n = (await receive(loop, sock, 1))[0]
    if not n:
        raise RouteError(74)
    await receive(loop, sock, n + 2)


class SystemLoop(asyncio.SelectorEventLoop):
    def __init__(self, helper, listener):
        super().__init__()
        self.helper = helper
        self.listener = listener
        self.tunnels = set()
        self.scheme = contextvars.ContextVar("slim_scheme", default=None)
        self.resolvers = asyncio.Semaphore(4)
        self.route_changed = None

    def report(self, host, kind, error=None):
        if self.route_changed and host in ("chatgpt.com", "chat.openai.com"):
            try:
                self.route_changed(kind, error)
            except OSError:
                pass  # Diagnostics must never affect an established connection.

    async def connect_proxy(self, proxy, port):
        for family, typ, proto, _, addr in await self.getaddrinfo(proxy, port, type=socket.SOCK_STREAM):
            if is_self(addr[0], port, self.listener):
                raise RouteError(73)
            sock = socket.socket(family, typ, proto)
            sock.setblocking(False)
            try:
                await self.sock_connect(sock, addr)
                return sock
            except OSError:
                sock.close()
            except BaseException:
                sock.close()
                raise
        raise RouteError(74)

    async def create_connection(self, protocol_factory, host=None, port=None, **options):
        if host is None:
            return await super().create_connection(protocol_factory, host, port, **options)
        kind = None
        try:
            host = hostname(host)
            authority(host, port)
            scheme = self.scheme.get()
            if scheme not in ("http", "https"):
                raise RouteError()
            async with self.resolvers:
                route = await asyncio.to_thread(resolve, self.helper, scheme, host, port)
            kind, proxy, number = route
            if kind == "direct":
                if port == self.listener:
                    addresses = await self.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                    if any(is_self(a[4][0], port, self.listener) for a in addresses):
                        raise RouteError(73)
                connection = await super().create_connection(protocol_factory, host, port, **options)
                self.report(host, kind)
                return connection
            if options.pop("local_addr", None) is not None or options.get("sock") is not None:
                raise RouteError()
            async with asyncio.timeout(12):
                sock = await self.connect_proxy(proxy, number)
                try:
                    tunnel = http_tunnel if kind == "http" else socks_tunnel
                    await tunnel(self, sock, host, port)
                    connection = await super().create_connection(protocol_factory, sock=sock, **options)
                    self.report(host, kind)
                    return connection
                except BaseException:
                    sock.close()
                    raise
        except (ValueError, UnicodeError):
            self.report(host, kind, 70)
            raise RouteError() from None
        except OSError as exc:
            self.report(host, kind, getattr(exc, "code", 75 if kind == "direct" else 74))
            raise


def install(helper, listener):
    class Policy(asyncio.DefaultEventLoopPolicy):
        def new_event_loop(self):
            return SystemLoop(os.fspath(helper), listener)
    asyncio.set_event_loop_policy(Policy())


def http_connect(flow):
    asyncio.get_running_loop().tunnels.add(flow.client_conn.id)


def client_disconnected(client):
    asyncio.get_running_loop().tunnels.discard(client.id)


def server_connect(data):
    loop = asyncio.get_running_loop()
    if data.server.transport_protocol != "tcp" or not hasattr(loop, "scheme"):
        data.server.error = "Unsupported system route"
        return
    loop.scheme.set("https" if data.client.id in loop.tunnels or data.client.tls else "http")
