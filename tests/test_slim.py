#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for the codex-slim mitmproxy addons.

stdlib `unittest` only — no pytest, no network, no mitmproxy master required.
Every test runs against a temporary directory; the production event log and the
production PAUSE file are never touched.

    python -m unittest -v
    python -m unittest tests.test_slim -v
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PIL import Image, ImageDraw  # noqa: E402

import codex_slim as cs  # noqa: E402

try:  # the WS addon needs mitmproxy importable; the pure core does not
    import codex_slim_ws as csw
    HAVE_WS = True
except Exception as exc:  # pragma: no cover
    csw = None
    HAVE_WS = False
    WS_IMPORT_ERROR = repr(exc)  # surfaced by the skip message

IMAGE_TYPE_RE = re.compile(rb'"type"\s*:\s*"input_image"')
DATA_URL_PREFIX_RE = re.compile(rb'^data:image/([A-Za-z0-9.+-]+);base64,')

LONG_TEXT = (
    'code block {"a": 1, "b": [2, 3]} — 中文标点，emoji 🙂, 引号"和\\反斜杠 '
    "and a lone brace { that is not balanced } plus one that is: {"
)


# --------------------------------------------------------------------------- #
# image fixtures
# --------------------------------------------------------------------------- #
def shot(w: int, h: int, i: int = 0, noise: int = 6) -> Image.Image:
    """Deterministic screenshot-ish image: smooth gradient + glyph-sized rects.

    PNG of this is a few hundred KB while the 768px WebP is a couple of KB, i.e.
    the same shape as a real terminal/code screenshot.
    """
    base = Image.linear_gradient("L").resize((w, h), Image.BICUBIC).convert("RGB")
    tint = Image.new("RGB", (w, h), (40 + (i * 7) % 180, 60, 120))
    base = Image.blend(base, tint, 0.35)
    d = ImageDraw.Draw(base)
    for k in range(6):
        x0 = (i * 37 + k * 91) % max(1, w - 100)
        y0 = (i * 13 + k * 57) % max(1, h - 60)
        d.rectangle([x0, y0, x0 + 80 + k * 7, y0 + 40 + k * 5], outline=(250, 250, 250), width=2)
    if noise:
        n = Image.effect_noise((w, h), noise).convert("L")
        base = Image.blend(base, Image.merge("RGB", (n, n, n)), 0.06)
    return base


def to_png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def png_bytes(w: int, h: int, i: int = 0, noise: int = 6) -> bytes:
    return to_png(shot(w, h, i, noise))


def data_url(png: bytes, mime: str = "png") -> str:
    return "data:image/%s;base64,%s" % (mime, base64.b64encode(png).decode())


def decode_url(url: bytes) -> Image.Image:
    m = DATA_URL_PREFIX_RE.match(url)
    if not m:
        raise AssertionError("not a data URL: %r" % url[:60])
    im = Image.open(io.BytesIO(base64.b64decode(url[m.end():])))
    im.load()
    return im


_CORPUS = {}


def corpus(n: int = 70, w: int = 800, h: int = 600) -> list[bytes]:
    """n distinct PNGs, generated once per test run (expensive-ish)."""
    key = (n, w, h)
    if key not in _CORPUS:
        _CORPUS[key] = [png_bytes(w, h, i) for i in range(n)]
    return _CORPUS[key]


def build_body(pngs, detail_action: str | None = "high") -> bytes:
    """A realistic Codex /backend-api/codex/responses request body."""
    content = []
    for i, png in enumerate(pngs):
        img = {"type": "input_image", "image_url": data_url(png)}
        if detail_action:
            img["detail"] = detail_action
        content.append(img)
        content.append({"type": "input_text", "text": "step %d %s" % (i, LONG_TEXT)})
    payload = {
        "model": "gpt-5-codex",
        "store": False,
        "stream": True,
        "instructions": LONG_TEXT,
        "input": [{"type": "message", "role": "user", "content": content}],
    }
    return json.dumps(payload, ensure_ascii=False).encode()


def count_images(buf: bytes) -> int:
    return len(IMAGE_TYPE_RE.findall(buf))


def make_cfg(tmpdir: str, **over) -> "cs.Cfg":
    c = cs.Cfg()
    c.mode = "thumb"
    c.activity_path = None
    c.keep_full = 2
    c.thumb_w = 768
    c.thumb_q = 62
    c.thumb_fmt = "webp"
    c.min_bytes = 5_000_000
    c.hosts = ["chatgpt.com", "chat.openai.com"]
    c.path_mark = "/backend-api"
    c.verify = True
    c.dry_run = False
    c.log_path = os.path.join(tmpdir, "events.jsonl")
    c.pause_file = os.path.join(tmpdir, "PAUSE")
    for k, v in over.items():
        setattr(c, k, v)
    return c


# --------------------------------------------------------------------------- #
# fake mitmproxy flow objects (only the attributes the addons touch)
# --------------------------------------------------------------------------- #
class FakeHeaders(dict):
    """Case-insensitive like mitmproxy.net.http.Headers."""

    def __init__(self, items=None):
        super().__init__()
        for k, v in dict(items or {}).items():
            self[k] = v

    def __setitem__(self, k, v):
        super().__setitem__(k.lower(), v)

    def __getitem__(self, k):
        return super().__getitem__(k.lower())

    def __delitem__(self, k):
        super().__delitem__(k.lower())

    def __contains__(self, k):
        return super().__contains__(k.lower())

    def get(self, k, default=None):
        return super().get(k.lower(), default)


