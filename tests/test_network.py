"""System route decisions and tunnel handshakes. No real helper, DNS or network."""
import asyncio
import json
import socket
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from scripts import network as net


def answer(data, code=0):
    return subprocess.CompletedProcess(["fake"], code, json.dumps(data).encode())


class SystemRoute(unittest.TestCase):
    def setUp(self):
        self.run_helper = self.enterContext(patch.object(subprocess, "run"))
        self.connect = self.enterContext(patch.object(socket, "create_connection"))

    def test_invalid_first_route_does_not_fall_back_to_direct(self):
        for reply, code in [
            (answer({"error": "pac_failed", "type": "direct"}), 71),
            (answer({"error": "wpad_unavailable"}), 71),
            (answer({"error": "credentials_required"}, 1), 72),
            (answer({"type": "direct"}, 1), 70),
            (answer({"type": "http", "host": "user:password@proxy.test", "port": 80}), 70),
            (answer({"type": "socks", "host": "proxy.test", "port": True}), 70),
            (answer([{"type": "unsupported"}, {"type": "direct"}]), 70),
            (subprocess.CompletedProcess(["fake"], 0, b"invalid JSON"), 70),
        ]:
            with self.subTest(code=code):
                self.run_helper.return_value = reply
                with self.assertRaises(net.RouteError) as err:
                    net.preflight("fake", 8081)
                self.assertEqual(err.exception.code, code)
                self.assertNotIn("password", str(err.exception))
        self.connect.assert_not_called()

    def test_preflight_nonlocal_proxy_and_unreachable_proxy(self):
        self.run_helper.return_value = answer({"type": "http", "host": "proxy.test", "port": 8081})
        sock = self.connect.return_value.__enter__.return_value
        sock.getpeername.return_value = ("192.0.2.4", 8081)
        self.assertEqual(net.preflight("fake", 8081), "http")
        self.connect.assert_called_once_with(("proxy.test", 8081), timeout=2)
        sock.sendall.assert_not_called()
        self.connect.side_effect = TimeoutError()
        with self.assertRaises(net.RouteError) as err:
            net.preflight("fake", 8081)
        self.assertEqual(err.exception.code, 74)

    def test_ipv6_helper_input_is_origin_only(self):
        self.run_helper.return_value = answer({"type": "direct"})
        self.assertEqual(net.resolve("fake", "https", "2001:db8::7", 443), ("direct", None, None))
        self.assertEqual(self.run_helper.call_args.args, (["fake"],))
        self.assertEqual(self.run_helper.call_args.kwargs["input"], b"https://[2001:db8::7]:443/\n")
        self.assertGreater(self.run_helper.call_args.kwargs["timeout"], 0)
        self.connect.assert_not_called()


