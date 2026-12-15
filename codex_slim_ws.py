#!/usr/bin/env python3
"""WebSocket transport for Codex SlimBar. Never log message contents."""
from __future__ import annotations

import re
import time

from mitmproxy import http

import codex_slim as cs

_SESSION = "codex_slim_totals"


class CodexSlimWS:
    def __init__(self):
        self.cfg = cs.Cfg()
        self.activity = cs.Activity()

    def _log(self, path, rec):
        cs.write_event(path, rec)

    def websocket_message(self, flow: http.HTTPFlow) -> None:
        try:
            self._handle(flow)
        except Exception:
            self._log(self.cfg.log_path, cs.fallback_record(
                {"fallback": cs.F_UNEXPECTED}, transport="websocket"))

    def _handle(self, flow: http.HTTPFlow) -> None:
        cfg = self.cfg
        if cfg.mode == "off" or not cs.matches_endpoint(flow.request, cfg):
            return
        self.activity.note(cfg.activity_path)
        # mitmproxy appends every message for the entire life of the socket.
        # Only the current one is being forwarded. Keep it intact and release
        # completed messages, including replies and below-threshold requests.
        messages = flow.websocket.messages
        if len(messages) > 1:
            del messages[:-1]
        msg = messages[-1]
        if not msg.from_client or not msg.is_text:
            return
        data = msg.content or b""
        if len(data) < cfg.min_bytes or cs.paused(cfg):
            return
        if not re.match(rb"\s*\{", data):
            return

        deadline = cs.Deadline(cfg.budget_ms)
        token = cs._CURRENT_DEADLINE.set(deadline)
        try:
            new, st = cs.rewrite_body(data, cfg)
        finally:
            cs._CURRENT_DEADLINE.reset(token)
        st.update(t=time.time(), transport="websocket", frame_len=len(data),
                  host=flow.request.host, path=flow.request.path.partition("?")[0])
        if st.get("fallback"):
            self._log(cfg.log_path, cs.fallback_record(st))
            return
        if st.get("skipped") or len(new) >= len(data):
            self._log(cfg.log_path, dict(st, event="skip",
                                        skipped=st.get("skipped") or "no-wire-savings"))
            return
        if deadline.expired():
            self._log(cfg.log_path, cs.fallback_record(dict(st, fallback=cs.F_BUDGET)))
            return

        if not cfg.dry_run:
            # A single addon serves multiple overlapping connections. Keep only
            # numeric counters on each flow, with no reference to the messages.
            prior = flow.metadata.get(_SESSION, {})
            totals = {
                "frames_rewritten": prior.get("frames_rewritten", 0) + 1,
                "wire_in": prior.get("wire_in", 0) + len(data),
                "wire_out": prior.get("wire_out", 0) + len(new),
            }
            try:
                msg.content = new
                flow.metadata[_SESSION] = totals
            except Exception:
                msg.content = data
                self._log(cfg.log_path, cs.fallback_record(dict(st, fallback=cs.F_UNEXPECTED)))
                return
        st.update(event="ws-dry-run" if cfg.dry_run else "ws-rewrite",
                  wire_before=len(data), wire_after=len(new),
                  wire_ratio=round(1 - len(new) / len(data), 4))
        self._log(cfg.log_path, st)

    def websocket_end(self, flow: http.HTTPFlow) -> None:
        totals = flow.metadata.pop(_SESSION, None)
        if (isinstance(totals, dict)
                and totals.keys() == {"frames_rewritten", "wire_in", "wire_out"}
                and all(type(v) is int and v > 0 for v in totals.values())):
            self._log(self.cfg.log_path, dict(
                totals, t=time.time(), event="ws-session-end", transport="websocket",
                saved=totals["wire_in"] - totals["wire_out"]))


addons = [CodexSlimWS()]