class FakeRequest:
    def __init__(self, body=b"", path="/backend-api/codex/responses", host="chatgpt.com",
                 method="POST", headers=None):
        self._body = body
        self.headers = FakeHeaders(headers)
        self.path = path
        self.method = method
        self.pretty_host = host
        self.host = host

    @property
    def raw_content(self):
        return self._body

    @raw_content.setter
    def raw_content(self, v):
        if not isinstance(v, (bytes, bytearray)):
            raise TypeError("raw_content must be bytes, got %r" % type(v))
        self._body = v if isinstance(v, bytes) else bytes(v)


class FakeResponse:
    def __init__(self, status_code=200, text=""):
        self.status_code = status_code
        self._text = text

    def get_text(self, strict=False):
        return self._text


class FakeFlow:
    def __init__(self, request, response=None):
        self.metadata = {}
        self.request = request
        self.response = response


class FakeMsg:
    def __init__(self, content, from_client=True, is_text=True):
        self._content = content
        self.from_client = from_client
        self.is_text = is_text

    @property
    def content(self):
        return self._content

    @content.setter
    def content(self, v):
        self._content = v


class FakeWS:
    def __init__(self, messages):
        self.messages = messages


def ws_flow(frame: bytes, path="/backend-api/codex/responses", host="chatgpt.com"):
    req = FakeRequest(body=b"", path=path, host=host)
    flow = FakeFlow(req)
    msg = FakeMsg(frame)
    flow.websocket = FakeWS([msg])
    return flow, msg


def read_events(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    out = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="slim-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def events(self, cfg=None):
        return read_events((cfg or self.cfg).log_path)

    def setUpCfg(self, **over):
        self.cfg = make_cfg(self.tmp, **over)
        return self.cfg


# --------------------------------------------------------------------------- #
# 1. determinism
# --------------------------------------------------------------------------- #
class TestDeterminism(TempDirTest):
    def setUp(self):
        super().setUp()
        self.img = png_bytes(1400, 900, i=3)

    def _encode_20x(self, fmt):
        cfg = make_cfg(self.tmp, thumb_fmt=fmt)
        urls = []
        for _ in range(20):
            cs._THUMB_CACHE.clear()  # force a real encode every time
            url, dims = cs.make_thumb(self.img, cfg)
            urls.append((url, dims))
        return urls

    def test_webp_identical_20_times(self):
        urls = self._encode_20x("webp")
        self.assertIsNotNone(urls[0][0])
        self.assertEqual(len({u for u, _ in urls}), 1, "thumbnail bytes are not deterministic")
        self.assertEqual(len({d for _, d in urls}), 1)

    def test_jpeg_identical_20_times(self):
        urls = self._encode_20x("jpeg")
        self.assertIsNotNone(urls[0][0])
        self.assertEqual(len({u for u, _ in urls}), 1, "thumbnail bytes are not deterministic")

    def test_cache_hit_returns_same_object(self):
        cfg = make_cfg(self.tmp)
        cs._THUMB_CACHE.clear()
        first = cs.make_thumb(self.img, cfg)
        second = cs.make_thumb(self.img, cfg)
        self.assertIs(first, second)

    def test_bytes_stable_across_processes(self):
        """Same input -> same thumbnail in a fresh interpreter with a different
        PYTHONHASHSEED. This is the property the old hash()-based cache key lost."""
        cfg = make_cfg(self.tmp)
        cs._THUMB_CACHE.clear()
        url, _dims = cs.make_thumb(self.img, cfg)
        self.assertIsNotNone(url)
        expected = hashlib.sha256(url).hexdigest()

        img_path = os.path.join(self.tmp, "img.png")
        with open(img_path, "wb") as fh:
            fh.write(self.img)
        script = (
            "import sys, hashlib; sys.path.insert(0, %r)\n"
            "import codex_slim as cs\n"
            "cfg = cs.Cfg()\n"
            "url, _ = cs.make_thumb(open(%r,'rb').read(), cfg)\n"
            "print(hashlib.sha256(url).hexdigest())\n" % (ROOT, img_path)
        )
        for seed in ("0", "12345"):
            env = dict(os.environ,
                       PYTHONHASHSEED=seed,
                       SLIM_THUMB_FMT="webp", SLIM_THUMB_W="768", SLIM_THUMB_Q="62")
            out = subprocess.run([sys.executable, "-c", script], env=env,
                                 capture_output=True, text=True, timeout=180)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stdout.strip(), expected,
                             "thumbnail differs in a fresh process (PYTHONHASHSEED=%s)" % seed)


