#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Parallel-safety tests for codex-slim.

The thumbnail pool is an optimisation; it must never be able to change a byte
of what goes on the wire. Every test here compares the *output body* produced
with different `SLIM_PARALLEL` widths, and every assertion is about exact bytes
(sha256), not about "roughly the same".

    .venv/bin/python -m unittest tests.test_parallel_determinism -v
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PIL import Image  # noqa: E402

import codex_slim as cs  # noqa: E402


def _png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def make_image(w: int, h: int, i: int = 0) -> Image.Image:
    """Screenshot-ish, deterministic, cheap to generate."""
    base = Image.linear_gradient("L").resize((w, h), Image.BICUBIC).convert("RGB")
    tint = Image.new("RGB", (w, h), (30 + (i * 11) % 200, 70, 110))
    base = Image.blend(base, tint, 0.3)
    if w > 40 and h > 40:
        px = base.load()
        for k in range(0, min(w, 200), 7):
            y = (i * 13 + k) % h
            for x in range(k, min(w, k + 30)):
                px[x, y] = (250, 250, 250)
    return base


def data_url(png: bytes, mime: str = "png") -> str:
    return "data:image/%s;base64,%s" % (mime, base64.b64encode(png).decode())


def build_body(pngs) -> bytes:
    content = []
    for i, png in enumerate(pngs):
        content.append({"type": "input_image", "image_url": data_url(png), "detail": "high"})
        content.append({"type": "input_text", "text": "step %d" % i})
    return json.dumps({"model": "gpt-5-codex", "store": False,
                       "input": [{"type": "message", "role": "user", "content": content}]},
                      separators=(",", ":")).encode()


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class ParallelDeterminismTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="slim-par-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        cs._THUMB_CACHE.clear()

    def cfg(self, **over):
        c = cs.Cfg()
        c.mode = "thumb"
        c.keep_full = 2
        c.thumb_w = 768
        c.thumb_q = 62
        c.thumb_fmt = "webp"
        c.min_bytes = 1
        c.verify = True
        c.dry_run = False
        c.budget_ms = 30000          # never let the safety valve mask a hang
        c.log_path = os.path.join(self.tmp, "events.jsonl")
        c.pause_file = os.path.join(self.tmp, "PAUSE")
        for k, v in over.items():
            setattr(c, k, v)
        return c

    def rewrite(self, body: bytes, **over):
        cs._THUMB_CACHE.clear()       # every measurement starts cold
        out, st = cs.rewrite_body(body, self.cfg(**over))
        return out, st

    # -- the contract ------------------------------------------------------ #
    def test_1_thread_and_8_threads_produce_identical_bytes(self):
        pngs = [_png(make_image(1400, 900, i)) for i in range(10)]
        body = build_body(pngs)
        one, st1 = self.rewrite(body, parallel=1)
        eight, st8 = self.rewrite(body, parallel=8)
        self.assertEqual(sha(one), sha(eight), "parallel changed the output bytes")
        self.assertEqual(one, eight)
        self.assertEqual(st1["thumbs"], st8["thumbs"])
        self.assertEqual(st1["full_kept"], st8["full_kept"])
        self.assertEqual(st1["img_errors"], st8["img_errors"])
        self.assertFalse(st1.get("fallback"))
        self.assertFalse(st8.get("fallback"))

    def test_thread_width_sweep_is_byte_stable(self):
        pngs = [_png(make_image(900, 700, i)) for i in range(8)]
        body = build_body(pngs)
        # both knob profiles must be thread-width invariant: the shipped default
        # (byte-identical to the pre-parallel build) and the opt-in fast profile
        for profile in ({"fast_resize": False, "webp_method": 4, "draft": False},
                        {"fast_resize": True, "webp_method": 2, "draft": True}):
            with self.subTest(profile=profile):
                ref, _ = self.rewrite(body, parallel=1, **profile)
                want = sha(ref)
                for width in (2, 3, 4, 6, 8, 16):
                    out, _ = self.rewrite(body, parallel=width, **profile)
                    self.assertEqual(sha(out), want,
                                     "output changed with %d workers (%r)" % (width, profile))

    def test_repeated_parallel_runs_are_byte_stable(self):
        pngs = [_png(make_image(1200, 800, i)) for i in range(6)]
        body = build_body(pngs)
        hashes = {sha(self.rewrite(body, parallel=8)[0]) for _ in range(5)}
        self.assertEqual(len(hashes), 1, "repeated runs disagreed: %r" % (hashes,))

    def test_mixed_source_formats_are_byte_stable(self):
        """PNG / JPEG / WebP / palette / CMYK sources through the same pool."""
        base = make_image(1200, 800, 3)
        cases = []
        for im, fmt, src in (
            (base, "webp", "PNG"),                      # PNG source
            (base.convert("RGB"), "webp", "JPEG"),      # JPEG source (draft path)
            (base.convert("RGB"), "webp", "WEBP"),      # WebP source
            (base.convert("RGB").convert("P", palette=Image.ADAPTIVE), "webp", "PNG"),
            (base.convert("CMYK"), "webp", "JPEG"),
            (base.convert("RGBA"), "webp", "PNG"),
        ):
            buf = io.BytesIO()
            im.save(buf, src)
            cases.append(buf.getvalue())
        body = build_body(cases)
        for fmt in ("webp", "jpeg"):
            with self.subTest(thumb_fmt=fmt):
                one, _ = self.rewrite(body, parallel=1, thumb_fmt=fmt)
                eight, _ = self.rewrite(body, parallel=8, thumb_fmt=fmt)
                self.assertEqual(sha(one), sha(eight))
                json.loads(eight)

    def test_same_image_repeated_is_byte_stable(self):
        """Identical bytes in one body must hit the cache, not the encoder, and
        still produce exactly the same output as the single-threaded run."""
        png = _png(make_image(1000, 700, 1))
        body = build_body([png] * 12)
        one, st1 = self.rewrite(body, parallel=1)
        eight, st8 = self.rewrite(body, parallel=8)
        self.assertEqual(sha(one), sha(eight))
        urls = _urls(eight)
        self.assertEqual(len(urls), 12)
        # the newest keep_full=2 images keep their original PNG data URL; the
        # other 10 are thumbnails and must all be the *same* bytes
        thumbs = [u for u in urls if u.startswith(b"data:image/webp;base64,")]
        self.assertEqual(len(thumbs), 10)
        self.assertEqual(len(set(thumbs)), 1, "duplicate images got different thumbs")
        self.assertEqual(st8["thumbs"], 10)

    # -- the safety valve must not depend on thread count ------------------- #
    def test_budget_abort_ships_the_original_body(self):
        pngs = [_png(make_image(1600, 1000, i)) for i in range(12)]
        body = build_body(pngs)
        cs._THUMB_CACHE.clear()
        out, st = cs.rewrite_body(body, self.cfg(parallel=8, budget_ms=1))
        self.assertEqual(st["fallback"], cs.F_BUDGET)
        self.assertIs(out, body)
        self.assertEqual(st["bytes_after"], len(body))
        self.assertEqual(st["ratio"], 0.0)

    def test_partial_mode_keeps_json_valid_whatever_finishes(self):
        pngs = [_png(make_image(900, 700, i)) for i in range(10)]
        body = build_body(pngs)
        cs._THUMB_CACHE.clear()
        out, st = cs.rewrite_body(body, self.cfg(parallel=8, budget_ms=15,
                                                 budget_mode="partial"))
        self.assertFalse(st.get("fallback"))
        json.loads(out)
        self.assertEqual(len(_urls(out)), 10)

    # -- cache bounds ------------------------------------------------------ #
    def test_lru_respects_item_cap_and_clear(self):
        old = cs._THUMB_CACHE_MAX
        cs._THUMB_CACHE_MAX = 4
        try:
            cs._THUMB_CACHE.clear()
            for i in range(12):
                cs.make_thumb(_png(make_image(120, 90, i % 6)), self.cfg())
            self.assertLessEqual(len(cs._THUMB_CACHE), 4)
            cs._THUMB_CACHE.clear()
            self.assertEqual(len(cs._THUMB_CACHE), 0)
            self.assertEqual(cs._THUMB_CACHE.nbytes, 0, "byte accounting not reset by clear()")
        finally:
            cs._THUMB_CACHE_MAX = old
            cs._THUMB_CACHE.clear()

    def test_lru_respects_byte_cap(self):
        old_max, old_bytes = cs._THUMB_CACHE_MAX, cs._THUMB_CACHE_BYTES
        cs._THUMB_CACHE_MAX, cs._THUMB_CACHE_BYTES = 10_000, 64 << 10
        try:
            cs._THUMB_CACHE.clear()
            for i in range(60):
                cs.make_thumb(_png(make_image(300, 200, i % 9)), self.cfg())
            self.assertLessEqual(cs._THUMB_CACHE.nbytes, 64 << 10)
        finally:
            cs._THUMB_CACHE_MAX, cs._THUMB_CACHE_BYTES = old_max, old_bytes
            cs._THUMB_CACHE.clear()


