"""Offline regressions on real mitmproxy objects with synthetic request bodies."""
import gzip
import itertools
import os
import unittest
from unittest.mock import patch

from tests import test_slim as fixtures
from tests.test_recent import img, packed, tool
from tests.test_slim import cs, read_events

if fixtures.HAVE_TFLOW and fixtures.HAVE_WS:
    from mitmproxy import http
    from mitmproxy.test import tflow
    from mitmproxy.websocket import WebSocketMessage


PATH = "/backend-api/codex/responses"
RAW = packed([tool(i, img(i)) for i in range(3)])
PRIVATE = "synthetic-private-detail"


@unittest.skipUnless(fixtures.HAVE_TFLOW and fixtures.HAVE_WS, "mitmproxy unavailable")
class TransportEdges(fixtures.TempDirTest):
    def setUp(self):
        super().setUp()
        self.setUpCfg(mode="recent", min_bytes=1, path_mark=cs.Cfg().path_mark)
        self.http = cs.CodexSlim(self.cfg)
        self.ws = fixtures.csw.CodexSlimWS()
        self.ws.cfg = self.cfg
        self.legacy_log = os.path.join(self.tmp, "ws-frames.jsonl")

    def flow(self, path=PATH, ws=False):
        req = http.Request.make("GET" if ws else "POST", "https://chatgpt.com" + path)
        flow = tflow.tflow(req=req, ws=ws)
        if ws:
            flow.websocket.messages.clear()
        else:
            req.content = RAW
        return flow

    def frame(self, flow, body=RAW, client=True):
        msg = WebSocketMessage(1, client, body)
        flow.websocket.messages.append(msg)
        self.ws.websocket_message(flow)
        return msg.content

    def test_late_header_error_restores_framing_and_duplicates(self):
        flow = self.flow()
        headers = flow.request.headers
        del headers["content-length"]
        headers["transfer-encoding"] = "chunked"
        headers["content-md5"] = "original"
        headers["digest"] = "original"
        headers.set_all("x-test", ["one", "two"])
        original = headers.fields
        delete = http.Headers.__delitem__

        def fail_on_digest(h, key):
            if key == "digest":
                raise OSError(PRIVATE)
            delete(h, key)

        with patch.object(http.Headers, "__delitem__", fail_on_digest):
            self.http.request(flow)
        self.assertEqual(flow.request.raw_content, RAW)
        self.assertEqual(flow.request.headers.fields, original)
        self.assertEqual(self.events()[0]["event"], "fallback")
        self.assertNotIn(PRIVATE, str(self.events()))

    def test_ws_deadline_falls_back_and_does_not_affect_next_frame(self):
        flow = self.flow(ws=True)
        self.cfg.budget_ms = 10
        with patch("time.monotonic", side_effect=itertools.count(100)):
            self.assertEqual(self.frame(flow), RAW)
        event, = self.events()
        self.assertEqual((event["event"], event["reason"]), ("fallback", cs.F_BUDGET))
        self.assertNotIn("wire_before", event)
        self.cfg.budget_ms = 3000
        self.assertLess(len(self.frame(flow)), len(RAW))

    def test_interleaved_ws_sessions_have_independent_totals(self):
        a, b = self.flow(ws=True), self.flow(ws=True)
        a1 = self.frame(a)
        b1 = self.frame(b)
        a2 = self.frame(a)
        self.ws.websocket_end(b)
        self.ws.websocket_end(a)
        ends = [e for e in self.events() if e["event"] == "ws-session-end"]
        self.assertEqual([(e["frames_rewritten"], e["wire_in"], e["wire_out"]) for e in ends],
                         [(1, len(RAW), len(b1)), (2, len(RAW)*2, len(a1)+len(a2))])

    def test_ws_failed_counter_commit_never_forwards_an_unlogged_rewrite(self):
        class BrokenMetadata(dict):
            def __setitem__(self, key, value):
                raise ValueError(PRIVATE)

        for metadata in (BrokenMetadata(), {fixtures.csw._SESSION: {"wire_in": PRIVATE}}):
            flow = self.flow(ws=True)
            flow.metadata = metadata
            self.assertEqual(self.frame(flow), RAW)
            self.ws.websocket_end(flow)
        self.assertEqual([e["event"] for e in self.events()], ["fallback", "fallback"])
        self.assertNotIn(PRIVATE, str(self.events()))

    def test_only_response_endpoint_is_rewritten(self):
        for path in ("/backend-api/other", PATH + "-other", "/prefix" + PATH, "/other?q=" + PATH,
                     PATH + "//", PATH + "///?flag=1"):
            with self.subTest(path=path):
                flow = self.flow(path)
                self.http.request(flow)
                self.assertEqual(flow.request.raw_content, RAW)
                self.assertEqual(self.frame(self.flow(path, ws=True)), RAW)
        endpoint = PATH + "?flag=1"
        flow = self.flow(endpoint)
        self.http.request(flow)
        self.assertLess(len(flow.request.raw_content), len(RAW))
        self.assertEqual(self.frame(self.flow(endpoint, ws=True)), flow.request.raw_content)
        self.assertEqual(self.frame(self.flow(PATH + "/?flag=1", ws=True)), flow.request.raw_content)

    def test_ws_only_retains_current_message_for_target_connections(self):
        flow = self.flow(ws=True)
        self.cfg.min_bytes = len(RAW) + 1
        for n in range(40):
            for client, raw in ((True, RAW), (False, str(n).encode())):
                self.assertEqual(self.frame(flow, raw, client), raw)
                self.assertEqual(len(flow.websocket.messages), 1)
                self.assertEqual(flow.websocket.messages[-1].content, raw)
        self.assertEqual(self.events(), [])
        # Old frames on unrelated endpoints belong to the host process.
        other = self.flow("/other", ws=True)
        for _ in range(2):
            self.frame(other)
        self.assertEqual(len(other.websocket.messages), 2)
        self.cfg.min_bytes = 1
        self.assertLess(len(self.frame(flow)), len(RAW))
        self.assertEqual(self.frame(flow, b"reply", False), b"reply")
        self.ws.websocket_end(flow)
        self.assertEqual(self.events()[-1]["frames_rewritten"], 1)

    def test_dry_run_estimates_without_clearing_apply_mode_pause(self):
        with open(self.cfg.pause_file, "wb") as fd:
            fd.write(b"paused")
        for trial in (False, True, False):
            self.cfg.dry_run = trial
            flow = self.flow()
            self.http.request(flow)
            self.assertEqual(flow.request.raw_content, RAW)
            self.assertEqual(self.frame(self.flow(ws=True)), RAW)
        with open(self.cfg.pause_file, "rb") as fd:
            self.assertEqual(fd.read(), b"paused")
        self.assertEqual([e["event"] for e in self.events()], ["dry-run", "ws-dry-run"])

    def test_trailers_and_original_framing_are_preserved(self):
        for declared, present in ((True, False), (False, True), (True, True)):
            flow = self.flow()
            req = flow.request
            del req.headers["content-length"]
            req.headers["transfer-encoding"] = "chunked"
            if declared:
                req.headers["trailer"] = "Content-Digest"
            if present:
                req.trailers = http.Headers([(b"Content-Digest", b"test")])
            original = req.headers.fields
            self.http.request(flow)
            self.assertEqual(req.raw_content, RAW)
            self.assertEqual(req.headers.fields, original)
            if present:
                self.assertEqual(req.trailers["content-digest"], "test")
        self.assertEqual(self.events(), [])

    def test_gzip_is_deterministic_across_seconds(self):
        with patch("time.time", return_value=100):
            first = cs.encode_body(RAW, "gzip")
        with patch("time.time", return_value=200):
            second = cs.encode_body(RAW, "gzip")
        self.assertEqual(first, second)
        self.assertEqual(gzip.decompress(first), RAW)

    def test_logs_exclude_frame_contents_error_body_query_and_exception_text(self):
        path = PATH + "?v=" + PRIVATE
        flow = self.flow(path)
        flow.response = http.Response.make(400, PRIVATE.encode())
        self.http.response(flow)
        socket = self.flow(path, ws=True)
        self.frame(socket, PRIVATE.encode(), client=False)
        self.frame(socket, PRIVATE.encode())
        with patch.object(cs, "rewrite_body", side_effect=ValueError(PRIVATE)):
            self.http.request(flow)
            self.assertEqual(self.frame(socket), RAW)
        events = self.events()
        self.assertEqual([e["event"] for e in events], ["backend-error", "fallback", "fallback"])
        self.assertNotIn(PRIVATE, str(events + read_events(self.legacy_log)))

    def test_reencode_bigger_or_late_leaves_original_framing(self):
        for slow in (True, False):
            flow = self.flow()
            saved = flow.request.headers.fields
            deadline = cs.Deadline(3000)

            def encode(new, enc):
                deadline.abort = slow
                return new if slow else RAW + b"padding"

            with patch.object(cs, "Deadline", return_value=deadline), patch.object(cs, "encode_body", encode):
                self.http.request(flow)
            self.assertEqual(flow.request.raw_content, RAW)
            self.assertEqual(flow.request.headers.fields, saved)
        late, bigger = self.events()
        self.assertEqual(late["reason"], cs.F_BUDGET)
        self.assertEqual(bigger["skipped"], "no-wire-savings")

    def test_oversized_and_concatenated_streams_fall_back(self):
        for enc in ("gzip", "deflate", "zstd"):
            raw = cs.encode_body(RAW, enc)
            with patch.object(cs, "MAX_BODY_BYTES", len(RAW)-1):
                with self.assertRaises(Exception):
                    cs.decode_body(raw, enc)
            self.assertEqual(cs.decode_body(raw, enc), RAW)
            with self.assertRaises(Exception):
                cs.decode_body(raw + raw, enc)
            with self.assertRaises(Exception):
                cs.decode_body(raw[:-1], enc)

    def test_unexpected_hosts_and_binary_frames(self):
        for host in ("sub.chatgpt.com", "other.test"):
            flow = self.flow()
            flow.request.host = host
            self.http.request(flow)
            self.assertEqual(flow.request.raw_content, RAW)
        flow = self.flow(ws=True)
        msg = WebSocketMessage(2, True, RAW)
        flow.websocket.messages.append(msg)
        self.ws.websocket_message(flow)
        self.assertEqual(msg.content, RAW)
        self.assertEqual(self.events(), [])

    def test_heartbeat_is_empty_and_throttled(self):
        path = os.path.join(self.tmp, "activity")
        self.cfg.activity_path = path
        self.cfg.min_bytes = 5_000_000
        flow = self.flow(ws=True)
        with patch("os.utime", wraps=os.utime) as touch:
            for i in range(10):
                self.frame(flow, PRIVATE.encode())
            self.assertEqual(touch.call_count, 1)
        self.assertEqual(os.path.getsize(path), 0)
        self.assertEqual(self.events(), [])
        self.assertFalse(os.path.exists(self.legacy_log))

    def test_metadata_log_is_private_and_does_not_follow_symlinks(self):
        self.http.request(self.flow())
        self.assertEqual(os.stat(self.cfg.log_path).st_mode & 0o777, 0o600)
        other = os.path.join(self.tmp, "redirect")
        os.symlink(self.cfg.log_path, other)
        cs.write_event(other, {"event":"ignored"})
        self.assertEqual(len(self.events()), 1)

    def test_size_limit_keeps_request_and_is_not_a_restart_signal(self):
        flow = self.flow()
        with patch.object(cs, "MAX_BODY_BYTES", len(RAW) - 1):
            self.http.request(flow)
            self.assertEqual(flow.request.raw_content, RAW)
            self.assertEqual(self.frame(self.flow(ws=True)), RAW)
        self.assertEqual([(e["event"], e["skipped"]) for e in self.events()],
                         [("skip", "size-limit")] * 2)

    def test_zstd_stream_with_unknown_size_and_large_window(self):
        body = RAW * 12000
        encoded = cs.zstd.ZstdCompressor(write_content_size=False).compress(body)
        self.assertGreater(cs.zstd.get_frame_parameters(encoded).window_size, 128 * 1024)
        self.assertEqual(cs.decode_body(encoded, "zstd"), body)
        with patch.object(cs, "MAX_BODY_BYTES", 128 * 1024):
            with self.assertRaises(cs.BodyTooLarge):
                cs.decode_body(encoded, "zstd")

    def test_zstd_unknown_size_rejects_trailing_data_without_dropping_it(self):
        codec = cs.zstd.ZstdCompressor(write_content_size=False)
        first = codec.compress(RAW)
        self.assertEqual(cs.decode_body(first, "zstd"), RAW)
        for data in (first + codec.compress(b"\n"), first + b"junk", first[:-1],
                     first + codec.compress(b""), first + os.urandom(3000)):
            with self.assertRaises(Exception):
                cs.decode_body(data, "zstd")
            flow = self.flow()
            flow.request.raw_content = data
            flow.request.headers["content-encoding"] = "zstd"
            flow.request.headers["content-length"] = str(len(data))
            before = flow.request.headers.fields
            self.http.request(flow)
            self.assertEqual(flow.request.raw_content, data)
            self.assertEqual(flow.request.headers.fields, before)
        self.assertEqual([e["reason"] for e in self.events()], [cs.F_DECODE] * 5)