# --------------------------------------------------------------------------- #
# 2. edge cases
# --------------------------------------------------------------------------- #
class TestMakeThumbEdges(TempDirTest):
    def setUp(self):
        super().setUp()
        self.cfg = make_cfg(self.tmp)
        cs._THUMB_CACHE.clear()

    def _thumb(self, im, fmt="webp", src="PNG"):
        cfg = make_cfg(self.tmp, thumb_fmt=fmt)
        buf = io.BytesIO()
        im.save(buf, src)
        url, dims = cs.make_thumb(buf.getvalue(), cfg)
        self.assertEqual(len(dims), 2)
        return url, dims

    def test_1x1(self):
        for fmt in ("webp", "jpeg"):
            with self.subTest(fmt=fmt):
                url, dims = self._thumb(Image.new("RGB", (1, 1), (255, 0, 0)), fmt)
                self.assertEqual(dims, (1, 1))
                if url is not None:  # a 1x1 thumb is usually *bigger*: None is legal
                    self.assertEqual(decode_url(url).size, (1, 1))

    def test_extremely_wide(self):
        for fmt in ("webp", "jpeg"):
            with self.subTest(fmt=fmt):
                url, dims = self._thumb(shot(4000, 1, 1), fmt)
                self.assertEqual(dims, (4000, 1))
                self.assertIsNotNone(url, "a 4000x1 PNG must shrink")
                tw, th = decode_url(url).size
                self.assertEqual(tw, 768)
                self.assertGreaterEqual(th, 1)

    def test_extremely_tall(self):
        for fmt in ("webp", "jpeg"):
            with self.subTest(fmt=fmt):
                url, dims = self._thumb(shot(1, 4000, 1), fmt)
                self.assertEqual(dims, (1, 4000))
                if url is not None:
                    self.assertEqual(decode_url(url).size, (1, 4000))

    def test_smaller_than_thumb_w_is_not_upscaled(self):
        im = shot(200, 150, 2)
        for fmt in ("webp", "jpeg"):
            with self.subTest(fmt=fmt):
                url, dims = self._thumb(im, fmt)
                self.assertEqual(dims, (200, 150))
                self.assertIsNotNone(url)
                got = decode_url(url).size
                self.assertEqual(got, (200, 150), "image was upscaled to %r" % (got,))
                self.assertLessEqual(got[0], 200)
                self.assertLessEqual(got[1], 150)

    def test_non_rgb_modes(self):
        base = shot(320, 240, 4)
        cases = {
            "P": (base.convert("P", palette=Image.ADAPTIVE), "PNG"),
            "PA": (base.convert("P", palette=Image.ADAPTIVE), "PNG"),
            "RGBA": (base.convert("RGBA"), "PNG"),
            "LA": (base.convert("LA"), "PNG"),
            "L": (base.convert("L"), "PNG"),
            "1": (base.convert("1"), "PNG"),
            "CMYK": (base.convert("CMYK"), "JPEG"),   # PNG cannot store CMYK
        }
        for name, (im, src) in cases.items():
            for fmt in ("webp", "jpeg"):
                with self.subTest(mode=name, fmt=fmt):
                    url, dims = self._thumb(im, fmt, src)
                    self.assertEqual(dims, (320, 240))
                    if url is not None:
                        self.assertEqual(decode_url(url).mode, "RGB")

    def test_palette_with_transparency(self):
        im = shot(320, 240, 6).convert("P", palette=Image.ADAPTIVE).convert("RGBA")
        alpha = im.getchannel("A").point(lambda v: 255 if v > 128 else 0)
        im.putalpha(alpha)
        p = im.convert("P", palette=Image.ADAPTIVE)
        p.info["transparency"] = 0
        buf = io.BytesIO()
        p.save(buf, "PNG", transparency=0)
        url, dims = cs.make_thumb(buf.getvalue(), make_cfg(self.tmp))
        self.assertEqual(dims, (320, 240))
        if url is not None:
            self.assertEqual(decode_url(url).mode, "RGB")

    def test_corrupt_png_raises(self):
        payloads = {
            "png-header-only": b"\x89PNG\r\n\x1a\n",
            "png-garbage": b"\x89PNG\r\n\x1a\n" + b"\x00" * 64,
            "not-an-image": b"hello world, definitely not an image",
            "truncated-real-png": png_bytes(300, 200, 1)[:400],
        }
        for name, payload in payloads.items():
            with self.subTest(payload=name):
                with self.assertRaises(Exception):
                    cs.make_thumb(payload, self.cfg)

    def test_never_inflates(self):
        """A 69-byte 1x1 PNG must not become a ~600-byte JPEG."""
        url, dims = self._thumb(Image.new("RGB", (1, 1), (0, 0, 0)), fmt="jpeg")
        self.assertIsNone(url)
        self.assertEqual(dims, (1, 1))
        self.assertEqual(cs.make_thumb(to_png(Image.new("RGB", (1, 1))),
                                       make_cfg(self.tmp, thumb_fmt="jpeg"))[0], None)

    def test_output_is_never_bigger_than_the_source(self):
        for i, (w, h) in enumerate([(1, 1), (3, 3), (8, 8), (64, 64), (900, 700)]):
            for fmt in ("webp", "jpeg"):
                with self.subTest(size=(w, h), fmt=fmt):
                    src = png_bytes(w, h, i, noise=0)
                    url, _ = self._thumb(shot(w, h, i, noise=0), fmt)
                    if url is not None:
                        payload = base64.b64decode(url.split(b";base64,")[1])
                        self.assertLess(len(payload), len(src))

    def test_missing_pillow_is_an_error_not_a_crash(self):
        old = cs.Image
        cs.Image = None
        try:
            with self.assertRaises(Exception):
                cs.make_thumb(png_bytes(50, 50, 0), self.cfg)
        finally:
            cs.Image = old


