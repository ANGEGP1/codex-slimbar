#!/usr/bin/env python3
"""Codex SlimBar HTTP addon and shared image policy.

Load codex_slim_ws.py alongside this file for WebSocket requests. The default
recent policy considers the last two image-bearing groups per source. Count
later user messages in this payload to keep, downscale or omit each group.

The transport gates on the incoming payload size, then calls rewrite_body on
plain JSON. Every failed rewrite returns the original payload. The cooperative
deadline is checked between stages, it cannot interrupt an active codec.
"""
from __future__ import annotations

import base64
import concurrent.futures as _futures
import contextvars
import copy
import hashlib
import io
import json
import os
import re
import threading
import time
from collections import OrderedDict

# mitmproxy is optional so the core can be imported/tested offline.
try:  # pragma: no cover
    from mitmproxy import http, ctx  # type: ignore
    HAVE_MITM = True
except Exception:  # pragma: no cover
    http = None  # type: ignore
    ctx = None  # type: ignore
    HAVE_MITM = False

try:
    import zstandard as zstd  # type: ignore
except Exception:  # pragma: no cover
    zstd = None

try:
    from PIL import Image  # type: ignore
except Exception:  # pragma: no cover
    Image = None

_LANCZOS = getattr(getattr(Image, "Resampling", None) or Image, "LANCZOS", None) if Image else None


# --------------------------------------------------------------------------- #
# config
# --------------------------------------------------------------------------- #
def _env(name, default):
    v = os.environ.get(name)
    return default if v is None or v == "" else v


def _integer(name, default, *, minimum=0, maximum=None):
    try:
        value = int(_env(name, default))
    except ValueError:
        return default
    if value < minimum or (maximum is not None and value > maximum):
        return default
    return value


class Cfg:
    def __init__(self):
        self.mode = str(_env("SLIM_MODE", "recent")).strip().lower()
        if self.mode not in {"recent", "thumb", "placeholder", "off"}:
            self.mode = "off"
        self.keep_full = _integer("SLIM_KEEP_FULL", 2)
        # 三档策略：保留 keep_full 张原图 → 再保留 N 张缩略图 → 更老的全部换文字占位。
        # 0 = 关闭（所有非原图都出缩略图，旧行为）。
        self.placeholder_keep = _integer("SLIM_PLACEHOLDER_AFTER", 0)
        # 兼容已安装的配置。正数保护最近两组用户上传，每组张数不限。
        self.keep_turn_max = _integer("SLIM_KEEP_TURN_MAX", 0)
        self.thumb_w = _integer("SLIM_THUMB_W", 768, minimum=1, maximum=8192)
        self.thumb_q = _integer("SLIM_THUMB_Q", 62, minimum=1, maximum=100)
        self.thumb_fmt = str(_env("SLIM_THUMB_FMT", "webp" if self.mode == "recent" else "jpeg")).lower()
        self.min_bytes = _integer("SLIM_MIN_BYTES", 5000000)
        self.hosts = [h.strip().lower() for h in str(_env("SLIM_HOSTS", "chatgpt.com,chat.openai.com")).split(",") if h.strip()]
        self.path_mark = str(_env("SLIM_PATH_MARK", "/backend-api/codex/responses"))
        self.verify = _env("SLIM_VERIFY", "1") != "0"
        self.dry_run = _env("SLIM_DRY_RUN", "0") != "0"
        base = os.path.expanduser("~/.local/state/codex-slim")
        self.log_path = str(_env("SLIM_LOG", os.path.join(base, "logs", "events.jsonl")))
        self.pause_file = str(_env("SLIM_PAUSE_FILE", os.path.join(base, "PAUSE")))
        self.activity_path = os.environ.get("SLIM_ACTIVITY_FILE")

        # -- perf knobs ---------------------------------------------------- #
        # PNG decode / resize / WebP encode all release the GIL, so N workers
        # buy close to N x. base64 and the JPEG encoder hold it.
        par = _integer("SLIM_PARALLEL", 0, maximum=32)
        self.parallel = par if par > 0 else min(8, os.cpu_count() or 4)
        # Cooperative budget for one rewrite, including content decoding and encoding.
        self.budget_ms = _integer("SLIM_BUDGET_MS", 3000)
        self.budget_mode = str(_env("SLIM_BUDGET_MODE", "abort")).lower()
        self.cache_items = _integer("SLIM_CACHE_ITEMS", 500)
        self.cache_bytes = _integer("SLIM_CACHE_BYTES", 200 << 20)
        # libwebp effort 0..6. Default 4 = what the shipped version already uses;
        # 2 buys ~45% encode time for ~3% more bytes and is opt-in only, because
        # it changes the thumbnail bytes.
        self.webp_method = _integer("SLIM_WEBP_METHOD", 4, maximum=6)
        # box pre-reduce before the LANCZOS pass: same target size, same filter
        # family, ~2.3x cheaper at 2704 -> 768 — but it *does* change pixels, so
        # it stays off by default. With every knob at its default the output is
        # byte-identical to the version that is running in production.
        self.fast_resize = _env("SLIM_FAST_RESIZE", "0") == "1"
        # JPEG/WebP sources: let the decoder downscale before materialising pixels.
        self.draft = _env("SLIM_DRAFT", "0") == "1"


# --------------------------------------------------------------------------- #
# failure vocabulary
# --------------------------------------------------------------------------- #
# Machine-readable `reason` values for {"event":"fallback"}. `_VIA` maps them
# back onto the historical event names so old grep recipes keep working.
F_REWRITE = "rewrite-error"
F_DECODE = "decode-error"
F_ENCODE = "encode-error"
F_EMPTY = "verify-empty"
F_STRUCTURE = "verify-structure"
F_IMAGE_COUNT = "verify-image-count"
F_VERIFY = "verify-json-invalid"
F_UNEXPECTED = "unexpected-error"
F_BUDGET = "budget-timeout"

_VIA = {
    F_DECODE: "decode-fail",
    F_ENCODE: "encode-fail",
    F_EMPTY: "verify-fail",
    F_STRUCTURE: "verify-fail",
    F_IMAGE_COUNT: "verify-fail",
    F_VERIFY: "verify-fail",
    F_REWRITE: "rewrite-fail",
    F_UNEXPECTED: "rewrite-fail",
    F_BUDGET: "budget-abort",
}

# keys that must never leak into a fallback record: `wire_before`/`wire_after`
# are what stats.sh aggregates request volume on, and a fallback is not a rewrite.
_FALLBACK_DROP = frozenset(("fallback", "fallback_detail", "event",
                            "wire_before", "wire_after", "wire_ratio"))


