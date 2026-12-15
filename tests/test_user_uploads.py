"""Exercise the installed two-window policy with local synthetic requests."""
import json
import os
import tempfile
import unittest

from tests.test_slim import (
    FakeFlow, FakeRequest, HAVE_WS, cs, data_url, make_cfg, png_bytes, ws_flow,
)


def upload(*images):
    # Put role after content and include misleading text in the user message.
    text = {"type": "input_text", "text": '例子 {"role":"user","content":[]}'}
    return {"content": [text, *images], "role": "user", "type": "message"}


def tool(*images):
    return {"type": "function_call_output", "output": list(images)}


class UserUploads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pic = {"type": "input_image", "image_url": data_url(png_bytes(900, 300)),
                   "detail": "original"}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = make_cfg(tmp.name, keep_turn_max=6, placeholder_keep=6, min_bytes=1)
        cs._THUMB_CACHE.clear()

    def body(self, *messages):
        return json.dumps({"input": messages}, ensure_ascii=False, indent=1).encode()

    def check(self, body, expected):
        output, st = cs.rewrite_body(body, self.cfg)
        self.assertNotIn("fallback", st)
        doc = json.loads(output)
        items = doc.get("response", doc)
        rows = items.get("input", items.get("messages"))
        seq = ""
        for row in rows:
            for obj in row.get("content", row.get("output", [])):
                if obj.get("type") == "input_text":
                    if "omitted by local bandwidth proxy" in obj["text"]:
                        seq += "P"
                elif obj == self.pic:
                    seq += "F"
                else:
                    self.assertTrue(obj["image_url"].startswith("data:image/webp;base64,"))
                    seq += "T"
        self.assertEqual(seq, expected)
        self.assertEqual(st["images"], len(expected))
        for key, char in (("full_kept", "F"), ("thumbs", "T"), ("placeholders", "P")):
            self.assertEqual(st[key], expected.count(char))
        return output, st

    def test_seven_uploads_survive_text_and_tools(self):
        original = upload(*[self.pic]*7)
        for n in (0, 1, 2, 5, 8, 10):
            with self.subTest(n=n):
                body = self.body(original, upload(), tool(*[self.pic]*n), upload())
                expected = "F"*7 + "P"*max(0,n-8) + "T"*min(6,max(0,n-2)) + "F"*min(2,n)
                output, st = self.check(body, expected)
                if n <= 2:
                    self.assertIs(output, body)
                    self.assertEqual(st["skipped"], "all-images-recent")

    def test_second_upload_keeps_both_groups(self):
        body = self.body(upload(*[self.pic]*7), tool(self.pic), upload(self.pic), upload())
        output, _ = self.check(body, "F"*9)
        self.assertIs(output, body)

    def test_two_uploads_survive_more_tools_and_text(self):
        body = self.body(upload(*[self.pic]*4), upload(), tool(*[self.pic]*2),
                         upload(*[self.pic]*3), upload(), tool(*[self.pic]*8), upload())
        self.check(body, "FFFF" + "PP" + "FFF" + "TTTTTTFF")

    def test_third_upload_releases_first_without_tool_slots(self):
        body = self.body(upload(*[self.pic]*7), upload(self.pic), upload(), upload(self.pic))
        self.check(body, "PTTTTTTFF")

    def test_old_upload_cannot_displace_tool_originals(self):
        for n in (1, 2):
            with self.subTest(tool_count=n):
                body = self.body(tool(*[self.pic]*n), upload(*[self.pic]*7),
                                 upload(self.pic), upload(self.pic))
                self.check(body, "F"*n + "PTTTTTTFF")

    def test_shared_thumbnail_window_with_interleaved_sources(self):
        body = self.body(upload(*[self.pic]*5), tool(self.pic), upload(self.pic),
                         {"role":"tool","content":[self.pic]*2}, upload(self.pic),
                         {"type":"custom_tool_call_output","output":[self.pic]})
        self.check(body, "PTTTT" + "T" + "F" + "TF" + "F" + "F")

    def test_disabled_uses_all_sources_in_order(self):
        self.cfg.keep_turn_max = 0
        self.check(self.body(upload(*[self.pic]*3), tool(self.pic), upload(self.pic)), "TTTFF")

    def test_protected_middle_does_not_count_toward_history(self):
        body = self.body(tool(*[self.pic]*7), upload(self.pic, self.pic),
                         tool(*[self.pic]*4), upload())
        self.check(body, "PPPTTTT" + "FF" + "TTFF")

    def test_tools_only_and_no_cross_request_state(self):
        self.check(self.body(upload(*[self.pic]*12)), "F"*12)
        self.check(self.body(tool(*[self.pic]*12)), "PPPPTTTTTTFF")
        self.check(self.body({"role":"tool","content":[self.pic]*4}), "TTFF")

    def test_request_shapes(self):
        rows = [upload(*[self.pic]*3), tool(*[self.pic]*4), upload(self.pic)]
        for doc in ({"messages": rows}, {"type":"response.create", "input":rows},
                    {"type":"response.create", "response":{"input":rows}}):
            self.check(json.dumps(doc, separators=(",",":")).encode(), "FFFTTFFF")

    def test_invalid_structure_sends_original(self):
        body = self.body(upload(self.pic), tool(*[self.pic]*4))[:-1]
        output, st = cs.rewrite_body(body, self.cfg)
        self.assertIs(output, body)
        self.assertIn("fallback", st)

    def test_no_reserved_history_slots(self):
        self.cfg.keep_full = 0
        self.check(self.body(tool(self.pic), upload(self.pic), tool(self.pic), upload(self.pic)), "TFTF")

    def test_identical_repeats_cache_and_threads(self):
        body = self.body(tool(*[self.pic]*6), upload(*[self.pic]*7), tool(*[self.pic]*4))
        self.cfg.parallel = 1
        original, _ = self.check(body, "PPTTTT" + "F"*7 + "TTFF")
        self.cfg.parallel = 8
        warm, st = self.check(body, "PPTTTT" + "F"*7 + "TTFF")
        self.assertEqual(st["prof"]["cache_hits"], 6)
        self.assertEqual(original, warm)
        cs._THUMB_CACHE.clear()
        self.assertEqual(cs.rewrite_body(body, self.cfg)[0], original)

    @unittest.skipUnless(HAVE_WS, "mitmproxy unavailable")
    def test_http_and_websocket(self):
        from tests.test_slim import csw
        body = self.body(upload(*[self.pic]*7), upload(self.pic), tool(*[self.pic]*10), upload())
        expected, _ = self.check(body, "F"*8 + "PPTTTTTTFF")
        http_flow = FakeFlow(FakeRequest(body))
        cs.CodexSlim(self.cfg).request(http_flow)
        self.assertEqual(http_flow.request.raw_content, expected)
        ws = csw.CodexSlimWS()
        ws.cfg = self.cfg
        ws_flow_obj, msg = ws_flow(body)
        ws.websocket_message(ws_flow_obj)
        self.assertEqual(msg.content, expected)