# --------------------------------------------------------------------------- #
# 3. cache key
# --------------------------------------------------------------------------- #
class TestCacheKey(TempDirTest):
    def setUp(self):
        super().setUp()
        self.cfg = make_cfg(self.tmp)
        cs._THUMB_CACHE.clear()

    def _same_length_pair(self):
        """Two different images with *identical* byte length (PNG trailers are
        ignored by decoders, so padding is free)."""
        a = png_bytes(400, 300, i=1)
        b = png_bytes(400, 300, i=2)
        n = max(len(a), len(b))
        a = a + b"\x00" * (n - len(a))
        b = b + b"\x00" * (n - len(b))
        self.assertEqual(len(a), len(b))
        self.assertNotEqual(a, b)
        return a, b

    def test_same_length_different_bytes_have_different_keys(self):
        a, b = self._same_length_pair()
        ka = cs._thumb_key(a, 768, 62, "webp")
        kb = cs._thumb_key(b, 768, 62, "webp")
        self.assertNotEqual(ka, kb)
        # the key must not be built from the salted builtin hash()
        self.assertIn(hashlib.blake2b(a, digest_size=16).digest(), ka)

    def test_same_length_images_do_not_cross_hit(self):
        a, b = self._same_length_pair()
        url_a, _ = cs.make_thumb(a, self.cfg)
        url_b, _ = cs.make_thumb(b, self.cfg)
        self.assertIsNotNone(url_a)
        self.assertIsNotNone(url_b)
        self.assertNotEqual(url_a, url_b, "two same-length images shared a thumb")
        # each URL must be the thumbnail of its *own* source
        cs._THUMB_CACHE.clear()
        self.assertEqual(url_a, cs.make_thumb(a, self.cfg)[0])
        cs._THUMB_CACHE.clear()
        self.assertEqual(url_b, cs.make_thumb(b, self.cfg)[0])

    def test_key_depends_on_settings(self):
        png = png_bytes(300, 200, 0)
        k = cs._thumb_key(png, 768, 62, "webp")
        self.assertEqual(k, cs._thumb_key(png, 768, 62, "webp"))
        self.assertNotEqual(k, cs._thumb_key(png, 512, 62, "webp"))
        self.assertNotEqual(k, cs._thumb_key(png, 768, 40, "webp"))
        self.assertNotEqual(k, cs._thumb_key(png, 768, 62, "jpeg"))

    def test_key_is_blake2b_128_and_not_hash(self):
        png = png_bytes(120, 90, 0)
        k = cs._thumb_key(png, 768, 62, "webp")
        digest = hashlib.blake2b(png, digest_size=16).digest()
        self.assertEqual(len(digest), 16)
        self.assertTrue(k.endswith(digest))
        # a hash()-derived key would encode a 64-bit int; ours carries the digest
        self.assertNotIn(str(hash(png)).encode(), k)

    def test_cache_does_not_grow_past_max(self):
        old_max = cs._THUMB_CACHE_MAX
        cs._THUMB_CACHE_MAX = 4
        try:
            for i in range(12):
                cs.make_thumb(png_bytes(120, 90, i % 6), self.cfg)
            self.assertLessEqual(len(cs._THUMB_CACHE), 5)
        finally:
            cs._THUMB_CACHE_MAX = old_max
            cs._THUMB_CACHE.clear()


