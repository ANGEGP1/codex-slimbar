"""Offline system route check: <venv>/bin/python -IB scripts/route_probe.py <source-directory>.

All listeners and all allowed destinations are ephemeral IPv4 loopback ports.
Two target ports replace the production allow-list. A third port stands in
for a non-target domain. The temporary trust stores die with this run.
"""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
import http.client
import http.server
import ipaddress
import json
import os
from pathlib import Path
import select
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from mitmproxy import version


HOST = "127.0.0.1"


def certificates(tmp):
    now = datetime.now(timezone.utc)
    ca_key, leaf_key = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
    ca_name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Route probe CA")])
    def issue(key, subject, ca):
        builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(ca_name)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now-timedelta(minutes=5)).not_valid_after(now+timedelta(hours=1))
                   .add_extension(x509.BasicConstraints(ca, None), critical=True)
                   .add_extension(x509.KeyUsage(True, False, not ca, False, False, ca, ca, None, None), True)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False))
        if not ca:
            builder = builder.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(HOST))]), False)
        return builder.sign(ca_key, hashes.SHA256())
    root = issue(ca_key, ca_name, True)
    leaf = issue(leaf_key, x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, HOST)]), False)
    pem = serialization.Encoding.PEM
    (tmp / "root.pem").write_bytes(root.public_bytes(pem))
    (tmp / "leaf.pem").write_bytes(leaf.public_bytes(pem) + leaf_key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp / "leaf.pem")
    return ctx, leaf.public_bytes(serialization.Encoding.DER)


class QuietHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass


class Origin(QuietHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"OK")


class Relay:
    @contextmanager
    def outgoing(self, method, authority):
        # Only these loopback ports may be reached. The destination's record
        # of the peer port independently distinguishes direct and relayed TCP.
        port = self.server.destinations[authority]
        with socket.socket() as sock:
            sock.settimeout(5)
            sock.bind((HOST, 0))
            self.server.events.append((method, port, sock.getsockname()[1]))
            sock.connect((HOST, port))
            yield sock

    def tunnel(self, sock):
        while ready := select.select([self.connection, sock], [], [], 5)[0]:
            for inbound in ready:
                try:
                    if not (data := inbound.recv(65536)):
                        return
                    (sock if inbound is self.connection else self.connection).sendall(data)
                except OSError:
                    return