def _urls(body: bytes):
    import re
    return re.findall(rb'"image_url":"(data:image/[^"]*)"', body)



class TestKeepTurnBoundary(unittest.TestCase):
    """最新一条用户消息之后的图必须全部保留原分辨率。

    用户一次上传 3 张时，只留最后 2 张会让第 1 张被压成缩略图 —— 这是真实场景。
    """

    def _body(self, n_old: int, n_new: int):
        import base64, io, json
        from PIL import Image
        imgs = []
        for i in range(n_old + n_new):
            im = Image.new("RGB", (1400, 900))
            px = im.load()
            for y in range(0, 900, 6):
                for x in range(0, 1400, 6):
                    px[x, y] = ((x * 3 + i * 17) % 256, (y * 5 + i * 7) % 256, (x + y + i) % 256)
            b = io.BytesIO(); im.save(b, "PNG")
            imgs.append(base64.b64encode(b.getvalue()).decode())
        return json.dumps({"input": [
            {"type": "message", "role": "user", "content": [
                {"type": "input_image", "image_url": "data:image/png;base64," + u}
                for u in imgs[:n_old]]},
            {"type": "message", "role": "user", "content": [
                {"type": "input_image", "image_url": "data:image/png;base64," + u}
                for u in imgs[n_old:]]},
        ]}).encode()

    def test_three_uploads_all_kept(self):
        body = self._body(10, 3)
        cfg = cs.Cfg()
        cfg.mode = "thumb"
        cfg.keep_full = 2
        cfg.keep_turn_max = 8
        cfg.placeholder_keep = 6
        out, st = cs.rewrite_body(body, cfg)
        self.assertEqual(st["images"], 13)
        # 新上传的 3 张 + 至少 cfg.keep_full 张，必须 >= 3
        self.assertGreaterEqual(st["full_kept"], 3, f"新上传的 3 张没有全保留: {st}")

    def test_disabled_keeps_old_behavior(self):
        body = self._body(10, 3)
        cfg = cs.Cfg()
        cfg.mode = "thumb"
        cfg.keep_full = 2
        cfg.keep_turn_max = 0          # 关闭
        cfg.placeholder_keep = 6
        out, st = cs.rewrite_body(body, cfg)
        self.assertEqual(st["full_kept"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