# --------------------------------------------------------------------------- #
# 4. rewrite_body
# --------------------------------------------------------------------------- #
class TestRewriteBody(TempDirTest):
    def setUp(self):
        super().setUp()
        self.cfg = make_cfg(self.tmp)
        cs._THUMB_CACHE.clear()

    def test_70_images_survive_and_shrink(self):
        pngs = corpus(70)
        body = build_body(pngs)
        self.assertGreater(len(body), 5_000_000, "fixture should look like a real 30MB-class body")
        self.assertEqual(count_images(body), 70)

        new, st = cs.rewrite_body(body, self.cfg)

        self.assertFalse(st.get("fallback"), "unexpected fallback: %r" % (st.get("fallback"),))
        self.assertEqual(st["images"], 70)
        self.assertEqual(st["thumbs"], 68)      # keep_full=2
        self.assertEqual(st["full_kept"], 2)
        self.assertEqual(st["img_errors"], 0)

        self.assertEqual(count_images(new), 70, "input_image count changed")
        drop = 1 - len(new) / len(body)
        self.assertGreater(drop, 0.80, "only %.1f%% smaller" % (drop * 100))
        json.loads(new)  # must parse
        self.assertTrue(st.get("json_ok"))

    def test_newest_n_keep_original_pixels(self):
        pngs = corpus(6, 400, 300)
        body = build_body(pngs)
        cfg = make_cfg(self.tmp, keep_full=2)
        new, st = cs.rewrite_body(body, cfg)
        self.assertEqual(st["thumbs"], 4)
        self.assertEqual(st["full_kept"], 2)
        # the last two images must be byte-identical to the originals
        for png in pngs[-2:]:
            self.assertIn(data_url(png).encode(), new)
        for png in pngs[:-2]:
            self.assertNotIn(data_url(png).encode(), new)

    def test_non_image_text_is_preserved(self):
        """Only the image objects may change; every other byte must survive."""
        pngs = corpus(3, 300, 200)
        body = build_body(pngs)
        cfg = make_cfg(self.tmp, keep_full=0)
        out, st = cs.rewrite_body(body, cfg)
        self.assertEqual(st["thumbs"], 3)

        before, after = json.loads(body), json.loads(out)
        self.assertEqual(before["instructions"], after["instructions"])
        self.assertEqual(after["instructions"], LONG_TEXT)
        self.assertEqual(before["model"], after["model"])
        ci_before = before["input"][0]["content"]
        ci_after = after["input"][0]["content"]
        self.assertEqual(len(ci_before), len(ci_after))
        for a, b in zip(ci_before, ci_after):
            if a["type"] == "input_text":
                self.assertEqual(a, b, "a text turn was modified")

        # and the untouched prefix of the document is byte-identical
        cut = body.find(b'{"type": "input_image"')
        self.assertGreater(cut, 0)
        self.assertTrue(out.startswith(body[:cut]))

    def test_no_images_is_a_skip(self):
        body = json.dumps({"input": [{"type": "input_text", "text": "hi"}]}).encode()
        new, st = cs.rewrite_body(body, self.cfg)
        self.assertEqual(st["skipped"], "no-input-image")
        self.assertEqual(new, body)
        self.assertFalse(st.get("fallback"))

    def test_all_images_recent_is_a_skip(self):
        pngs = corpus(2, 300, 200)
        body = build_body(pngs)
        new, st = cs.rewrite_body(body, make_cfg(self.tmp, keep_full=5))
        self.assertEqual(st["skipped"], "all-images-recent")
        self.assertEqual(new, body)
        self.assertEqual(st["full_kept"], 2)

    def test_corrupt_image_is_kept_not_fatal(self):
        good = png_bytes(600, 400, 5)
        broken = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        body = build_body([good, broken, good])
        new, st = cs.rewrite_body(body, make_cfg(self.tmp, keep_full=1))
        self.assertFalse(st.get("fallback"))
        self.assertEqual(st["img_errors"], 1)
        self.assertEqual(st["thumbs"], 1)            # only the first (good) image
        self.assertEqual(st["full_kept"], 2)         # broken one kept + newest kept
        self.assertIn(data_url(broken).encode(), new, "broken image was not kept verbatim")
        self.assertEqual(count_images(new), 3)
        json.loads(new)

    def test_undecodable_base64_image_is_kept(self):
        payload = {"input": [{"type": "message", "content": [
            {"type": "input_image", "image_url": "data:image/png;base64,!!!!not-base64!!!!"},
            {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
        ]}]}
        body = json.dumps(payload).encode()
        new, st = cs.rewrite_body(body, make_cfg(self.tmp, keep_full=0))
        self.assertFalse(st.get("fallback"))
        self.assertEqual(new, body)  # nothing shrinkable, nothing broken

    def test_placeholder_mode(self):
        pngs = corpus(5, 500, 400)
        body = build_body(pngs)
        cfg = make_cfg(self.tmp, mode="placeholder", keep_full=1)
        new, st = cs.rewrite_body(body, cfg)
        self.assertFalse(st.get("fallback"))
        self.assertEqual(st["placeholders"], 4)
        self.assertIn(b"screenshot omitted by local bandwidth proxy", new)
        self.assertEqual(count_images(new), 1)
        json.loads(new)
        self.assertLess(len(new), len(body))

    def test_output_is_still_json_with_awkward_detail_values(self):
        pngs = corpus(3, 400, 300)
        body = build_body(pngs, detail_action="original")
        new, st = cs.rewrite_body(body, make_cfg(self.tmp, keep_full=1))
        self.assertFalse(st.get("fallback"))
        doc = json.loads(new)
        content = doc["input"][0]["content"]
        images = [c for c in content if c.get("type") == "input_image"]
        self.assertEqual(len(images), 3)
        self.assertEqual(images[-1]["detail"], "original")   # untouched
        self.assertEqual(images[0]["detail"], "high")        # thumbnailed
        for im in images[:2]:
            self.assertTrue(im["image_url"].startswith("data:image/webp;base64,"))

    def test_ids_and_other_fields_untouched(self):
        body = json.dumps({
            "id": "resp_abc",
            "prompt_cache_key": "k-123",
            "input": [{"type": "message", "content": [
                {"type": "input_image", "image_url": data_url(png_bytes(400, 300, 0))},
                {"type": "input_image", "image_url": data_url(png_bytes(400, 300, 1))},
            ]}],
        }).encode()
        new, st = cs.rewrite_body(body, make_cfg(self.tmp, keep_full=0))
        self.assertFalse(st.get("fallback"))
        self.assertRegex(new, rb'"id":\s*"resp_abc"')
        self.assertRegex(new, rb'"prompt_cache_key":\s*"k-123"')
        self.assertEqual(count_images(new), 2)

    def test_broken_thumb_output_falls_back_to_original(self):
        """If a helper ever produces something that drops an image URL, the
        guard must hand back the original body instead of shipping it."""
        pngs = corpus(4, 400, 300)
        body = build_body(pngs)
        original = cs.make_thumb
        cs.make_thumb = lambda img, cfg: (b"", (10, 10))  # invalid: no data URL at all
        try:
            new, st = cs.rewrite_body(body, make_cfg(self.tmp, keep_full=0))
        finally:
            cs.make_thumb = original
        self.assertEqual(st["fallback"], cs.F_IMAGE_COUNT)
        self.assertEqual(new, body)
        self.assertIs(new, body)
        self.assertEqual(st["bytes_after"], len(body))
        self.assertEqual(st["ratio"], 0.0)

    def test_rewrite_body_never_raises(self):
        for payload in (b"", b"{", b"{}", b"null", b'{"a":', b"\xff\xfe garbage",
                        b'{"image_url":"data:image/png;base64,"}'):
            with self.subTest(payload=payload[:20]):
                new, st = cs.rewrite_body(payload, self.cfg)
                self.assertIsInstance(new, bytes)
                self.assertEqual(st["bytes_before"], len(payload))


# --------------------------------------------------------------------------- #
# 5. addon-level behaviour: threshold + error isolation
# --------------------------------------------------------------------------- #
class TestAddonIsolation(TempDirTest):
    def setUp(self):
        super().setUp()
        self.cfg = self.setUpCfg()
        cs._THUMB_CACHE.clear()
        self.body = build_body(corpus(6, 500, 400))

    def addon(self, **over):
        if over:
            self.cfg = make_cfg(self.tmp, **over)
        return cs.CodexSlim(self.cfg)

    # -- threshold ---------------------------------------------------------
    def test_body_below_min_bytes_is_returned_by_identity(self):
        cfg = self.setUpCfg(min_bytes=len(self.body) + 1)
        flow = FakeFlow(FakeRequest(self.body))
        cs.CodexSlim(cfg).request(flow)
        self.assertIs(flow.request.raw_content, self.body, "body object was replaced")
        self.assertEqual(self.events(cfg), [])

    def test_body_above_min_bytes_is_rewritten(self):
        cfg = self.setUpCfg(min_bytes=1)
        flow = FakeFlow(FakeRequest(self.body, headers={"content-length": str(len(self.body))}))
        cs.CodexSlim(cfg).request(flow)
        new = flow.request.raw_content
        self.assertIsNot(new, self.body)
        self.assertLess(len(new), len(self.body))
        self.assertEqual(flow.request.headers["content-length"], str(len(new)))
        self.assertNotIn("transfer-encoding", flow.request.headers)
        ev = self.events(cfg)
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["event"], "rewrite")
        self.assertTrue(ev[0]["json_ok"])

    def test_non_json_body_is_untouched(self):
        cfg = self.setUpCfg(min_bytes=1)
        raw = b"--boundary\r\nContent-Disposition: form-data\r\n\r\n"
        flow = FakeFlow(FakeRequest(raw))
        cs.CodexSlim(cfg).request(flow)
        self.assertIs(flow.request.raw_content, raw)
        self.assertEqual(self.events(cfg), [])

    def test_unmatched_host_and_path_are_untouched(self):
        cfg = self.setUpCfg(min_bytes=1)
        for req in (FakeRequest(self.body, path="/v1/other"),
                    FakeRequest(self.body, host="example.com"),
                    FakeRequest(self.body, method="GET")):
            flow = FakeFlow(req)
            cs.CodexSlim(cfg).request(flow)
            self.assertIs(flow.request.raw_content, self.body)
        self.assertEqual(self.events(cfg), [])

    def test_pause_file_bypasses_everything(self):
        cfg = self.setUpCfg(min_bytes=1)
        open(cfg.pause_file, "w").close()
        flow = FakeFlow(FakeRequest(self.body))
        cs.CodexSlim(cfg).request(flow)
        self.assertIs(flow.request.raw_content, self.body)

    def test_mode_off_bypasses_everything(self):
        cfg = self.setUpCfg(min_bytes=1, mode="off")
        flow = FakeFlow(FakeRequest(self.body))
        cs.CodexSlim(cfg).request(flow)
        self.assertIs(flow.request.raw_content, self.body)

    def test_dry_run_does_not_touch_the_flow_but_logs(self):
        cfg = self.setUpCfg(min_bytes=1, dry_run=True)
        flow = FakeFlow(FakeRequest(self.body))
        cs.CodexSlim(cfg).request(flow)
        self.assertIs(flow.request.raw_content, self.body)
        ev = self.events(cfg)
        self.assertEqual(ev[0]["event"], "dry-run")
        self.assertIn("wire_after", ev[0])

    # -- error isolation ---------------------------------------------------
    def _assert_passthrough(self, flow, cfg, reason):
        self.assertIs(flow.request.raw_content, self.body, "original body not sent")
        evs = self.events(cfg)
        self.assertEqual(len(evs), 1, "expected exactly one event, got %r" % (evs,))
        rec = evs[0]
        self.assertEqual(rec["event"], "fallback")
        self.assertEqual(rec["reason"], reason)
        self.assertIn("via", rec)
        # stats.sh aggregates on wire_before: a fallback must not look like a rewrite
        self.assertNotIn("wire_before", rec)
        return rec

    def test_rewrite_exception_falls_back(self):
        cfg = self.setUpCfg(min_bytes=1)
        original = cs.rewrite_body

        def boom(body, cfg_):
            raise RuntimeError("synthetic rewrite explosion")

        cs.rewrite_body = boom
        try:
            flow = FakeFlow(FakeRequest(self.body))
            cs.CodexSlim(cfg).request(flow)
        finally:
            cs.rewrite_body = original
        rec = self._assert_passthrough(flow, cfg, cs.F_REWRITE)
        self.assertNotIn("synthetic rewrite explosion", str(rec))

    def test_unexpected_hook_exception_falls_back(self):
        cfg = self.setUpCfg(min_bytes=1)

        class Exploding(cs.CodexSlim):
            def _handle(self, flow):
                raise ValueError("synthetic bug")

        flow = FakeFlow(FakeRequest(self.body))
        Exploding(cfg).request(flow)
        rec = self._assert_passthrough(flow, cfg, cs.F_UNEXPECTED)
        self.assertEqual(rec["via"], "rewrite-fail")

    def test_encode_exception_falls_back(self):
        cfg = self.setUpCfg(min_bytes=1)
        original = cs.encode_body
        cs.encode_body = lambda data, enc: (_ for _ in ()).throw(OSError("zstd died"))
        try:
            flow = FakeFlow(FakeRequest(self.body))
            cs.CodexSlim(cfg).request(flow)
        finally:
            cs.encode_body = original
        self._assert_passthrough(flow, cfg, cs.F_ENCODE)

    def test_decode_exception_falls_back(self):
        cfg = self.setUpCfg(min_bytes=1)
        flow = FakeFlow(FakeRequest(b"not-zstd-at-all", headers={"content-encoding": "zstd"}))
        self.body = b"not-zstd-at-all"
        cs.CodexSlim(cfg).request(flow)
        rec = self._assert_passthrough(flow, cfg, cs.F_DECODE)
        self.assertEqual(rec["enc"], "zstd")

    def test_structure_mismatch_falls_back(self):
        """A helper that silently loses an image URL must not reach the wire."""
        cfg = self.setUpCfg(min_bytes=1)
        original = cs.make_thumb
        cs.make_thumb = lambda img, cfg_: (b"", (1, 1))
        try:
            flow = FakeFlow(FakeRequest(self.body))
            cs.CodexSlim(cfg).request(flow)
        finally:
            cs.make_thumb = original
        rec = self._assert_passthrough(flow, cfg, cs.F_IMAGE_COUNT)
        self.assertEqual(rec["via"], "verify-fail")

    def test_verify_off_still_runs_cheap_invariants(self):
        cfg = self.setUpCfg(min_bytes=1, verify=False)
        original = cs.make_thumb
        cs.make_thumb = lambda img, cfg_: (b"", (1, 1))
        try:
            flow = FakeFlow(FakeRequest(self.body))
            cs.CodexSlim(cfg).request(flow)
        finally:
            cs.make_thumb = original
        self._assert_passthrough(flow, cfg, cs.F_IMAGE_COUNT)

    def test_gzip_round_trip(self):
        import gzip
        cfg = self.setUpCfg(min_bytes=1)
        raw = gzip.compress(self.body, 6)
        flow = FakeFlow(FakeRequest(raw, headers={"content-encoding": "gzip"}))
        cs.CodexSlim(cfg).request(flow)
        out = flow.request.raw_content
        self.assertIsNot(out, raw)
        self.assertLess(len(out), len(raw))
        self.assertEqual(json.loads(gzip.decompress(out))["model"], "gpt-5-codex")
        self.assertEqual(flow.request.headers["content-length"], str(len(out)))

    def test_legacy_log_field_names_unchanged(self):
        cfg = self.setUpCfg(min_bytes=1)
        flow = FakeFlow(FakeRequest(self.body))
        cs.CodexSlim(cfg).request(flow)
        rec = self.events(cfg)[0]
        for key in ("t", "event", "images", "full_kept", "thumbs", "placeholders",
                    "bytes_before", "bytes_after", "ratio", "ms", "host", "path",
                    "enc", "raw_before", "wire_before", "wire_after", "wire_ratio",
                    "json_ok"):
            self.assertIn(key, rec, "log field %r disappeared" % key)
        self.assertEqual(rec["event"], "rewrite")

    def test_backend_error_is_logged(self):
        cfg = self.setUpCfg(min_bytes=1)
        flow = FakeFlow(FakeRequest(self.body), FakeResponse(400, '{"detail":"bad"}'))
        cs.CodexSlim(cfg).response(flow)
        rec = self.events(cfg)[0]
        self.assertEqual(rec["event"], "backend-error")
        self.assertEqual(rec["status"], 400)

    def test_apply_failure_rolls_the_body_back(self):
        """If swapping the body in ever fails, the original must be restored."""
        cfg = self.setUpCfg(min_bytes=1)
        original = self.body

        class HalfBroken(FakeRequest):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                self.sets = 0

            @property
            def raw_content(self):
                return self._body

            @raw_content.setter
            def raw_content(self, v):
                self.sets += 1
                if self.sets == 1:                    # the forward write fails
                    raise IOError("synthetic write failure")
                self._body = v if isinstance(v, bytes) else bytes(v)

        flow = FakeFlow(HalfBroken(original))
        cs.CodexSlim(cfg).request(flow)
        self.assertEqual(flow.request.sets, 2, "rollback write never happened")
        self.assertIs(flow.request.raw_content, original, "body was not rolled back")
        evs = self.events(cfg)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["event"], "fallback")
        self.assertEqual(evs[0]["reason"], cs.F_UNEXPECTED)
        self.assertNotIn("synthetic write failure", str(evs[0]))