class Upstream(Relay, QuietHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        assert url.scheme == "http" and url.netloc in self.server.destinations
        with self.outgoing(self.command, url.netloc) as sock:
            sock.sendall(f"GET / HTTP/1.0\r\nHost: {url.netloc}\r\n\r\n".encode())
            while data := sock.recv(65536):
                self.connection.sendall(data)

    def do_CONNECT(self):
        with self.outgoing(self.command, self.path) as sock:
            self.send_response_only(200, "Connection established")
            self.end_headers()
            self.tunnel(sock)


class Socks5(Relay, socketserver.StreamRequestHandler):
    def handle(self):
        read = self.rfile.read
        version, methods = read(2)
        assert version == 5 and 0 in read(methods)
        self.wfile.write(b"\x05\x00")
        assert read(3) == b"\x05\x01\x00"
        kind = read(1)
        if kind == b"\x01":
            host = socket.inet_ntoa(read(4))
        else:
            assert kind == b"\x03", kind
            host = read(read(1)[0]).decode("ascii")
        port = int.from_bytes(read(2), "big")
        with self.outgoing("SOCKS5", f"{host}:{port}") as sock:
            self.wfile.write(b"\x05\x00\x00\x01" + socket.inet_aton(HOST) +
                             sock.getsockname()[1].to_bytes(2, "big"))
            self.tunnel(sock)


class Listener(http.server.ThreadingHTTPServer):
    def get_request(self):
        sock, addr = super().get_request()
        self.arrivals.append(addr[1])
        sock.settimeout(5)
        if self.tls:
            sock = self.tls.wrap_socket(sock, server_side=True)
        return sock, addr


@contextmanager
def listener(handler, tls=None):
    with Listener((HOST, 0), handler) as server:
        server.tls = tls
        server.arrivals = []
        server.events = []
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            yield server
        finally:
            server.shutdown()


@contextmanager
def proxy(tmp, network, helper, allowed):
    with socket.socket() as reservation:
        reservation.bind((HOST, 0))
        port = reservation.getsockname()[1]
    conf = tmp / "conf"
    allow = r"^127\.0\.0\.1(:" + "|:".join(map(str, allowed)) + r")?$"
    code = ("import runpy,sys; ns=runpy.run_path(sys.argv.pop(1));"
            "ns['install'](sys.argv.pop(1),int(sys.argv[sys.argv.index('--listen-port')+1]));"
            "from mitmproxy.tools.main import mitmdump; mitmdump()")
    args = [sys.executable, "-IB", "-c", code, network, helper,
            "--listen-host", HOST, "--listen-port", str(port),
            "--mode", "regular",
            "--set", "connection_strategy=lazy", "--set", "ssl_insecure=false",
            "--set", f"ssl_verify_upstream_trusted_ca={tmp.parent / 'root.pem'}",
            "--set", f"confdir={conf}", "--set", "flow_detail=0",
            "--set", "termlog_verbosity=warn", "--allow-hosts", allow, "-s", network]
    env = dict(HOME=str(tmp), TMPDIR=str(tmp), PATH="/usr/bin:/bin")
    proc = subprocess.Popen(args, cwd=tmp, env=env)
    try:
        for _ in range(150):
            assert proc.poll() is None, "mitmdump exited early"
            try:
                with socket.create_connection((HOST, port), timeout=0.1):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise TimeoutError("proxy startup")
        trust = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        trust.load_verify_locations(tmp.parent / "root.pem")
        trust.load_verify_locations(conf / "mitmproxy-ca-cert.pem")
        yield port, trust, proc
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def request(front, dest, leaf):
    port, trust, proc = front
    assert proc.poll() is None, "proxy unavailable"
    client = (http.client.HTTPSConnection(HOST, port, timeout=4, context=trust)
              if dest.tls else http.client.HTTPConnection(HOST, port, timeout=4))
    peer = "no-TLS" if dest.tls else "plain"
    try:
        if dest.tls:
            client.set_tunnel(HOST, dest.server_port)
            client.connect()
            peer = "original" if client.sock.getpeercert(binary_form=True) == leaf else "mitm"
        path = "/synthetic?not-for-helper=1"
        client.request("GET", path if dest.tls else f"http://{HOST}:{dest.server_port}{path}")
        resp = client.getresponse()
        return resp.status, resp.read() == b"OK", peer
    except (OSError, http.client.HTTPException) as exc:
        return type(exc).__name__, False, peer
    finally:
        client.close()


def system_route(tmp, kind, upstream):
    helper = tmp / "system-route"
    decision = {"type": kind}
    if upstream:
        decision.update(host=HOST, port=upstream.server_port)
    helper.write_text("#!/bin/sh\n"
                      "IFS= read -r url || exit 1\n"
                      "printf '%s\\n' \"$url\" >> \"$0.calls\"\n"
                      f"printf '%s\\n' '{json.dumps(decision)}'\n")
    helper.chmod(0o700)
    return helper


def exercise(tmp, network, origins, kind, leaf):
    tmp.mkdir()
    with ExitStack() as stack:
        handler = {"http": Upstream, "socks": Socks5}.get(kind)
        upstream = stack.enter_context(listener(handler)) if handler else None
        if upstream:
            upstream.destinations = {f"{HOST}:{o.server_port}": o.server_port for o in origins}
        helper = system_route(tmp, kind, upstream)
        front = stack.enter_context(proxy(tmp, network, helper, [o.server_port for o in origins[:2]]))
        expected_calls = {f"{'https' if o.tls else 'http'}://{HOST}:{o.server_port}/" for o in origins}
        for offline in ((False, True) if upstream else (False,)):
            if offline:
                upstream.shutdown()
                upstream.server_close()
            for origin, peer in zip(origins, ("plain", "mitm", "original")):
                before = len(origin.arrivals)
                if upstream:
                    upstream.events.clear()
                status, ok, actual = request(front, origin, leaf)
                events = upstream.events if upstream else []
                arrivals = origin.arrivals[before:]
                methods = ("SOCKS5",) if kind == "socks" else (
                    ("CONNECT",) if origin.tls else ("GET", "CONNECT"))
                via = [port for method, dst, port in events
                       if dst == origin.server_port and method in methods]
                label = kind + ("-offline" if offline else "")
                print(label, peer, status, actual, "via", len(via), "origin", len(arrivals), flush=True)
                assert front[2].poll() is None, "proxy stopped"
                if offline or kind == "error":
                    assert not arrivals and not events and not ok, "unintended direct connection"
                    assert isinstance(status, str) or 400 <= status < 600, status
                else:
                    assert status == 200 and ok and actual == peer and arrivals
                    if upstream:
                        assert sorted(arrivals) == sorted(via), "unexpected outbound route"
            calls = (tmp / "system-route.calls").read_text().splitlines()
            assert set(calls) == expected_calls, (calls, expected_calls)


def main(tmp, src):
    print("mitmproxy", version.VERSION, flush=True)
    network = src / "scripts/network.py"
    assert network.is_file(), network
    tls, leaf = certificates(tmp)
    with ExitStack() as stack:
        origins = [stack.enter_context(listener(Origin, ctx)) for ctx in (None, tls, tls)]
        for kind in ("http", "socks", "direct", "error"):
            exercise(tmp / kind, network, origins, kind, leaf)
    print("PASS HTTP + SOCKS5 + DIRECT, route schemes and no direct fallback")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not __debug__:
        sys.exit("Use: <venv>/bin/python -IB scripts/route_probe.py <source-directory>")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as private:
        main(Path(private), Path(sys.argv[1]).resolve())