class Outbound(unittest.TestCase):
    def setUp(self):
        self.loop = net.SystemLoop("fake", 8081)
        self.addCleanup(self.loop.close)
        self.loop.scheme.set("https")
        self.helper = self.enterContext(patch.object(subprocess, "run"))
        self.dns = self.enterContext(patch.object(self.loop, "getaddrinfo"))
        self.dial = self.enterContext(patch.object(self.loop, "sock_connect"))
        self.transport = self.enterContext(patch.object(asyncio.SelectorEventLoop, "create_connection"))

    def connect(self, host="origin.test", port=443):
        call = self.loop.create_connection(asyncio.Protocol, host, port)
        return self.loop.run_until_complete(asyncio.wait_for(call, 1))

    def handshake(self, kind, reply):
        self.helper.return_value = answer({"type": kind, "host": "relay.test", "port": 1080})
        client, peer = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(peer.close)
        client.setblocking(False)
        peer.settimeout(0.25)
        peer.sendall(reply)
        peer.shutdown(socket.SHUT_WR)
        tunnel = self.enterContext(patch.object(self.loop, "connect_proxy", return_value=client))
        return client, peer, tunnel

    def test_helper_timeout_or_missing_never_dials(self):
        for failure in (subprocess.TimeoutExpired("fake", 7), FileNotFoundError()):
            self.helper.side_effect = failure
            with self.assertRaises(net.RouteError):
                self.connect()
        self.transport.assert_not_awaited()
        self.dns.assert_not_awaited()
        self.dial.assert_not_awaited()

    def test_no_loopback_alias_recursion_for_direct_or_proxy(self):
        for route in ({"type": "direct"}, {"type": "http", "host": "relay.test", "port": 8081}):
            self.helper.return_value = answer(route)
            for ip in ("127.0.0.5", "::1", "::ffff:127.0.0.1", "::", "0.0.0.0"):
                with self.subTest(route=route["type"], ip=ip):
                    self.dns.return_value = [(0, 0, 0, "", (ip, 8081))]
                    with self.assertRaises(net.RouteError) as err:
                        self.connect(port=8081)
                    self.assertEqual(err.exception.code, 73)
        self.transport.assert_not_awaited()
        self.dial.assert_not_awaited()

    def test_proxy_unreachable_resolves_only_proxy(self):
        self.helper.return_value = answer({"type": "socks", "host": "relay.test", "port": 8081})
        addr = ("192.0.2.5", 8081)
        self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", addr)]
        self.dial.side_effect = ConnectionRefusedError()
        with self.assertRaises(net.RouteError) as err:
            self.connect()
        self.assertEqual(err.exception.code, 74)
        self.dns.assert_awaited_once_with("relay.test", 8081, type=socket.SOCK_STREAM)
        self.assertEqual(self.dial.await_args.args[1], addr)
        self.transport.assert_not_awaited()

    def test_proxy_handshake_timeout_closes_socket_without_retry(self):
        client, _, _ = self.handshake("http", b"")
        timeout = asyncio.timeout
        async def stalled(*args):
            await asyncio.Event().wait()
        with (patch.object(net, "http_tunnel", stalled),
              patch.object(asyncio, "timeout", side_effect=lambda seconds: timeout(0)),
              self.assertRaises(TimeoutError)):
            self.connect()
        self.assertEqual(client.fileno(), -1)
        self.transport.assert_not_awaited()
        self.dns.assert_not_awaited()

    def test_socks_domain_goes_to_proxy_without_local_dns_or_credentials(self):
        client, peer, tunnel = self.handshake("socks", b"\x05\x00\x05\x00\x00\x03\x01x\x00\x00DATA")
        self.connect()
        tunnel.assert_awaited_once_with("relay.test", 1080)
        self.assertEqual(peer.recv(256), b"\x05\x01\x00\x05\x01\x00\x03\x0borigin.test\x01\xbb")
        self.assertEqual(client.recv(4), b"DATA")
        self.dns.assert_not_awaited()
        self.transport.assert_awaited_once_with(asyncio.Protocol, sock=client)

    def test_connect_brackets_ipv6_and_leaves_tunnel_bytes(self):
        client, peer, _ = self.handshake("http", b"HTTP/1.1 200 OK\r\nX: y\r\n\r\nDATA")
        self.connect("2001:db8::9")
        self.assertEqual(peer.recv(256), b"CONNECT [2001:db8::9]:443 HTTP/1.1\r\n"
                                         b"Host: [2001:db8::9]:443\r\n\r\n")
        self.assertEqual(client.recv(4), b"DATA")
        self.dns.assert_not_awaited()
        self.transport.assert_awaited_once_with(asyncio.Protocol, sock=client)

    def test_proxy_requiring_auth_or_broken_handshake_does_not_retry_direct(self):
        for kind, reply, expected in (("socks", b"\x05\x02", 72), ("socks", b"\x05\xff", 72),
                                      ("http", b"HTTP/1.1 407 Auth required\r\n\r\n", 72),
                                      ("http", b"HTTP/1.1 200 OK\r\n", 74)):
            with self.subTest(kind=kind, reply=reply):
                client, peer, _ = self.handshake(kind, reply)
                with self.assertRaises(net.RouteError) as err:
                    self.connect()
                self.assertEqual(err.exception.code, expected)
                self.assertEqual(client.fileno(), -1)
                sent = peer.recv(512)
                if kind == "socks":
                    self.assertEqual(sent, b"\x05\x01\x00")
                else:
                    self.assertNotIn(b"authorization", sent.lower())
        self.transport.assert_not_awaited()
        self.dns.assert_not_awaited()

    def test_unknown_scheme_and_udp_are_refused(self):
        self.loop.scheme.set(None)
        with self.assertRaises(net.RouteError):
            self.connect()
        server = SimpleNamespace(transport_protocol="udp", error=None)
        with patch.object(asyncio, "get_running_loop", return_value=self.loop):
            net.server_connect(SimpleNamespace(server=server))
        self.assertTrue(server.error)
        self.helper.assert_not_called()
        self.transport.assert_not_awaited()
