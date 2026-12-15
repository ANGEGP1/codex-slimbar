"""Age and group selection in the shared rewrite policy, using synthetic images."""
import io
import json
import os
import unittest
from unittest.mock import patch

from PIL import Image

from tests.test_recent import packed, text, tool, user
from tests.test_slim import cs, data_url, decode_url, png_bytes, to_png


def followups(n):
    return [user(text(f"继续 {i}")) for i in range(n)]


def picture(data, mime="png"):
    return {"type": "input_image", "image_url": data_url(data, mime), "detail": "original"}


class Aging(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pngs = [png_bytes(1152, 432, i, noise=0) for i in (1, 2)]
        cls.a, cls.b = map(picture, cls.pngs)
        frames = [Image.open(io.BytesIO(png)) for png in cls.pngs]
        gif = io.BytesIO()
        frames[0].save(gif, "GIF", save_all=True, append_images=frames[1:], duration=80, loop=0)
        cls.gif = gif.getvalue()

    def setUp(self):
        with patch.dict(os.environ, {"SLIM_MODE": "recent", "SLIM_THUMB_FMT": "webp"}, clear=True):
            self.cfg = cs.Cfg()
        self.addCleanup(cs._THUMB_CACHE.clear)
        cs._THUMB_CACHE.clear()
        self.ta, self.tb = map(self.thumbnail, self.pngs)

    def thumbnail(self, png):
        url, _ = cs.make_thumb(png, self.cfg)
        self.assertIsNotNone(url)
        self.assertEqual(decode_url(url).size, (768, 288))
        return {"type": "input_image", "image_url": url.decode(), "detail": "original"}

    def check(self, rows, expected, *, full, thumbs, removed):
        body = packed(rows)
        out, stats = cs.rewrite_body(body, self.cfg)
        self.assertNotIn("fallback", stats)
        self.assertEqual(json.loads(out)["input"], expected)
        self.assertEqual((stats["full_kept"], stats["thumbs"], stats["removed"]),
                         (full, thumbs, removed))
        self.assertEqual(stats["images"], full + thumbs + removed)
        self.assertEqual(stats["placeholders"], 0)
        self.assertNotIn(b"slim-image", out)
        self.assertNotIn(b"omitted by local bandwidth proxy", out)
        if not (thumbs or removed):
            self.assertEqual(out, body)
        return out

    def test_two_uploads_then_eight_text_turns(self):
        # B itself adds one user message to A's age.
        for n, pair in enumerate(("FF", "FF", "FF", "TF", "TT", "TT", "-T", "--", "--")):
            with self.subTest(text_turns=n):
                tail = followups(n)
                expected = []
                for label, state, original, thumb in zip("AB", pair, (self.a, self.b), (self.ta, self.tb)):
                    images = {"F": [original], "T": [thumb], "-": []}[state]
                    expected.append(user(text(label), *images))
                self.check([user(text("A"), self.a), user(text("B"), self.b)] + tail,
                           expected + tail, full=pair.count("F"), thumbs=pair.count("T"),
                           removed=pair.count("-"))

    def test_only_later_user_messages_age_tools(self):
        assistant = {"type": "message", "role": "assistant",
                     "content": [{"type": "output_text", "text": "已完成"}]}
        noise = [assistant, tool(9, text("ok")), {"role":"developer", "content":"notes"}] * 6
        first = tool(1, self.a)
        second = {"role": "tool", "content": [self.b]}
        for n, state in ((0, "FF"), (3, "TF"), (6, "-T"), (7, "--")):
            with self.subTest(text_turns=n):
                middle = noise + [user(text("下一步"))]
                tail = noise + followups(n)
                left = {"F": first, "T": tool(1, self.ta), "-": dict(first, output="")}[state[0]]
                right = {"F": second, "T": dict(second, content=[self.tb]),
                         "-": dict(second, content="")}[state[1]]
                self.check([first] + middle + [second] + tail, [left] + middle + [right] + tail,
                           full=state.count("F"), thumbs=state.count("T"), removed=state.count("-"))

    def test_group_cutoff_precedes_age_and_does_not_split_batches(self):
        # Even the oldest two groups here are only two user messages old.
        latest = [user(self.b), tool(2, self.b, self.a), user(*[self.a]*7), tool(3, *[self.b]*8)]
        rows = [user(self.a), tool(1, self.b)] + latest
        self.check(rows, [dict(user(), content=""), dict(tool(1), output="")] + latest,
                   full=18, thumbs=0, removed=2)

    def test_all_eight_per_group_shrink_without_changing_type_or_detail(self):
        self.cfg.placeholder_keep = 1
        originals, expected = [], []
        for kind in ("input_image", "image_url"):
            for detail in ("low", "auto", "high", None):
                png = png_bytes(1152, 432, i=len(originals), noise=0)
                shell = {"type": kind}
                if detail:
                    shell["detail"] = detail
                originals.append(dict(shell, image_url=data_url(png)))
                expected.append(dict(shell, image_url=self.thumbnail(png)["image_url"]))
        cs._THUMB_CACHE.clear()
        tail = followups(4)
        self.check([user(*originals), tool(1, *originals)] + tail,
                   [user(*expected), tool(1, *expected)] + tail,
                   full=0, thumbs=16, removed=0)

    def test_corrupt_and_animated_keep_original_while_sibling_shrinks(self):
        animated = picture(self.gif, "gif")
        corrupt = picture(self.pngs[0][:100])
        tail = followups(4)
        self.check([tool(1, corrupt, self.b, animated)] + tail,
                   [tool(1, corrupt, self.tb, animated)] + tail,
                   full=2, thumbs=1, removed=0)

    def test_recent_does_not_reuse_legacy_single_frame_thumbnail(self):
        self.assertIsNone(cs.make_thumb(self.gif, self.cfg)[0])
        with patch.object(self.cfg, "mode", "thumb"):
            self.assertIsNotNone(cs.make_thumb(self.gif, self.cfg)[0])
        rows = [user(picture(self.gif, "gif"))] + followups(4)
        self.check(rows, rows, full=1, thumbs=0, removed=0)

    def test_transparency_webp_retains_alpha_jpeg_uses_white_matte(self):
        image = Image.new("RGBA", (1536, 576), (0, 0, 0, 0))
        image.paste((0, 0, 0, 128), (512, 0, 1024, 576))
        image.paste((0, 0, 0, 255), (1024, 0, 1536, 576))
        body = packed([user(picture(to_png(image)))] + followups(4))
        for fmt in ("webp", "jpeg"):
            with self.subTest(fmt=fmt):
                self.cfg.thumb_fmt = fmt
                out, stats = cs.rewrite_body(body, self.cfg)
                self.assertEqual(stats["thumbs"], 1)
                part = json.loads(out)["input"][0]["content"][0]
                thumb = decode_url(part["image_url"].encode())
                self.assertEqual(thumb.format, fmt.upper())
                pixels = [thumb.getpixel((x, 144)) for x in (128, 384, 640)]
                if fmt == "webp":
                    self.assertEqual([pixel[3] for pixel in pixels], [0, 128, 255])
                else:
                    for pixel, shade in zip(pixels, (255, 127, 0)):
                        for channel in pixel:
                            self.assertAlmostEqual(channel, shade, delta=3)

    def test_exif_rotation_applied_before_resizing(self):
        # Stored vertically, displayed horizontally with a dark-to-light gradient.
        stored = Image.open(io.BytesIO(self.pngs[0])).transpose(Image.Transpose.ROTATE_90)
        exif = Image.Exif()
        exif[274] = 6
        jpeg = io.BytesIO()
        stored.save(jpeg, "JPEG", quality=95, exif=exif)
        body = packed([user(picture(jpeg.getvalue(), "jpeg"))] + followups(6))
        out, stats = cs.rewrite_body(body, self.cfg)
        self.assertEqual(stats["thumbs"], 1)
        part = json.loads(out)["input"][0]["content"][0]
        thumb = decode_url(part["image_url"].encode())
        self.assertEqual(thumb.size, (768, 288))
        self.assertEqual(thumb.getexif().get(274, 1), 1)
        self.assertLess(thumb.getpixel((700, 20))[0], thumb.getpixel((700, 260))[0])

    def test_custom_tool_in_nested_request_counts_plain_string_user_turns(self):
        first = dict(tool(1, self.a), type="custom_tool_call_output")
        tail = [{"role": "user", "content": "再看一下"}] * 4
        doc = {"type": "response.create", "response": {"input": [first] + tail}}
        body = json.dumps(doc, indent=2).encode()
        out, stats = cs.rewrite_body(body, self.cfg)
        self.assertEqual(stats["thumbs"], 1)
        self.assertEqual(out, body.replace(self.a["image_url"].encode(), self.ta["image_url"].encode()))

    def test_mixed_splices_preserve_metadata_and_original_bytes(self):
        label = text('保留 "role":"user" 及 [括号] 🧭')
        unknown = dict(self.a, caption="keep")
        file = {"type": "input_file", "filename": "notes.txt", "file_data": "abc"}
        old = user(label, text('<image name="Image #1">'), self.a, text("</image>"), file)
        middle = [user(self.b, unknown), tool(1, self.a, label, self.b)] + followups(3)
        latest = [user(self.a), tool(2, self.b)]
        expected = [user(label, file), user(self.tb, unknown), tool(1, self.ta, label, self.tb)]
        out = self.check([old] + middle + latest, expected + followups(3) + latest,
                         full=2, thumbs=3, removed=1)
        self.assertTrue(out.endswith(packed(latest).split(b"[", 1)[1]))

    def test_repeated_image_different_ages_cold_and_warm_workers(self):
        rows = [tool(1, self.a)] + followups(3) + [user(self.a, self.b, self.a)] + followups(3)
        rows += [user(self.a), tool(2, self.b)]
        expected = [dict(tool(1), output="")] + followups(3) + [user(self.ta, self.tb, self.ta)]
        expected += followups(3) + [user(self.a), tool(2, self.b)]
        baseline = None
        for workers in (1, 8):
            self.cfg.parallel = workers
            cs._THUMB_CACHE.clear()
            for _ in range(2):
                out = self.check(rows, expected, full=2, thumbs=3, removed=1)
                if baseline is None:
                    baseline = out
                self.assertEqual(out, baseline)

    def test_thumbnail_that_would_grow_stays_original(self):
        self.cfg.thumb_fmt = "jpeg"
        png = png_bytes(2, 2, noise=0)
        self.assertIsNone(cs.make_thumb(png, self.cfg)[0])
        rows = [user(picture(png))] + followups(4)
        self.check(rows, rows, full=1, thumbs=0, removed=0)

    def aged_webp(self, png, *, may_keep=False):
        body = packed([user(picture(png))] + followups(4))
        out, stats = cs.rewrite_body(body, self.cfg)
        self.assertNotIn("fallback", stats)
        self.assertEqual(stats["img_errors"], 0)
        if may_keep and out == body:
            self.assertEqual(stats["full_kept"], 1)
            return None
        self.assertEqual(stats["thumbs"], 1)
        self.assertLess(len(out), len(body))
        item = json.loads(out)["input"][0]["content"][0]
        result = decode_url(item["image_url"].encode())
        self.assertEqual(result.format, "WEBP")
        return result

    def test_16_bit_png_gradient_retains_midtones(self):
        # Direct conversion from I;16 to RGB clips almost the entire ramp to white.
        row = b"".join(round(65535 * x / 1535).to_bytes(2, "little") for x in range(1536))
        source = Image.frombytes("I;16", (1536, 576), row * 576)
        thumb = self.aged_webp(to_png(source))
        self.assertEqual(thumb.size, (768, 288))
        for x in (32, 192, 384, 576, 736):
            self.assertAlmostEqual(thumb.getpixel((x, 144))[0], 255 * x / 767, delta=6)

    def test_16_bit_png_transparent_value_does_not_become_opaque(self):
        # These adjacent sample values share the same high byte. A tRNS key
        # has to be compared before quantization, or the source kept intact.
        row = b"\x00\x80" * 768 + b"\x01\x80" * 768
        source = Image.frombytes("I;16", (1536, 576), row * 576)
        buf = io.BytesIO()
        source.save(buf, "PNG", transparency=32768)
        thumb = self.aged_webp(buf.getvalue(), may_keep=True)
        if thumb is not None:
            self.assertEqual(thumb.mode, "RGBA")
            self.assertEqual(thumb.getpixel((192, 144))[3], 0)
            self.assertEqual(thumb.getpixel((576, 144))[3], 255)
            self.assertAlmostEqual(thumb.getpixel((576, 144))[0], 128, delta=6)

    def test_long_screenshot_fits_webp_without_distortion(self):
        import random
        # A narrow full-page screenshot fits the width limit already, but its
        # height alone would exceed the codec's maximum dimension.
        w, h = 128, 18000
        subtle = bytes(80 + i % 8 for i in range(256))
        pixels = random.Random(11).randbytes(w * h).translate(subtle)
        thumb = self.aged_webp(to_png(Image.frombytes("L", (w, h), pixels)))
        self.assertLessEqual(thumb.height, 16383)
        self.assertLessEqual(thumb.width, min(768, w))
        self.assertAlmostEqual(thumb.width, thumb.height * w / h, delta=1)

    def test_palette_and_bilevel_fine_lines_are_antialiased(self):
        # At 2:1 reduction a one-pixel black/white pattern should average to
        # gray. Pillow silently forces nearest-neighbor for P and 1 images.
        stripes = Image.frombytes("P", (1536, 900), bytes([0, 1]) * 768 * 900)
        stripes.putpalette([0, 0, 0, 255, 255, 255])
        for source in (stripes, stripes.convert("1", dither=Image.Dither.NONE)):
            with self.subTest(mode=source.mode):
                thumb = self.aged_webp(to_png(source))
                self.assertEqual(thumb.size, (768, 450))
                for x in (64, 384, 700):
                    self.assertAlmostEqual(thumb.getpixel((x, 225))[0], 128, delta=8)