# --------------------------------------------------------------------------- #
# 6. websocket addon
# --------------------------------------------------------------------------- #
@unittest.skipUnless(HAVE_WS, "mitmproxy not importable: codex_slim_ws skipped")
class TestWebSocketAddon(TempDirTest):
    def setUp(self):
        super().setUp()
        self.cfg = make_cfg(self.tmp, min_bytes=1)
        cs._THUMB_CACHE.clear()
        self.body = build_body(corpus(6, 500, 400))

    def addon(self, cfg):
        a = csw.CodexSlimWS()
        a.cfg = cfg
        return a

    def test_frame_is_rewritten(self):
        flow, msg = ws_flow(self.body)
        self.addon(self.cfg).websocket_message(flow)
        self.assertLess(len(msg.content), len(self.body))
        self.assertEqual(count_images(msg.content), 6)
        json.loads(msg.content)
        ev = [e for e in read_events(self.cfg.log_path) if e.get("event") == "ws-rewrite"]
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["transport"], "websocket")
        self.assertIn("wire_before", ev[0])

    def test_s2c_frames_are_ignored(self):
        flow, msg = ws_flow(self.body)
        msg.from_client = False
        self.addon(self.cfg).websocket_message(flow)
        self.assertEqual(msg.content, self.body)

    def test_fallback_keeps_the_frame(self):
        flow, msg = ws_flow(self.body)
        original = cs.make_thumb
        cs.make_thumb = lambda img, cfg_: (b"", (1, 1))
        try:
            self.addon(self.cfg).websocket_message(flow)
        finally:
            cs.make_thumb = original
        self.assertIs(msg.content, self.body)
        ev = [e for e in read_events(self.cfg.log_path) if e.get("event") == "fallback"]
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["reason"], cs.F_IMAGE_COUNT)
        self.assertEqual(ev[0]["transport"], "websocket")
        self.assertNotIn("wire_before", ev[0])

    def test_rewrite_body_exception_keeps_the_frame(self):
        flow, msg = ws_flow(self.body)
        original = cs.rewrite_body

        def boom(body, cfg):
            raise RuntimeError("synthetic ws explosion")

        cs.rewrite_body = boom
        try:
            self.addon(self.cfg).websocket_message(flow)
        finally:
            cs.rewrite_body = original
        self.assertIs(msg.content, self.body)
        ev = [e for e in read_events(self.cfg.log_path) if e.get("event") == "fallback"]
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["reason"], cs.F_UNEXPECTED)

    def test_small_frame_untouched(self):
        flow, msg = ws_flow(b'{"tiny":true}')
        cfg = make_cfg(self.tmp, min_bytes=1_000_000)
        self.addon(cfg).websocket_message(flow)
        self.assertIs(msg.content, b'{"tiny":true}')