class SlimFallback(Exception):
    """Internal only: this rewrite cannot be trusted -> send the original body."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


def fallback_record(stats: dict | None, **extra) -> dict:
    """Build the log record for a passthrough decision. Single source of truth
    for both the HTTP and the WebSocket addon.

    Carries every diagnostic field of `stats` (images/thumbs/bytes_*/host/path
    ...) plus reason/via. Never include exception strings or `wire_before`.
    """
    st = dict(stats or {})
    reason = st.get("fallback") or F_REWRITE
    rec = {
        "event": "fallback",
        "reason": reason,
        "via": _VIA.get(reason, "rewrite-fail"),
    }
    for k, v in st.items():
        if k in _FALLBACK_DROP or v is None:
            continue
        rec[k] = v
    rec.update(extra)
    # keep "t" first so line-oriented tools find the timestamp early
    t = rec.pop("t", None)
    if t is None:
        t = time.time()
    return dict({"t": t}, **rec)


# --------------------------------------------------------------------------- #
# compression helpers
# --------------------------------------------------------------------------- #
MAX_BODY_BYTES = 128 << 20
# These bound the JSON parser's working set, independently of the wire limit.
# Legitimate large requests are predominantly base64, which need not be parsed.
MAX_STRUCTURE_BYTES = 16 << 20
MAX_IMAGE_PARTS = 4096


class BodyTooLarge(ValueError):
    """Resource guard, not a proxy failure that a restart could repair."""


def decode_body(raw: bytes, enc: str) -> bytes:
    """Bound object size even when the declared compressed size is tiny."""
    limit = MAX_BODY_BYTES
    enc = (enc or "").strip().lower()
    if len(raw) > limit:
        raise BodyTooLarge("oversized input")
    if enc in ("", "identity"):
        return raw
    if enc in ("zstd", "zstd/"):
        # max_output_size alone does not limit frames with a known size.
        if zstd is None:
            raise ValueError("zstd unavailable")
        size = zstd.frame_content_size(raw)
        if size > limit or zstd.get_frame_parameters(raw).window_size > limit:
            raise BodyTooLarge("oversized zstd frame")
        decoder = zstd.ZstdDecompressor(max_window_size=limit)
        if size >= 0:
            decoded = decoder.decompress(raw, max_output_size=limit, allow_extra_data=False)
        else:
            # For unknown-size frames the one-shot decoder can silently ignore
            # a suffix even with allow_extra_data=False. Check exact consumption.
            # Feed small chunks so a highly compressed frame can't allocate its
            # entire output before the size guard runs.
            stream = decoder.decompressobj()
            dest = io.BytesIO()
            for pos in range(0, len(raw), 512):
                if stream.eof:
                    raise ValueError("trailing zstd data")
                chunk = stream.decompress(raw[pos:pos+512])
                if dest.tell() + len(chunk) > limit:
                    raise BodyTooLarge("oversized zstd stream")
                dest.write(chunk)
            if not stream.eof or stream.unused_data:
                raise ValueError("incomplete or concatenated zstd stream")
            decoded = dest.getvalue()
    elif enc in ("gzip", "x-gzip", "deflate"):
        import zlib
        codec = zlib.decompressobj(15 if enc == "deflate" else 31)
        decoded = codec.decompress(raw, limit + 1)
        if len(decoded) > limit:
            raise BodyTooLarge("oversized compressed stream")
        if not codec.eof or codec.unused_data:
            raise ValueError("incomplete or concatenated compressed stream")
    else:
        raise ValueError("unsupported content encoding")
    if len(decoded) > limit:
        raise BodyTooLarge("oversized output")
    return decoded


def encode_body(data: bytes, enc: str) -> bytes:
    enc = (enc or "").strip().lower()
    if enc in ("zstd", "zstd/"):
        return zstd.ZstdCompressor(level=3).compress(data)
    if enc == "gzip" or enc == "x-gzip":
        import gzip
        return gzip.compress(data, 6, mtime=0)
    if enc == "deflate":
        import zlib
        return zlib.compress(data, 6)
    return data


# --------------------------------------------------------------------------- #
# image rewriting
# --------------------------------------------------------------------------- #
# Only plain, leaf image parts are eligible. Inspect their small JSON shell
# instead of inferring their type from any object containing an image_url.
IMG_OBJ_RE = re.compile(
    rb'\{[^{}]*?"image_url"\s*:\s*"data:image/[A-Za-z0-9.+-]+;base64,(?P<data>[A-Za-z0-9+/=]++)"[^{}]*?\}'
)


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise SlimFallback(F_STRUCTURE, "duplicate JSON key")
    return obj


def _image_matches(body):
    for match in IMG_OBJ_RE.finditer(body):
        start, end = match.span("data")
        # Avoid copying an unrelated large field in a non-image object.
        if start - match.start() + match.end() - end > 4096:
            continue
        shell = body[match.start():start] + body[end:match.end()]
        part = json.loads(shell, object_pairs_hook=_unique_object)
        if (isinstance(part, dict) and part.get("type") in ("input_image", "image_url")
                and part.keys() <= {"type", "detail", "image_url"}
                and part.get("detail") in (None, "auto", "low", "high", "original")
                and isinstance(part.get("image_url"), str)
                and part["image_url"].startswith("data:image/")):
            yield match


def _image_parts(body):
    parts = []
    for match in _image_matches(body):
        if len(parts) >= MAX_IMAGE_PARTS:
            raise BodyTooLarge("too many image parts")
        parts.append(match)
    return parts


DATA_URL_RE = re.compile(rb'"data:image/([A-Za-z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)"')
DETAIL_RE = re.compile(rb'"detail"\s*:\s*"([A-Za-z]+)"')

# fast memchr-based invariant check (``'"data:image/'`` only ever appears as a
# quoted data URI, so counting raw occurrences cannot over- or under-count)
_DATA_URL_MARK = b'"data:image/'

_THUMB_LOCK = threading.Lock()
_THUMB_CACHE_MAX = 1024            # entry cap; tests monkeypatch this
_THUMB_CACHE_BYTES = 200 << 20     # byte cap (200 MB)
_THUMB_DIGEST_SIZE = 16


class ThumbCache(OrderedDict):
    """dict-compatible LRU cache; `len()` and `.clear()` behave like the old dict.

    The old implementation dropped the *entire* cache the moment it passed
    `_THUMB_CACHE_MAX` entries ("if len > MAX: clear()"). A 60-image request
    fills that in ~17 turns, so a long session periodically lost every cached
    thumbnail and the next turn paid full cold cost again for the whole re-sent
    history -- that is the 2247 ms / 389 ms sawtooth.

    Evicting least-recently-used entries instead keeps the working set (the last
    few turns of screenshots) hot forever. `self.nbytes` bounds RSS, which the
    entry count alone cannot: 500 x 768px WebP ~= 11 MB, but a JPEG-heavy body
    holds far more per entry.

    Both caps are read from the module globals on every insert, so
    `_THUMB_CACHE_MAX` stays monkeypatchable exactly like before.
    """

    __slots__ = ("nbytes", "_sizes", "hits", "misses", "evicted")

    def __init__(self):
        super().__init__()
        self.nbytes = 0
        self._sizes: dict = {}
        self.hits = 0
        self.misses = 0
        self.evicted = 0

    def clear(self) -> None:
        with _THUMB_LOCK:
            super().clear()
            self._sizes.clear()
            self.nbytes = 0

    def get(self, key, default=None):
        with _THUMB_LOCK:
            v = super().get(key, _THUMB_MISS)
            if v is _THUMB_MISS:
                self.misses += 1
                return default
            self.move_to_end(key)
            self.hits += 1
            return v

    def put(self, key, value, nbytes: int = 0) -> None:
        with _THUMB_LOCK:
            if super().__contains__(key):
                self.move_to_end(key)
                return
            super().__setitem__(key, value)
            nbytes = max(0, int(nbytes))
            self._sizes[key] = nbytes
            self.nbytes += nbytes
            max_items = int(_THUMB_CACHE_MAX)
            max_bytes = int(_THUMB_CACHE_BYTES)
            while len(self) > max_items or (max_bytes and self.nbytes > max_bytes):
                if not len(self):
                    break
                k, _ = self.popitem(last=False)
                self.nbytes -= self._sizes.pop(k, 0)
                self.evicted += 1

    def stats(self) -> dict:
        with _THUMB_LOCK:
            return {"items": len(self), "hits": self.hits, "misses": self.misses,
                    "evicted": self.evicted, "mb": round(self.nbytes / 1e6, 1)}


_THUMB_MISS = object()
_THUMB_CACHE = ThumbCache()


def configure_cache(cfg) -> "ThumbCache":
    """Apply Cfg cache caps to the process-wide cache (addon construction only;
    deliberately NOT called from make_thumb, so tests can monkeypatch the caps)."""
    global _THUMB_CACHE_MAX, _THUMB_CACHE_BYTES
    items = max(1, int(getattr(cfg, "cache_items", _THUMB_CACHE_MAX) or _THUMB_CACHE_MAX))
    nbytes = max(0, int(getattr(cfg, "cache_bytes", _THUMB_CACHE_BYTES) or 0))
    if items != _THUMB_CACHE_MAX or nbytes != _THUMB_CACHE_BYTES:
        _THUMB_CACHE_MAX = items
        _THUMB_CACHE_BYTES = nbytes
        with _THUMB_LOCK:
            while len(_THUMB_CACHE) > items:
                k, _ = _THUMB_CACHE.popitem(last=False)
                _THUMB_CACHE.nbytes -= _THUMB_CACHE._sizes.pop(k, 0)
                _THUMB_CACHE.evicted += 1
    return _THUMB_CACHE

JPEG_KW = dict(optimize=True, subsampling=1)


def _b64_len(n: int) -> int:
    return 4 * ((n + 2) // 3)


def _thumb_key(img_bytes: bytes, w: int, q: int, fmt: str) -> bytes:
    """Cache key for the thumbnail of `img_bytes` at this exact settings tuple.

    The image part MUST be a cryptographic digest, not `hash()`: CPython salts
    bytes hashes per process (PYTHONHASHSEED) and truncates them to 64 bits, so
    a `(len, hash(...))` key can hand one screenshot another screenshot's
    thumbnail inside a long-lived proxy process. blake2b-128 is stable across
    processes and has no realistic collision risk at this scale.
    """
    h = hashlib.blake2b(img_bytes, digest_size=_THUMB_DIGEST_SIZE).digest()
    return b"%d|%d|%d|%s|" % (len(img_bytes), int(w), int(q), str(fmt).encode()) + h


def _cache_get(key: bytes):
    return _THUMB_CACHE.get(key)


def _cache_put(key: bytes, value, nbytes: int = 0) -> None:
    _THUMB_CACHE.put(key, value, nbytes)


def make_thumb(img_bytes: bytes, cfg: Cfg) -> tuple[bytes, tuple]:
    """Deterministic downscale -> base64 JPEG/WebP data URL bytes.

    Returns (None, original_dims) when the thumbnail would not be smaller.
    Raises on undecodable input — callers decide whether that is fatal (it is
    not: rewrite_body keeps the original object for that image).
    """
    if Image is None:
        raise RuntimeError("Pillow (PIL) is not available")
    fmt = str(getattr(cfg, "thumb_fmt", "jpeg") or "jpeg").lower()
    tw = int(cfg.thumb_w)
    tq = int(cfg.thumb_q)
    wmethod = max(0, min(6, int(getattr(cfg, "webp_method", 4))))
    draft = bool(getattr(cfg, "draft", False))
    fast_resize = bool(getattr(cfg, "fast_resize", False))
    recent = cfg.mode == "recent"
    key = bytes((recent, draft, fast_resize, wmethod)) + _thumb_key(img_bytes, tw, tq, fmt)
    hit = _cache_get(key)
    if hit is not None:
        return hit

    formats = ("PNG", "JPEG", "WEBP", "GIF") if recent else None
    im = Image.open(io.BytesIO(img_bytes), formats=formats)
    if recent and (im.width * im.height > 32_000_000 or getattr(im, "is_animated", False)):
        # Avoid oversized decode buffers and never silently discard animation frames.
        return None, im.size
    # `w, h` is the *source* geometry and is what `dims` reports; every later
    # step is derived from it so a draft-downscaled decode cannot change the
    # output size (the edge-case contract: never upscale, exact target dims).
    w, h = im.size
    oriented = recent and im.getexif().get(274, 1) != 1
    if draft and not oriented and w > tw and im.format in ("JPEG", "MPO", "WEBP"):
        try:
            im.draft("RGB", (tw, max(1, round(h * tw / w))))
        except Exception:
            pass
    im.load()
    if oriented:
        # Phone photos can store orientation in EXIF. Apply it before we
        # discard metadata, otherwise the thumbnail can be sideways.
        from PIL import ImageOps
        im = ImageOps.exif_transpose(im)
        w, h = im.size
    alpha = recent and ("A" in im.getbands() or "transparency" in im.info)
    if recent and (im.mode.startswith("I;16") or im.mode == "I"):
        if alpha:
            # Quantization can make transparent and visible samples identical.
            return None, (w, h)
        # Converting 16-bit grayscale directly to RGB clips values above 255.
        im = im.point(lambda v: v * (1 / 257) + 0.5).convert("L")
    elif recent and not alpha and im.mode in ("1", "P"):
        # Pillow otherwise forces nearest-neighbor and can erase thin lines.
        im = im.convert("L" if im.mode == "1" else "RGB")
    if alpha:
        # Keep hidden pixels hidden. WebP supports alpha, JPEG needs a matte.
        im = im.convert("RGBA")
        if fmt != "webp":
            canvas = Image.new("RGB", im.size, "white")
            canvas.paste(im, mask=im.getchannel("A"))
            im = canvas
    tw = min(tw, w)
    th = max(1, round(h * tw / w))
    if recent and fmt == "webp" and th > 16_383:
        # A scrolling capture can exceed WebP's dimension limit even if narrow.
        th = 16_383
        tw = max(1, round(w * th / h))
    if (tw, th) != (w, h):
        if fast_resize:
            f = w // tw
            # box pre-reduce must never collapse a dimension (4000x1 would give
            # height 0), so bail out to the plain resize for thin images.
            if f >= 2 and h // f >= 1:
                try:
                    im = im.reduce(f)
                except Exception:
                    pass
        im = im.resize((tw, th), _LANCZOS)
    out = io.BytesIO()
    if fmt == "webp":
        # method is pinned from cfg (never from thread count / timing), so the
        # same image always yields the same bytes.
        (im if alpha else im.convert("RGB")).save(out, "WEBP", quality=tq, method=wmethod)
        mime = "webp"
    else:
        im.convert("RGB").save(out, "JPEG", quality=tq, **JPEG_KW)
        mime = "jpeg"
    data = out.getvalue()

    # never make an image bigger than it already was
    if len(data) >= len(img_bytes):
        res = (None, (w, h))
        # cache the "not worth shrinking" verdict too, and charge it the size of
        # the decision so the byte cap accounts for it
        _cache_put(key, res, 64 + len(img_bytes))
        return res

    url = b"data:image/" + mime.encode() + b";base64," + base64.b64encode(data)
    res = (url, (w, h))
    _cache_put(key, res, len(url) + 128)
    return res


# --------------------------------------------------------------------------- #
# hard budget + parallel thumbnails
# --------------------------------------------------------------------------- #
class Deadline:
    """Wall-clock budget for one rewrite (SLIM_BUDGET_MS).

    Workers poll `expired()` between images, so a blown budget also stops the
    CPU burn on images nobody waits for any more. `budget_ms <= 0` disables it.
    """

    __slots__ = ("t_end", "abort", "budget_ms")

    def __init__(self, budget_ms: int, t0: float | None = None):
        self.budget_ms = int(budget_ms or 0)
        now = time.monotonic() if t0 is None else t0
        self.t_end = None if self.budget_ms <= 0 else now + self.budget_ms / 1000.0
        self.abort = False

    def expired(self) -> bool:
        if self.abort:
            return True
        return self.t_end is not None and time.monotonic() > self.t_end

    def remaining(self):
        if self.t_end is None:
            return None
        return max(0.0, self.t_end - time.monotonic())


# The addon stamps one deadline for the whole hook (decode + rewrite + encode)
# without changing rewrite_body's public 2-argument signature.
_CURRENT_DEADLINE: contextvars.ContextVar = contextvars.ContextVar(
    "slim_deadline", default=None)


def _stage_deadline(cfg: Cfg) -> Deadline:
    dl = _CURRENT_DEADLINE.get()
    if dl is not None:
        return dl
    return Deadline(getattr(cfg, "budget_ms", 0) or 0)


_POOLS: dict = {}
_POOL_LOCK = threading.Lock()


def _get_pool(n: int):
    """Shared pool per width; threads are reused across requests."""
    n = max(1, int(n))
    with _POOL_LOCK:
        ex = _POOLS.get(n)
        if ex is None:
            ex = _futures.ThreadPoolExecutor(max_workers=n,
                                             thread_name_prefix="slim-thumb-%d" % n)
            _POOLS[n] = ex
        return ex


def _thumb_one(obj: bytes | memoryview, cfg: Cfg, dl: Deadline, old: bool = False):
    """One unit of parallel work: input_image object in, replacement object out.

    Everything image-specific goes through `make_thumb` (module global, so tests
    can monkeypatch it and every edge-case rule — never upscale, never inflate,
    non-RGB modes, corrupt input — is inherited unchanged).

    Returns (replacement_or_placeholder_metadata_or_None, reason, error_detail).
    """
    if dl.expired():
        return None, "deadline", ""
    du = DATA_URL_RE.search(obj)
    if not du:
        return None, "no-data-url", ""
    try:
        img_bytes = base64.b64decode(du.group(2), validate=cfg.mode == "recent")
    except Exception as e:
        return None, "bad-b64", "b64: %s" % type(e).__name__

    if cfg.mode == "placeholder" or old:
        # Hash the decoded image, never a message number or a mutable file path.
        # The local reader can reproduce this without any proxy-side storage.
        ref = hashlib.sha256(img_bytes).hexdigest()[:16]
        return (len(img_bytes), _dims(img_bytes), ref), "placeholder", ""

    if dl.expired():
        return None, "deadline", ""
    try:
        url, dims = make_thumb(img_bytes, cfg)
    except Exception as e:
        return None, "decode-fail", ("%s: %s" % (type(e).__name__, e))[:120]
    if url is None:
        return None, "kept-bigger", ""

    if cfg.mode == "recent":
        # Preserve the exact image shell (including type, detail and spacing).
        if len(url) >= du.end() - du.start() - 2:
            return None, "kept-bigger", ""
        return b"".join((obj[:du.start()+1], url, obj[du.end()-1:])), "thumb", ""

    dm = DETAIL_RE.search(obj)
    parts = [b'{"type":"input_image","image_url":"', url, b'"']
    if dm:
        # the pixels are now a thumbnail; asking for "original" detail is pointless
        parts.append(b',"detail":"high"')
    parts.append(b"}")
    return b"".join(parts), "thumb", ""


def _thumb_workers(cfg: Cfg) -> int:
    workers = max(1, int(getattr(cfg, "parallel", 1) or 1))
    # A retained group can have many full-size phone photos. Limit simultaneous
    # decode buffers without limiting the number of pictures in the group.
    return min(workers, 4) if cfg.mode == "recent" else workers


def _run_thumbs(targets: list, cfg: Cfg, dl: Deadline):
    """Rewrite every target image, in parallel when configured.

    Returns (results, reasons, errors) as parallel lists. Raises SlimFallback
    when the budget blows and SLIM_BUDGET_MODE is "abort" (the default): the
    whole rewrite is then dropped and the caller ships the original body.
    """
    n = len(targets)
    results: list = [None] * n
    reasons: list = ["deadline"] * n
    errors: list = [""] * n
    workers = _thumb_workers(cfg)
    # targets 从旧到新；最新的 ph_keep 张仍出缩略图，更老的换占位
    ph_keep = max(0, int(getattr(cfg, "placeholder_keep", 0) or 0))
    ph_before = (n - ph_keep) if cfg.mode == "thumb" and 0 < ph_keep < n else 0
    abort_mode = str(getattr(cfg, "budget_mode", "abort") or "abort").lower() != "partial"

    if workers > 1 and n > 1:
        pool = _get_pool(workers)
        futs = []
        index = {}
        for i, obj in enumerate(targets):
            f = pool.submit(_thumb_one, obj, cfg, dl, i < ph_before)
            futs.append(f)
            index[id(f)] = i
        _done, pending = _futures.wait(futs, timeout=dl.remaining())
        if pending:
            dl.abort = True            # queued/running workers bail out fast
            for f in pending:
                f.cancel()
        for f in futs:
            if not f.done() or f.cancelled():
                continue
            results[index[id(f)]], reasons[index[id(f)]], errors[index[id(f)]] =                 f.result(timeout=0)
        if pending and abort_mode:
            done_n = sum(1 for r in results if r is not None)
            raise SlimFallback(
                F_BUDGET,
                "budget %dms exceeded with %d/%d thumbnails done"
                % (dl.budget_ms, done_n, n))
        return results, reasons, errors

    for i, obj in enumerate(targets):
        if dl.expired() and abort_mode:
            raise SlimFallback(
                F_BUDGET,
                "budget %dms exceeded with %d/%d thumbnails done" % (dl.budget_ms, i, n))
        results[i], reasons[i], errors[i] = _thumb_one(obj, cfg, dl, i < ph_before)
    return results, reasons, errors


def _placeholder(old_bytes: int, dims, ref: str, label: str, first: bool) -> bytes:
    # Only fixed labels, positions, size and a content ID go on the wire.
    # Adjacent text is already in place. Do not copy captions, paths or arguments.
    size = f"{dims[0]}×{dims[1]} " if dims else ""
    note = (f"[screenshot omitted by local bandwidth proxy | {label} | "
            f"{size}{old_bytes // 1024} KB | ID={ref}]")
    if first:
        note += (" 本会话图片索引 bin/slim-image，子命令 list、"
                 "preview ID...（候选图）、get ID（原图）。图片路径可供 view_image 查看。")
    return json.dumps({"type": "input_text", "text": note}, separators=(",", ":"),
                      ensure_ascii=False).encode()


def _count_image_urls(buf: bytes) -> int:
    return buf.count(_DATA_URL_MARK)


def _verify_output(old: bytes, new: bytes, stats: dict, cfg: Cfg) -> None:
    """Cheap structural invariants + (optional) full JSON parse.

    Raises SlimFallback — the caller then ships `old` untouched. Nothing here
    may raise anything else.
    """
    if not new:
        raise SlimFallback(F_EMPTY, "rewritten body is empty")
    if not re.match(rb"\s*\{", new):
        raise SlimFallback(F_STRUCTURE, "rewritten body does not start with '{'")
    last = new.rfind(b"}")
    if last < 0 or not re.compile(rb"[ \t\r\n]*").fullmatch(new, last + 1):
        raise SlimFallback(F_STRUCTURE, "rewritten body does not end with '}'")

    before = _count_image_urls(old)
    got = _count_image_urls(new)
    expected = before - int(stats.get("placeholders") or 0) - int(stats.get("removed") or 0)
    if got != expected:
        raise SlimFallback(
            F_IMAGE_COUNT,
            f"image data-urls {before} -> {got}, expected {expected}",
        )

    if cfg.verify:
        try:
            if cfg.mode == "recent":
                # Validate the actual outgoing bytes. Image shells are parsed
                # individually and the data spans only contain base64 characters.
                # A full loads() can otherwise widen all retained pixels to four
                # bytes per character for a single emoji in the conversation.
                _indexed_messages(new, _image_parts(new))
            else:
                json.loads(new)
        except BodyTooLarge:
            raise
        except Exception as e:
            raise SlimFallback(F_VERIFY, f"{type(e).__name__}: {e}") from None
        stats["json_ok"] = True


def _indexed_messages(body: bytes, matches: list, *, legacy=False) -> tuple[list, dict]:
    """Find each image's position without retaining another copy of the pixels.

    Parse only a small copy of the message structure. Strip image data first
    so a 30 MB request does not need a second full JSON decode. Never serialize
    this copy back to the wire. Position, not image bytes, identifies an upload.
    """
    marker = b'{"image_url":"data:image/"}'
    shape_size = len(body) - sum(m.end() - m.start() - len(marker) for m in matches)
    if shape_size > MAX_STRUCTURE_BYTES:
        raise BodyTooLarge("oversized message structure")
    view = memoryview(body)
    parts = []
    pos = 0
    for m in matches:
        parts.extend((view[pos:m.start()], marker))
        pos = m.end()
    parts.append(view[pos:])

    # The matched objects are leaves, so hook order equals their wire order.
    # Only the temporary objects we numbered can be selected by a message.
    indices = {}

    def number_images(pairs):
        obj = _unique_object(pairs)
        if obj.get("image_url") == "data:image/":
            indices[id(obj)] = len(indices)
        return obj

    doc = json.loads(b"".join(parts), object_pairs_hook=number_images)
    if len(indices) != len(matches) or not isinstance(doc, dict):
        raise SlimFallback(F_STRUCTURE, "ambiguous image positions")
    if legacy:
        if isinstance(doc.get("response"), dict) and "input" not in doc:
            doc = doc["response"]
        messages = doc.get("input", doc.get("messages", []))
        return (messages if isinstance(messages, list) else []), indices
    # Avoid editing unrelated events on the same socket, or guessing between
    # conflicting direct/nested message lists.
    if "type" in doc and doc["type"] not in ("response.create", "response.append"):
        return [], indices
    nested = doc.get("response")
    containers = [doc] + ([nested] if isinstance(nested, dict) else [])
    candidates = [obj[key] for obj in containers for key in ("input", "messages") if key in obj]
    messages = candidates[0] if len(candidates) == 1 else []
    if not isinstance(messages, list):
        messages = []
    return messages, indices


def _image_span(body: bytes, match, items: list, slot: int) -> tuple[int, int]:
    """Include only a paired, standalone Codex <image ...> / </image> wrapper."""
    start, end = match.span()
    if 0 < slot < len(items) - 1:
        left, right = items[slot - 1], items[slot + 1]
        if (isinstance(left, dict) and isinstance(right, dict)
                and left.get("type") == right.get("type") == "input_text"
                and left.keys() == right.keys() == {"type", "text"}
                and isinstance(left.get("text"), str)
                and re.fullmatch(r'<image(?: name="[^"<>]*"(?: path="[^"<>]*")?)?>',
                                 left["text"].strip())
                and str(right.get("text", "")).strip() == "</image>"):
            # Confirm both physical objects against the parsed neighbours. Never
            # remove user prose or rely on a filename as the array boundary.
            # A filename may contain braces. Search backwards for the start
            # of a JSON object, then confirm its parsed content.
            a = body.rfind(b"{", max(0, start - 16384), start)
            b = body.find(b"}", end, end + 1024)
            for _ in range(16):
                if a < 0 or b < 0:
                    break
                try:
                    before = body[a:start].rstrip()
                    after = body[end:b+1].lstrip()
                    if (before.endswith(b",") and after.startswith(b",")
                            and json.loads(before[:-1]) == left and json.loads(after[1:]) == right):
                        return a, b + 1
                except ValueError:
                    pass
                a = body.rfind(b"{", max(0, start - 16384), a)
    return start, end


def _omit_ranges(body: bytes, ranges: list, replacements=()) -> bytes:
    """Splice image replacements and remove runs of siblings in one pass."""
    runs = []
    separator = re.compile(rb"\s*,\s*")
    for a, b in sorted(ranges):
        if runs and separator.fullmatch(body, runs[-1][1], a):
            runs[-1] = (runs[-1][0], b)
        else:
            runs.append((a, b))
    edits = list(replacements)
    for a, b in runs:
        while a > 0 and body[a-1] in b" \r\n\t":
            a -= 1
        while b < len(body) and body[b] in b" \r\n\t":
            b += 1
        left, right = body[a-1:a], body[b:b+1]
        if left == b"[" and right == b"]":
            # Preserve the message and call_id. String-typed tool output and
            # message content can be empty, with no synthetic input_text items.
            edits.append((a-1, b+1, b'""'))
        elif left == b"[" and right == b",":
            edits.append((a, b+1, b""))
        elif left == b"," and right in (b",", b"]"):
            edits.append((a-1, b, b""))
        else:
            raise SlimFallback(F_STRUCTURE, "unexpected image array boundaries")
    # Slices share the original buffer until the final join.
    view = memoryview(body)
    out = []
    cursor = 0
    for a, b, replacement in sorted(edits):
        if a < cursor:
            raise SlimFallback(F_STRUCTURE, "overlapping image edits")
        out.extend((view[cursor:a], replacement))
        cursor = b
    out.append(view[cursor:])
    return b"".join(out)


def _recent_plan(body: bytes, matches: list) -> tuple[list, list]:
    """Count subsequent user messages, never tool calls or proxy invocations."""
    messages, indices = _indexed_messages(body, matches)
    groups = {"user": 0, "tool": 0}
    later_users = 0
    ranges, targets = [], []
    for msg in reversed(messages):
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role in ("user", "tool") and msg.get("type", "message") == "message":
            items = msg.get("content")
        elif role is None and msg.get("type") in ("function_call_output", "custom_tool_call_output"):
            items = msg.get("output")
        else:
            continue
        age = later_users
        if role == "user":
            # A text-only follow-up can be a string or an array of parts.
            if isinstance(items, (str, list)):
                later_users += 1
        if not isinstance(items, list):
            continue
        group = [(indices[id(item)], pos) for pos, item in enumerate(items)
                 if id(item) in indices]
        if not group:
            continue
        source = "user" if role == "user" else "tool"
        groups[source] += 1
        if groups[source] > 2 or age > 6:
            ranges.extend(_image_span(body, matches[idx], items, pos) for idx, pos in group)
        elif age > 3:
            targets.extend(idx for idx, _ in group)
    return ranges, sorted(targets)


def _image_layout(body: bytes, matches: list, keep_tools: int) -> tuple[set[int], dict]:
    """Legacy thumbnail and placeholder modes."""
    messages, indices = _indexed_messages(body, matches, legacy=True)
    uploads = []
    tools = []
    labels = {}
    tool_groups = 0
    tool_names = {}
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        call_id = msg.get("call_id")
        if msg.get("type") in ("function_call", "custom_tool_call") and isinstance(call_id, str):
            name = str(msg.get("name") or "").lower()
            if name.endswith("view_image"):
                tool_names[call_id] = "查看图片"
            elif "cua_repl" in name or "browser" in name:
                tool_names[call_id] = "界面工具"
            continue
        role = msg.get("role")
        if role in ("user", "tool"):
            content = msg.get("content")
        elif "output" in msg:
            # Responses tool results use output instead of a role/content pair.
            content = msg["output"]
        else:
            continue
        items = content if isinstance(content, list) else (content,)
        group = [indices[id(item)] for item in items if id(item) in indices]
        if not group:
            continue
        if role == "user":
            uploads.append(group)
            source = f"用户上传{len(uploads)}"
        else:
            tools.extend(group)
            tool_groups += 1
            kind = tool_names.get(call_id, "工具") if isinstance(call_id, str) else "工具"
            source = f"{kind}{tool_groups}"
        for ordinal, index in enumerate(group, 1):
            labels[index] = f"{source} 第{ordinal}/{len(group)}张"

    if not uploads and not tools:
        # Unknown request shape: preserve the original count-based policy.
        return set(range(max(0, len(matches) - keep_tools), len(matches))), labels
    protected = {i for group in uploads[-2:] for i in group}
    if keep_tools:
        protected.update(tools[-keep_tools:])
    return protected, labels


def _rewrite_inner(body: bytes, cfg: Cfg, stats: dict) -> bytes:
    t0 = time.perf_counter()
    hits0 = _THUMB_CACHE.hits
    misses0 = _THUMB_CACHE.misses
    matches = _image_parts(body)
    t_scan = time.perf_counter() - t0
    stats["images"] = len(matches)
    if not matches:
        stats["skipped"] = "no-input-image"
        return body

    n = len(matches)
    keep = max(0, cfg.keep_full)
    labels = {}
    ranges = []
    if cfg.mode == "recent":
        ranges, target_ids = _recent_plan(body, matches)
        stats["removed"] = len(ranges)
    elif getattr(cfg, "keep_turn_max", 0) > 0:
        protected, labels = _image_layout(body, matches, keep)
        # All remaining images share the same thumbnail window in wire order.
        target_ids = [i for i in range(n) if i not in protected]
    else:
        target_ids = list(range(max(0, n - keep)))
    if not target_ids:
        stats["full_kept"] = n - len(ranges)
        if not ranges:
            stats["skipped"] = "all-images-recent"
            return body
        new = _omit_ranges(body, ranges)
        _verify_output(body, new, stats, cfg)
        return new

    # Thumbnails first (parallel), then a single ordered pass over the body so
    # every non-image byte is preserved exactly as before.
    dl = _stage_deadline(cfg)
    view = memoryview(body)
    targets = [view[matches[i].start():matches[i].end()] for i in target_ids]
    t_thumbs = time.perf_counter()
    try:
        results, reasons, errors = _run_thumbs(targets, cfg, dl)
    finally:
        t_thumbs = time.perf_counter() - t_thumbs
        stats["prof"] = {
            "workers": _thumb_workers(cfg),
            "scan_ms": round(t_scan * 1000.0, 1),
            "thumbs_ms": round(t_thumbs * 1000.0, 1),
            "cache_hits": _THUMB_CACHE.hits - hits0,
            "cache_misses": _THUMB_CACHE.misses - misses0,
            "cache_items": len(_THUMB_CACHE),
            "budget_ms": dl.budget_ms,
        }

    # Splice only the rewritten positions. Every protected image and all
    # intervening bytes come directly from the original request.
    stats["full_kept"] = n - len(target_ids) - len(ranges)
    replacements = []
    for i, match_id in enumerate(target_ids):
        repl = results[i]
        if repl is None:
            why = reasons[i]
            if why in ("bad-b64", "decode-fail"):
                # one bad image must never cost the whole turn: keep it as-is
                stats["img_errors"] += 1
                stats.setdefault("img_error", why)
            stats["full_kept"] += 1
            continue

        m = matches[match_id]
        if reasons[i] == "placeholder":
            label = labels.get(match_id, f"图片{match_id + 1}")
            repl = _placeholder(*repl, label, stats["placeholders"] == 0)
            stats["placeholders"] += 1
        else:
            stats["thumbs"] += 1
        replacements.append((m.start(), m.end(), repl))

    if not ranges and not replacements and cfg.mode == "recent":
        stats["skipped"] = "no-smaller-thumbnail"
        return body
    new = _omit_ranges(body, ranges, replacements)
    _verify_output(body, new, stats, cfg)
    return new


def rewrite_body(body: bytes, cfg: Cfg) -> tuple[bytes, dict]:
    """Pure function: JSON request body in, rewritten body out.

    Never raises for any input. On any doubt it returns the *original* body
    and records why in stats["fallback"] / stats["fallback_detail"] — callers
    must treat that as "pass through, do not touch the flow".
    """
    t0 = time.monotonic()
    stats = {
        "images": 0,
        "full_kept": 0,
        "thumbs": 0,
        "placeholders": 0,
        "img_errors": 0,
        "bytes_before": len(body),
        "bytes_after": len(body),
        "skipped": None,
    }
    try:
        if cfg.mode not in ("recent", "placeholder", "thumb"):
            stats["skipped"] = "disabled"
            return body, stats
        if len(body) > MAX_BODY_BYTES:
            stats["skipped"] = "size-limit"
            return body, stats
        deadline = _stage_deadline(cfg)
        if deadline.expired():
            raise SlimFallback(F_BUDGET)
        new = _rewrite_inner(body, cfg, stats)
        if new is not body and deadline.expired() and (cfg.mode == "recent" or cfg.budget_mode != "partial"):
            raise SlimFallback(F_BUDGET)
    except BodyTooLarge:
        stats.update(skipped="size-limit", full_kept=stats["images"], removed=0)
        return body, stats
    except SlimFallback as e:
        return _fallback_result(body, stats, e.reason, e.detail, t0)
    except Exception as e:  # a bug in the above is a passthrough, not an outage
        return _fallback_result(body, stats, F_REWRITE, f"{type(e).__name__}: {e}", t0)

    stats["bytes_after"] = len(new)
    stats["ratio"] = round(1 - len(new) / len(body), 4) if body else 0.0
    if new is body:
        stats["ms"] = int((time.monotonic() - t0) * 1000)
        return body, stats
    # 粗估占位中的来源、尺寸和短编号，另计每个请求仅一次的索引提示。
    try:
        tb = _token_sum(body)
        count = int(stats.get("placeholders") or 0)
        ta = _token_sum(new) + (count * 43 + 50 if count else 0)
        stats["tok_before"] = tb
        stats["tok_after"] = ta
        stats["tok_saved"] = max(0, tb - ta)
    except Exception:
        pass
    stats["ms"] = int((time.monotonic() - t0) * 1000)
    if deadline.expired() and (cfg.mode == "recent" or cfg.budget_mode != "partial"):
        return _fallback_result(body, stats, F_BUDGET, "", t0)
    return new, stats


def _fallback_result(body: bytes, stats: dict, reason: str, detail: str, t0: float):
    stats["fallback"] = reason
    stats["fallback_detail"] = f"{detail}"[:300]
    stats["bytes_after"] = len(body)
    stats["ratio"] = 0.0
    stats["ms"] = int((time.monotonic() - t0) * 1000)
    return body, stats



# --------------------------------------------------------------------------- #
# Token 估算（只读图像头，不解码全图）
# --------------------------------------------------------------------------- #
_TOKEN_RE = re.compile(rb"data:image/(?:png|jpeg|jpg|webp|gif);base64,([A-Za-z0-9+/=]{64,2048})")
_PATCH = 32
_MAX_SIDE = 2048          # detail=high 时服务端会先把超过 2048 的边缩下来


def _dims_head(raw: bytes):
    """从头部字节读尺寸。PNG / JPEG / WebP，返回 (w, h) 或 None。"""
    try:
        if raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) >= 24:
            return (int.from_bytes(raw[16:20], "big"),
                    int.from_bytes(raw[20:24], "big"))
        if raw[:2] == b"\xff\xd8":                      # JPEG：扫 SOF 段
            i = 2
            while i + 9 < len(raw):
                if raw[i] != 0xFF:
                    i += 1
                    continue
                mk = raw[i + 1]
                if mk in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                          0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    return (int.from_bytes(raw[i + 7:i + 9], "big"),
                            int.from_bytes(raw[i + 5:i + 7], "big"))
                if mk in (0xD8, 0xD9):
                    i += 2
                    continue
                seg = int.from_bytes(raw[i + 2:i + 4], "big")
                i += 2 + seg
            return None
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            chunk = raw[12:16]
            if chunk == b"VP8X" and len(raw) >= 30:
                return (int.from_bytes(raw[24:27], "little") + 1,
                        int.from_bytes(raw[27:30], "little") + 1)
            if chunk == b"VP8 " and len(raw) >= 30:
                return (int.from_bytes(raw[26:28], "little") & 0x3FFF,
                        int.from_bytes(raw[28:30], "little") & 0x3FFF)
            if chunk == b"VP8L" and len(raw) >= 25:
                b = int.from_bytes(raw[21:25], "little")
                return ((b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1)
    except Exception:
        return None
    return None


def _patches(raw: bytes) -> int:
    """按 32x32 patch 估算一张图的 token。超 2048 的边先等比缩放。"""
    d = _dims_head(raw)
    if not d:
        return 0
    w, h = d
    if w <= 0 or h <= 0:
        return 0
    m = max(w, h)
    if m > _MAX_SIDE:
        k = _MAX_SIDE / float(m)
        w = max(1, int(round(w * k)))
        h = max(1, int(round(h * k)))
    return max(1, (w + _PATCH - 1) // _PATCH) * max(1, (h + _PATCH - 1) // _PATCH)


def _token_sum(buf: bytes) -> int:
    """一个请求体里所有图片的 token 合计。只解码头部约 2KB。"""
    total = 0
    for m in _TOKEN_RE.finditer(buf):
        head = m.group(1)
        try:
            raw = base64.b64decode(head + b"=" * (-len(head) % 4))
        except Exception:
            continue
        total += _patches(raw)
    return total


def _dims(img_bytes: bytes):
    if Image is None:
        return None
    try:
        with Image.open(io.BytesIO(img_bytes)) as im:
            return im.size
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# mitmproxy plumbing
# --------------------------------------------------------------------------- #
def matches_endpoint(request, cfg):
    # Existing installations used a broad /backend-api prefix. Narrow it too.
    path = cfg.path_mark
    if path.rstrip("/") == "/backend-api":
        path = "/backend-api/codex/responses"
    host = request.host.lower()
    path = path.rstrip("/")
    return (host in cfg.hosts and getattr(request, "pretty_host", host).lower() == host
            and request.path.partition("?")[0] in (path, path + "/"))


def paused(cfg):
    # A trial always forwards the original. Never consume or clear the
    # user's pause setting for a subsequent apply-mode launch.
    return not cfg.dry_run and os.path.exists(cfg.pause_file)


class Activity:
    """Optional zero-content heartbeat for a local supervisor, never a log of frames."""

    def __init__(self):
        self.next_touch = 0.0

    def note(self, path):
        if not path:
            return
        now = time.monotonic()
        if now < self.next_touch:
            return
        self.next_touch = now + 30
        try:
            fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            try:
                os.utime(fd)
            finally:
                os.close(fd)
        except OSError:
            pass


def write_event(path, rec):
    """Append one metadata record. Logging problems never affect forwarding."""
    try:
        record = dict(rec)
        if "enc" in record and record["enc"] not in (
                "", "identity", "deflate", "gzip", "x-gzip", "zstd", "zstd/"):
            record["enc"] = "other"
        data = (json.dumps(record, separators=(",", ":")) + "\n").encode()
        os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
    except Exception:
        pass


class CodexSlim:
    def __init__(self, cfg: Cfg | None = None):
        self.cfg = cfg or Cfg()
        self.activity = Activity()
        self.total_in = 0
        self.total_out = 0
        self.handled = 0
        self.budget_aborts = 0
        configure_cache(self.cfg)

    # -- helpers ----------------------------------------------------------- #
    def _match(self, flow) -> bool:
        return flow.request.method == "POST" and matches_endpoint(flow.request, self.cfg)

    def _log(self, rec: dict):
        write_event(self.cfg.log_path, rec)

    def _fallback(self, flow, reason: str, detail: str = "", stats: dict | None = None,
                  enc: str = "", raw_before: int | None = None) -> dict:
        extra = {}
        try:
            if self._match(flow):
                extra["host"] = flow.request.pretty_host
                extra["path"] = flow.request.path.split("?")[0][:120]
        except Exception:
            pass
        if enc:
            extra["enc"] = enc
        if raw_before is None:
            try:
                raw_before = len(flow.request.raw_content or b"")
            except Exception:
                raw_before = 0
        extra["raw_before"] = int(raw_before)
        st = dict(stats or {})
        st["fallback"] = reason
        st["fallback_detail"] = detail
        rec = fallback_record(st, **extra)
        self._log(rec)
        return rec

    def _apply(self, flow, raw: bytes, enc_new: bytes) -> None:
        """Swap in the new body + framing. Rolls the body back if any step
        raises, so a half-applied rewrite can never reach the wire."""
        request = flow.request
        original = request.headers
        headers = copy.copy(original)
        # Prepare on a copy so a partial update cannot drop duplicate fields,
        # a digest, or the original chunked framing.
        for key in ("transfer-encoding", "content-md5", "digest", "content-digest", "repr-digest"):
            if key in headers:
                del headers[key]
        headers["content-length"] = str(len(enc_new))
        try:
            # raw_content avoids applying content-encoding twice.
            request.raw_content = enc_new
            request.headers = headers
        except Exception:
            try:
                request.raw_content = raw
            finally:
                request.headers = original
            raise

    # -- hook -------------------------------------------------------------- #
    def request(self, flow):
        cfg = self.cfg
        try:
            if cfg.mode == "off" or paused(cfg):
                return
            self._handle(flow)
        except Exception as e:  # last resort: the body is untouched at this point
            self._fallback(flow, F_UNEXPECTED, f"{type(e).__name__}: {e}")

    def _handle(self, flow) -> None:
        cfg = self.cfg
        if not self._match(flow):
            return
        self.activity.note(cfg.activity_path)
        raw = flow.request.raw_content or b""
        if len(raw) < cfg.min_bytes:
            return
        if "trailer" in flow.request.headers or getattr(flow.request, "trailers", None):
            # A trailer can describe the original body (e.g. Content-Digest).
            # Keep it and the original chunked framing together.
            return

        # One budget covers decode + rewrite + re-encode for this request. It is
        # published through a ContextVar so rewrite_body keeps its public
        # (body, cfg) signature.
        dl = Deadline(getattr(cfg, "budget_ms", 0) or 0, time.monotonic())
        tok = _CURRENT_DEADLINE.set(dl)
        try:
            self._handle_body(flow, cfg, raw, enc_hdr=flow.request.headers.get("content-encoding", ""))
        finally:
            _CURRENT_DEADLINE.reset(tok)

    def _handle_body(self, flow, cfg, raw: bytes, enc_hdr: str) -> None:
        enc = enc_hdr
        try:
            body = decode_body(raw, enc)
        except BodyTooLarge:
            self._log(dict(t=time.time(), event="skip", skipped="size-limit", raw_before=len(raw)))
            return
        except Exception as e:  # unknown codec -> leave the flow alone
            self._fallback(flow, F_DECODE, f"{type(e).__name__}: {e}", enc=enc, raw_before=len(raw))
            return

        if not re.match(rb"\s*\{", body):
            return

        try:
            new, st = rewrite_body(body, cfg)
        except Exception as e:  # rewrite_body is total; this is belt-and-braces
            self._fallback(flow, F_REWRITE, f"{type(e).__name__}: {e}", enc=enc, raw_before=len(raw))
            return
        st.update({"t": time.time(), "host": flow.request.pretty_host,
                   "path": flow.request.path.split("?")[0][:120], "enc": enc,
                   "raw_before": len(raw)})

        if st.get("fallback"):
            # rewrite_body already handed back the original bytes; log why and go
            if st.get("fallback") == F_BUDGET:
                self.budget_aborts += 1
            self._log(fallback_record(st))
            return
        if st.get("skipped"):
            st["event"] = "skip"
            self._log(st)
            return

        if _stage_deadline(cfg).expired():
            self.budget_aborts += 1
            self._fallback(flow, F_BUDGET, stats=st, enc=enc, raw_before=len(raw))
            return

        try:
            enc_new = encode_body(new, enc)
        except Exception as e:
            self._fallback(flow, F_ENCODE, f"{type(e).__name__}: {e}", stats=st,
                           enc=enc, raw_before=len(raw))
            return

        if _stage_deadline(cfg).expired():
            self.budget_aborts += 1
            self._fallback(flow, F_BUDGET, stats=st, enc=enc, raw_before=len(raw))
            return
        if len(enc_new) >= len(raw):
            self._log(dict(st, event="skip", skipped="no-wire-savings"))
            return

        st["wire_before"] = len(raw)
        st["wire_after"] = len(enc_new)
        st["wire_ratio"] = round(1 - len(enc_new) / len(raw), 4) if raw else 0.0
        st["event"] = "dry-run" if cfg.dry_run else "rewrite"

        if not cfg.dry_run:
            try:
                self._apply(flow, raw, enc_new)
            except Exception as e:
                self._fallback(flow, F_UNEXPECTED, f"apply: {type(e).__name__}: {e}",
                               stats=st, enc=enc, raw_before=len(raw))
                return
            self.handled += 1
            self.total_in += len(raw)
            self.total_out += len(enc_new)

        self._log(st)
        try:  # ctx.options only exists inside a running master
            if HAVE_MITM and ctx is not None and not ctx.options.quiet:
                ctx.log.info(
                    f"[slim] {st['images']} imgs -> {st['thumbs']} thumb / "
                    f"{st['placeholders']} text / {st.get('removed', 0)} removed; {len(raw)/1e6:.2f}MB -> "
                    f"{len(enc_new)/1e6:.2f}MB wire ({st['wire_ratio']*100:.1f}% off) "
                    f"in {st['ms']}ms ({st.get('prof', {}).get('workers', 1)}w, "
                    f"{st.get('prof', {}).get('cache_hits', 0)} cache hits)"
                )
        except Exception:
            pass

    def response(self, flow):
        """Log backend rejections so a bad rewrite is visible immediately."""
        if flow.response is None:
            return
        try:
            if flow.response.status_code < 400 or not self._match(flow):
                return
            if self.cfg.mode == "off" or paused(self.cfg):
                return
            self._log({"t": time.time(), "event": "backend-error",
                       "status": flow.response.status_code})
        except Exception:
            pass

    def done(self):
        self._log({"t": time.time(), "event": "session-end",
                   "requests_rewritten": self.handled,
                   "wire_in": self.total_in, "wire_out": self.total_out,
                   "budget_aborts": self.budget_aborts,
                   "cache": _THUMB_CACHE.stats(),
                   "saved": self.total_in - self.total_out})


addons = [CodexSlim()]
