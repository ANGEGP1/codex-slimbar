"""Offline CLI checks. All images, rollouts, home and temp paths are synthetic."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin" / "slim-image"


def png(color):
    buf = io.BytesIO()
    Image.new("RGB", (160, 96), color).save(buf, "PNG")
    return buf.getvalue()


def image_id(data):
    return hashlib.sha256(data).hexdigest()[:16]


def part(data):
    return {"type": "input_image",
            "image_url": "data:image/png;base64," + base64.b64encode(data).decode()}


def message(*parts):
    return {"type": "message", "role": "user", "content": list(parts)}


def tool(*parts):
    return {"type": "function_call_output", "call_id": "test-call", "output": list(parts)}


class ImageCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / "home"
        self.codex = self.home / "custom-codex"
        self.sessions = self.codex / "sessions" / "2026" / "12" / "14"
        self.sessions.mkdir(parents=True)
        self.thread = str(uuid.uuid4())
        self.env = dict(os.environ, HOME=str(self.home), CODEX_HOME=str(self.codex),
                        CODEX_THREAD_ID=self.thread, TMPDIR=str(self.base),
                        PYTHONDONTWRITEBYTECODE="1")
        self.red, self.blue, self.green = png("red"), png("blue"), png("green")
        self.rollout = self.make_rollout(self.thread)
        self.append(self.rollout, message(
            {"type": "input_text", "text": "private-text-not-for-index"},
            part(self.red)))
        self.append(self.rollout, tool(part(self.blue)))

    def make_rollout(self, thread):
        path = self.sessions / f"rollout-2026-12-14T12-34-56-{thread}.jsonl"
        meta = {"type": "session_meta", "payload": {"id": thread}}
        path.write_text(json.dumps(meta) + "\n", encoding="utf-8")
        return path

    @staticmethod
    def append(path, payload):
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "response_item", "payload": payload}) + "\n")

    def cli(self, *args, success=True):
        proc = subprocess.run([sys.executable, "-B", str(CLI), *args], cwd=self.base,
                              env=self.env, capture_output=True, text=True, timeout=15)
        combined = proc.stdout + proc.stderr
        self.assertNotIn("private-text-not-for-index", combined)
        self.assertNotIn("iVBORw0KGgo", combined)
        if success:
            self.assertEqual(proc.returncode, 0, combined[:400])
        else:
            self.assertNotEqual(proc.returncode, 0, combined[:400])
        return proc.stdout.strip()

    def exported(self, *args):
        output = self.cli(*args)
        self.assertEqual(len(output.splitlines()), 1)
        path = Path(output)
        self.assertTrue(path.is_absolute())
        self.assertFalse(path.is_symlink())
        self.assertTrue(path.is_file())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        return path

    def test_list_and_get_exact_user_and_tool_bytes(self):
        listing = self.cli("list")
        for data in (self.red, self.blue):
            self.assertIn(image_id(data), listing)
            self.assertEqual(self.exported("get", image_id(data)).read_bytes(), data)

    def test_first_lookup_does_not_require_explicit_index_build(self):
        self.assertEqual(self.exported("get", image_id(self.blue)).read_bytes(), self.blue)

    def test_no_cross_thread_lookup_even_after_cache_warmup(self):
        peer = str(uuid.uuid4())
        self.append(self.make_rollout(peer), message(part(self.green)))
        self.assertNotIn(image_id(self.green), self.cli("list"))
        self.cli("get", image_id(self.green), success=False)
        self.exported("get", image_id(self.red))
        self.env["CODEX_THREAD_ID"] = peer
        self.assertNotIn(image_id(self.red), self.cli("list"))
        self.cli("get", image_id(self.red), success=False)
        self.assertEqual(self.exported("get", image_id(self.green)).read_bytes(), self.green)

    def test_text_and_unrelated_fields_never_become_images(self):
        fake = part(self.green)
        self.append(self.rollout, message({"type": "input_text", "text": json.dumps(fake)}))
        self.append(self.rollout, {"type": "function_call_output", "output": json.dumps(fake)})
        self.append(self.rollout, {"type": "function_call", "arguments": json.dumps(fake)})
        self.assertNotIn(image_id(self.green), self.cli("list"))
        self.cli("get", image_id(self.green), success=False)

    def test_invalid_and_missing_ids_are_rejected(self):
        for key in ("../" + image_id(self.red), image_id(self.red)[:8], "x"*16,
                    image_id(self.red) + "1234", image_id(self.green)):
            with self.subTest(key=key):
                self.cli("get", key, success=False)

    def test_missing_or_invalid_thread_never_uses_most_recent_rollout(self):
        del self.env["CODEX_THREAD_ID"]
        self.cli("get", image_id(self.red), success=False)
        self.env["CODEX_THREAD_ID"] = "*"
        self.cli("list", success=False)
        self.env["CODEX_THREAD_ID"] = str(uuid.uuid4())
        self.cli("get", image_id(self.red), success=False)

    def test_append_multiple_new_images_and_repeat(self):
        self.assertNotIn(image_id(self.green), self.cli("list"))
        self.append(self.rollout, message(part(self.red), part(self.green), part(self.red)))
        self.append(self.rollout, tool(part(self.green)))
        self.assertIn(image_id(self.green), self.cli("list"))
        for data in (self.green, self.red, self.blue):
            self.assertEqual(self.exported("get", image_id(data)).read_bytes(), data)

    def test_changed_source_cannot_return_another_image_at_stale_offset(self):
        self.cli("list")
        self.make_rollout(self.thread)
        self.append(self.rollout, message(part(self.green)))
        self.cli("get", image_id(self.red), success=False)
        self.assertEqual(self.exported("get", image_id(self.green)).read_bytes(), self.green)

    def test_preview_single_and_multiple_candidates(self):
        for images in ((self.red,), (self.red, self.blue)):
            with self.subTest(count=len(images)):
                path = self.exported("preview", *(image_id(x) for x in images))
                with Image.open(path) as im:
                    self.assertLessEqual(max(im.size), 2048)
                    reduced = im.convert("RGB").resize((64, 64))
                    colors = [reduced.getpixel((x, y)) for x in range(64) for y in range(64)]
                    self.assertTrue(any(r > 170 and b < 90 for r, g, b in colors))
                    if len(images) == 2:
                        self.assertTrue(any(b > 170 and r < 90 for r, g, b in colors))

    def test_preview_unknown_id_fails(self):
        self.cli("preview", image_id(self.green), success=False)

    def test_proxy_placeholder_to_reader(self):
        from tests.test_slim import cs, make_cfg
        cfg = make_cfg(str(self.base), keep_turn_max=6, keep_full=2, placeholder_keep=6)
        text = {"type": "input_text", "text": "上下文仍在原处。"}
        rows = [
            message(text, part(self.red), part(self.blue)),
            {"type": "function_call", "name": "mcp__cua_repl__js", "call_id": "test-call",
             "arguments": "private-tools-should-not-leak"},
            tool(part(self.red)), tool(*[part(self.green)]*8),
            message(part(self.green)), message(part(self.green)),
        ]
        body = json.dumps({"input": rows}, ensure_ascii=False).encode()
        cfg.parallel = 1
        out, stats = cs.rewrite_body(body, cfg)
        self.assertNotIn("fallback", stats)
        self.assertEqual((stats["full_kept"], stats["thumbs"], stats["placeholders"]), (4, 6, 3))
        after = json.loads(out)["input"]
        self.assertEqual(after[0]["content"][0], text)
        self.assertEqual(after[4:], rows[4:])
        self.assertEqual(out.count(b"bin/slim-image"), 1)
        for k, raw in enumerate([self.red, self.blue], 1):
            note = after[0]["content"][k]["text"]
            self.assertIn(f"用户上传1 第{k}/2张", note)
            self.assertIn("ID=" + image_id(raw), note)
            self.assertNotIn(text["text"], note)
            self.assertEqual(self.exported("get", image_id(raw)).read_bytes(), raw)
        note = after[2]["output"][0]["text"]
        self.assertIn("界面工具1", note)
        self.assertIn("ID=" + image_id(self.red), note)
        self.assertNotIn("private-tools", note)
        self.assertNotIn(image_id(self.red), str(stats))
        cfg.parallel = 8
        self.assertEqual(cs.rewrite_body(body, cfg)[0], out)

    def test_header_and_symlink_checks(self):
        peer = str(uuid.uuid4())
        other = self.make_rollout(peer)
        self.append(other, message(part(self.green)))
        self.rollout.write_bytes(other.read_bytes())
        self.cli("get", image_id(self.green), success=False)
        self.rollout.unlink()
        self.rollout.symlink_to(other)
        self.cli("list", success=False)

    def test_limit_preview_and_dont_guess_from_partial_record(self):
        self.cli("preview", *[image_id(self.red)]*10, success=False)
        with self.rollout.open("ab") as f:
            f.write(b'{"type":"response_item","payload":{"content":[{"image_url":"data:image/')
        self.assertEqual(self.exported("get", image_id(self.red)).read_bytes(), self.red)
        self.cli("get", image_id(self.green), success=False)

    def test_size_guards_skip_only_the_oversize_image(self):
        # Exercise the real checks with small limits instead of allocating huge images.
        funcs = runpy.run_path(str(CLI))
        build = funcs["build_index"]
        buf = io.BytesIO()
        Image.new("RGB", (1, 1), "white").save(buf, "PNG")
        tiny = buf.getvalue()
        self.append(self.rollout, tool(part(self.green), part(tiny)))
        for name, cap in (("MAX_IMAGE_BYTES", len(tiny)), ("MAX_PIXELS", 1)):
            with self.subTest(limit=name), patch.dict(build.__globals__, {name: cap}):
                with self.rollout.open("rb") as f:
                    entries = build(f, self.thread)
                self.assertEqual([e.digest[:16] for e in entries], [image_id(tiny)])
        decode = funcs["decode"]
        with patch.dict(decode.__globals__, MAX_IMAGE_BYTES=2):
            # Both payloads fit in a single base64 quartet.
            self.assertEqual(decode(part(b"ab")["image_url"]), b"ab")
            with self.assertRaises(ValueError):
                decode(part(b"abc")["image_url"])

    def test_long_and_invalid_rows_do_not_hide_later_images(self):
        with self.rollout.open("ab") as f:
            f.write(b'["data:image/not-an-object"]\n' + b"X"*70000 + b"\n")
        self.append(self.rollout, message({"type": "input_image", "image_url": "data:image/png;base64,!"}))
        self.append(self.rollout, message(part(self.green)))
        build = runpy.run_path(str(CLI))["build_index"]
        with patch.dict(build.__globals__, MAX_RECORD_BYTES=4096), self.rollout.open("rb") as f:
            entries = build(f, self.thread)
        self.assertEqual([e.digest[:16] for e in entries], list(map(image_id, [self.red, self.blue, self.green])))
        self.assertEqual(self.exported("get", image_id(self.green)).read_bytes(), self.green)

    def test_clean_only_removes_regular_exports_in_this_thread(self):
        first = self.exported("get", image_id(self.red))
        sheet = self.exported("preview", image_id(self.blue))
        other = first.parent / "unrelated.txt"
        other.write_text("keep", encoding="utf-8")
        link = first.parent / "get-0000000000000000.png"
        link.symlink_to(other)
        peer = str(uuid.uuid4())
        self.append(self.make_rollout(peer), message(part(self.green)))
        self.env["CODEX_THREAD_ID"] = peer
        peer_copy = self.exported("get", image_id(self.green))
        self.env["CODEX_THREAD_ID"] = self.thread
        original = self.rollout.read_bytes()
        self.cli("clean", image_id(self.red), success=False)
        self.assertTrue(first.exists())
        self.cli("clean")
        self.cli("clean")
        self.assertFalse(first.exists())
        self.assertFalse(sheet.exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue(other.is_file())
        self.assertTrue(peer_copy.is_file())
        self.assertEqual(self.rollout.read_bytes(), original)

    def test_failed_export_leaves_no_temporary_copy(self):
        exported = self.exported("get", image_id(self.red))
        exported.unlink()
        exported.mkdir()  # Atomic replacement must fail without touching this directory.
        self.cli("get", image_id(self.red), success=False)
        self.assertEqual(list(exported.parent.iterdir()), [exported])
        self.assertTrue(exported.is_dir())

    def test_next_export_only_prunes_expired_files(self):
        first = self.exported("get", image_id(self.red))
        other = self.exported("get", image_id(self.blue))
        os.utime(first, (1, 1))
        self.exported("preview", image_id(self.blue))
        self.assertFalse(first.exists())
        self.assertTrue(other.is_file())