# --------------------------------------------------------------------------- #
# 7. real mitmproxy flow objects (skipped when mitmproxy is not installed)
# --------------------------------------------------------------------------- #
try:  # pragma: no cover
    from mitmproxy.http import Request as _MRequest
    from mitmproxy.test import tflow as _tflow
    HAVE_TFLOW = True
except Exception:  # pragma: no cover
    HAVE_TFLOW = False


@unittest.skipUnless(HAVE_TFLOW, "mitmproxy.test.tflow not importable")
class TestRealMitmproxyFlow(TempDirTest):
    """The fake flow above is convenient; this one is real mitmproxy plumbing —
    the same raw_content setter, Headers and content-encoding handling the addon
    touches in production."""

    def setUp(self):
        super().setUp()
        self.body = build_body(corpus(5, 600, 400))
        cs._THUMB_CACHE.clear()

    def _flow(self, body, host="chatgpt.com", path="/backend-api/codex/responses",
              enc="identity", extra_headers=None):
        flow = _tflow.tflow(req=_MRequest.make("POST", "https://%s%s" % (host, path)))
        flow.request.headers["content-encoding"] = enc
        flow.request.raw_content = body
        flow.request.headers["content-length"] = str(len(body))
        for k, v in (extra_headers or {}).items():
            flow.request.headers[k] = v
        return flow

    def test_rewrite_on_a_real_flow(self):
        cfg = self.setUpCfg(min_bytes=1)
        flow = self._flow(self.body)
        cs.CodexSlim(cfg).request(flow)
        out = flow.request.raw_content
        self.assertLess(len(out), len(self.body))
        self.assertEqual(flow.request.headers["content-length"], str(len(out)))
        self.assertEqual(count_images(out), 5)
        json.loads(out)
        self.assertEqual(self.events(cfg)[0]["event"], "rewrite")

    def test_framing_headers_are_cleaned_up(self):
        cfg = self.setUpCfg(min_bytes=1)
        flow = self._flow(self.body, extra_headers={"transfer-encoding": "chunked",
                                                    "content-md5": "deadbeef"})
        cs.CodexSlim(cfg).request(flow)
        self.assertNotIn("transfer-encoding", flow.request.headers)
        self.assertNotIn("content-md5", flow.request.headers)
        self.assertEqual(flow.request.headers["content-length"], str(len(flow.request.raw_content)))

    def test_zstd_round_trip(self):
        import zstandard as zstd
        cfg = self.setUpCfg(min_bytes=1)
        raw = zstd.ZstdCompressor(level=3).compress(self.body)
        flow = self._flow(raw, enc="zstd")
        cs.CodexSlim(cfg).request(flow)
        out = flow.request.raw_content
        self.assertLess(len(out), len(raw))
        self.assertEqual(flow.request.headers["content-encoding"], "zstd")
        plain = zstd.ZstdDecompressor().decompress(out, max_output_size=64 << 20)
        self.assertEqual(count_images(plain), 5)
        json.loads(plain)

    def test_fallback_on_a_real_flow_leaves_it_alone(self):
        cfg = self.setUpCfg(min_bytes=1)
        original = cs.make_thumb
        cs.make_thumb = lambda img, cfg_: (b"", (1, 1))
        try:
            flow = self._flow(self.body)
            cs.CodexSlim(cfg).request(flow)
        finally:
            cs.make_thumb = original
        self.assertEqual(flow.request.raw_content, self.body)
        self.assertEqual(self.events(cfg)[0]["event"], "fallback")


