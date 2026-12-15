"""Recent-only production policy. No network, GUI or session reads."""
import gzip
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from tests.test_slim import cs, make_cfg, FakeFlow, FakeRequest, HAVE_WS, ws_flow, read_events

def text(s):
    return {"type":"input_text","text":s}

def img(n):
    return {"type":"input_image","detail":"original",
            "image_url":f"data:image/png;base64,QUJD{n:04d}"}

def user(*items):
    return {"content":list(items),"role":"user","type":"message"}

def tool(n,*items):
    return {"call_id":f"call-{n}","output":list(items),"type":"function_call_output"}

def packed(rows):
    return json.dumps({"input":rows},separators=(",",":"),ensure_ascii=False).encode()


class Recent(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg=make_cfg(tmp.name, mode="recent", keep_turn_max=6, placeholder_keep=6)
        self.assertEqual(self.cfg.min_bytes,5_000_000)

    def check(self,rows,want,removed):
        for style in ({'indent':1},{'separators':(',',':')},{}):
            body=json.dumps({"input":rows},ensure_ascii=False,**style).encode()
            with patch.object(cs, "_run_thumbs", side_effect=AssertionError("legacy path")):
                out,s=cs.rewrite_body(body,self.cfg)
            self.assertNotIn("fallback",s)
            self.assertEqual(json.loads(out)["input"],want)
            self.assertEqual(s["removed"],removed)
            self.assertEqual(s["full_kept"]+removed,s["images"])
            self.assertEqual((s["thumbs"],s["placeholders"]),(0,0))
            self.assertNotIn(b'bandwidth proxy',out)
            self.assertNotIn(b'slim-image',out)
            if removed:
                self.assertTrue(s["json_ok"])
                self.assertEqual(s['tok_after'],cs._token_sum(out))
            else:
                self.assertIs(out,body)

    def test_two_independent_windows_keep_every_image(self):
        rows=[user(img(0),text("旧说明")),tool(1,img(1)),user(text("继续")),
              user(*map(img,range(2,11))),tool(2,img(11),img(12),img(13)),
              user(img(14),img(15)),tool(3,img(16),img(17)),tool(4,text("done")),user(text("继续"))]
        self.check(rows,[user(text("旧说明")),dict(tool(1),output="")]+rows[2:],2)

    def test_70_screenshots(self):
        rows=[tool(n,img(n)) for n in range(70)]
        self.check(rows,[dict(t,output="") for t in rows[:-2]]+rows[-2:],68)

    def test_two_tools_with_many_images_not_limited_by_count(self):
        rows=[tool(1,*map(img,range(9))),user(img(10)),tool(2,*map(img,range(11,20)))]
        self.check(rows,rows,0)

    def test_mixed_run_positions_and_escaped_text(self):
        a=text('含逗号 , ] } "role":"user" / \\ 和 <image>说明</image>')
        b={"type":"input_file","filename":"data.txt","file_data":"abc"}
        c=text("仍需保留")
        rows=[tool(1,img(0),img(1),a,img(2),img(3),b,c,img(4),img(5)),
              tool(2,img(6)),tool(3,img(7))]
        self.check(rows,[tool(1,a,b,c)]+rows[1:],6)
        out,_=cs.rewrite_body(packed(rows),self.cfg)
        self.assertEqual(out,packed([tool(1,a,b,c)]+rows[1:]))

    def test_remove_only_exact_codex_wrappers(self):
        a=text('<image name="Image #1" path="fixtures/a.png">')
        b=text("</image>")
        c=text("开头 <image> 不能删")
        rows=[user(c,a,img(1),b,a,img(2),b),user(a,img(3),b),user(img(4)),user(img(5))]
        want=[user(c),dict(user(),content="")]+rows[2:]
        self.check(rows,want,3)
        rows=[user(a,img(1),text("保留")),user(img(2)),user(img(3))]
        self.check(rows,[user(a,text("保留"))]+rows[1:],1)

    def test_all_image_user_and_tool_keep_role_and_call(self):
        rows=[user(img(1)),tool(2,img(2),img(3)),user(img(4)),tool(5,img(5)),user(img(6)),tool(7,img(7))]
        self.check(rows,[dict(user(),content=""),dict(tool(2),output="")]+rows[2:],3)

    def test_multi_shape_and_repeated_bytes(self):
        pic=img(1)
        rows=[{"role":"tool","content":[pic,text("useful")]},
              {"type":"custom_tool_call_output","output":[pic],"call_id":"X"},
              tool(3,pic,pic),tool(4,pic)]
        expected=[dict(rows[0],content=[text("useful")]),dict(rows[1],output="")]+rows[-2:]
        for doc in ({"messages":rows},{"type":"response.create","response":{"input":rows}}):
            out,s=cs.rewrite_body(json.dumps(doc).encode(),self.cfg)
            self.assertEqual(s['removed'],2)
            d=json.loads(out)
            self.assertEqual(d.get("messages") or d["response"]["input"], expected)

    def test_unknown_and_required_output_are_untouched(self):
        rows=[{"type":"computer_call_output","output":dict(img(1),type="computer_screenshot"),"call_id":"XY"},
              {"type":"unknown","output":[img(2)]},tool(3,img(3)),tool(4,img(4))]
        self.check(rows,rows,0)

    def test_unrelated_or_ambiguous_envelopes_are_not_modified(self):
        rows = [user(img(i)) for i in range(3)]
        for doc in ({"type":"feedback", "input":rows},
                    {"input":rows, "messages":rows},
                    {"input":rows, "response":{"input":rows}}):
            with self.subTest(fields=list(doc)):
                raw = json.dumps(doc).encode()
                self.assertIs(cs.rewrite_body(raw, self.cfg)[0], raw)
        for event in ("response.create", "response.append"):
            raw = json.dumps({"type":event, "input":rows}).encode()
            out, _ = cs.rewrite_body(raw, self.cfg)
            self.assertEqual(json.loads(out)["input"], [dict(user(), content="")] + rows[1:])

    def test_large_retained_image_bytes_never_enter_the_json_decoder(self):
        pic = img(0)
        pic["image_url"] += "A" * 1_000_000
        rows = [user(img(1)), user(pic, text("🧭")), user(pic)]
        raw = packed(rows)
        with patch.object(cs.json, "loads", wraps=json.loads) as decode:
            out, stats = cs.rewrite_body(raw, self.cfg)
        self.assertTrue(stats["json_ok"])
        self.assertLess(max(len(call.args[0]) for call in decode.call_args_list), 4096)
        self.assertEqual(out, packed([dict(user(), content="")] + rows[1:]))
        self.assertIs(cs.rewrite_body(out, self.cfg)[0], out)

    def test_oversize_structure_or_picture_count_fails_open(self):
        raw = packed([user(img(i)) for i in range(3)])
        for limit, value in (("MAX_STRUCTURE_BYTES", 64), ("MAX_IMAGE_PARTS", 2)):
            with self.subTest(limit=limit), patch.object(cs, limit, value):
                out, stats = cs.rewrite_body(raw, self.cfg)
                self.assertIs(out, raw)
                self.assertEqual(stats["skipped"], "size-limit")
                self.assertNotIn("fallback", stats)
                self.assertEqual(stats["removed"], 0)

    def test_failure_falls_back(self):
        raw=packed([user(img(i)) for i in range(3)])
        with patch.object(cs,"_omit_ranges",return_value=raw):
            out,s=cs.rewrite_body(raw,self.cfg)
        self.assertIs(out,raw)
        self.assertEqual(s['fallback'],cs.F_IMAGE_COUNT)
        broken_output = packed([user(img(1)), user(img(2))]).replace(b'":', b'"?', 1)
        with patch.object(cs, "_omit_ranges", return_value=broken_output):
            out, stats = cs.rewrite_body(raw, self.cfg)
        self.assertIs(out, raw)
        self.assertEqual(stats["fallback"], cs.F_VERIFY)
        broken=raw[:-1]
        self.assertIs(cs.rewrite_body(broken,self.cfg)[0],broken)

    def test_http_compression_and_text_only(self):
        self.cfg.min_bytes=1
        rows=[tool(1,img(1)),tool(2,img(2)),tool(3,img(3))]
        rows[0]["output"][0]["image_url"] += "ABCD" * 2048
        flow=FakeFlow(FakeRequest(gzip.compress(packed(rows)),headers={"content-encoding":"gzip"}))
        cs.CodexSlim(self.cfg).request(flow)
        self.assertEqual(gzip.decompress(flow.request.raw_content),packed([dict(rows[0],output="")]+rows[1:]))
        self.assertEqual(int(flow.request.headers["content-length"]),len(flow.request.raw_content))
        raw=packed([user(text("无图"))])
        self.assertIs(cs.rewrite_body(raw,self.cfg)[0],raw)

    @unittest.skipUnless(HAVE_WS,"mitmproxy unavailable")
    def test_threshold_exactly_five_million_both_transports(self):
        from tests.test_slim import csw
        rows=[tool(i,img(i)) for i in range(3)]
        raw=packed(rows)
        after=packed([dict(rows[0],output="")]+rows[1:])
        ws=csw.CodexSlimWS()
        ws.cfg=self.cfg
        http=cs.CodexSlim(self.cfg)
        for n in [4_999_999,5_000_000,5_000_001]:
            prefix=b'{"instructions":"'
            suffix=b'",'
            padding=prefix+b'x'*(n-len(raw)+1-len(prefix)-len(suffix))+suffix
            body=padding+raw[1:]
            self.assertEqual(len(body),n)
            expected=body if n<5_000_000 else padding+after[1:]
            flow=FakeFlow(FakeRequest(body))
            http.request(flow)
            self.assertTrue(flow.request.raw_content==expected,n)
            socket,msg=ws_flow(body)
            ws.websocket_message(socket)
            self.assertTrue(msg.content==expected,n)
        events=read_events(self.cfg.log_path)
        self.assertEqual(len(events),4)
        self.assertTrue(all(e.get('removed')==1 for e in events))

    def test_metadata_is_not_an_image_or_a_group(self):
        for extra in (dict(text("never omit"), image_url=img(0)["image_url"]),
                      dict(img(0), detail=["keep"]), dict(img(0), detail="future-detail"),
                      dict(img(0), type="future_widget"), dict(img(0), caption="keep")):
            rows=[user(img(1),extra), user(img(2)), user(img(3)), user(extra)]
            self.check(rows,[user(extra)]+rows[1:],1)
        other = dict(user(img(3)),type="unknown")
        rows=[user(img(1)), user(img(2)), other]
        self.check(rows,rows,0)

    def test_wrappers_preserve_prose_and_metadata(self):
        end = text("</image>")
        for start in (text('<image alt="保留这段话">'), dict(text("<image>"), annotation="keep")):
            rows=[user(start,img(0),end),user(img(1)),user(img(2))]
            self.check(rows,[user(start,end)]+rows[1:],1)
        start = text('<image name="Image #1" path="pictures/a{b}.png">')
        rows=[user(start,img(0),end),user(img(1)),user(img(2))]
        self.check(rows,[dict(user(),content="")]+rows[1:],1)

    def test_whitespace_and_duplicate_keys(self):
        rows=[user(img(i)) for i in range(3)]
        pad=b" \n\t"*64
        body=pad+packed(rows)+pad
        out,stats=cs.rewrite_body(body,self.cfg)
        self.assertEqual(out,pad+packed([dict(user(),content="")]+rows[1:])+pad)
        bad=body.replace(b'"role":"user"',b'"role":"assistant","role":"user"',1)
        out,stats=cs.rewrite_body(bad,self.cfg)
        self.assertIs(out,bad)
        self.assertEqual(stats["fallback"],cs.F_STRUCTURE)

    def test_unknown_policy_and_defaults(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(cs.Cfg().mode,"recent")
            os.environ["SLIM_MODE"]="recnet"
            cfg=cs.Cfg()
            self.assertEqual(cfg.mode,"off")
            body=packed([user(img(i)) for i in range(3)])
            self.assertIs(cs.rewrite_body(body,cfg)[0],body)

    def test_skip_has_no_token_scan(self):
        body=packed([user(img(i)) for i in range(2)])
        with patch.object(cs, "_token_sum") as scan:
            out,stats=cs.rewrite_body(body,self.cfg)
        self.assertIs(out,body)
        scan.assert_not_called()

    def test_bad_environment_keeps_safe_defaults(self):
        with patch.dict(os.environ, {"SLIM_MIN_BYTES":"-3", "SLIM_THUMB_W":"NaN",
                                     "SLIM_VERIFY":"typo", "SLIM_DRY_RUN":"true",
                                     "SLIM_PARALLEL":"1000"}, clear=True):
            cfg=cs.Cfg()
            self.assertEqual((cfg.min_bytes,cfg.thumb_w),(5_000_000,768))
            self.assertTrue(cfg.verify and cfg.dry_run)
            self.assertLessEqual(cfg.parallel,8)