# --------------------------------------------------------------------------- #
# 7. sanity of the module wiring
# --------------------------------------------------------------------------- #
class TestModuleWiring(unittest.TestCase):
    def test_addons_list(self):
        self.assertEqual(len(cs.addons), 1)
        self.assertIsInstance(cs.addons[0], cs.CodexSlim)

    def test_cfg_env_names(self):
        names = [n for n in dir(cs.Cfg()) if not n.startswith("_")]
        self.assertIn("min_bytes", names)
        self.assertEqual(cs.Cfg().log_path, os.environ.get("SLIM_LOG", os.path.expanduser("~/.local/state/codex-slim/logs/events.jsonl")))

    def test_fallback_via_mapping_covers_every_reason(self):
        for reason in (cs.F_REWRITE, cs.F_DECODE, cs.F_ENCODE, cs.F_EMPTY,
                       cs.F_STRUCTURE, cs.F_IMAGE_COUNT, cs.F_VERIFY, cs.F_UNEXPECTED):
            self.assertIn(reason, cs._VIA)

    def test_fallback_record_shape(self):
        rec = cs.fallback_record({"fallback": cs.F_VERIFY, "fallback_detail": "x",
                                  "images": 3, "bytes_before": 10}, host="chatgpt.com")
        self.assertEqual(rec["event"], "fallback")
        self.assertEqual(rec["reason"], cs.F_VERIFY)
        self.assertEqual(rec["via"], "verify-fail")
        self.assertEqual(rec["images"], 3)
        self.assertEqual(rec["host"], "chatgpt.com")
        self.assertNotIn("wire_before", rec)
        self.assertEqual(list(rec)[0], "t")

    def test_fallback_record_strips_wire_fields_even_if_present(self):
        rec = cs.fallback_record({"fallback": cs.F_ENCODE, "images": 7,
                                  "wire_before": 123, "wire_after": 45, "wire_ratio": 0.6,
                                  "framing": None})
        for key in ("wire_before", "wire_after", "wire_ratio", "framing", "fallback"):
            self.assertNotIn(key, rec)
        self.assertEqual(rec["images"], 7)


if __name__ == "__main__":
    unittest.main(verbosity=2)
