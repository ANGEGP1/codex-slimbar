"""Manual offline check: <venv>/bin/python -IB loopback.py <source-directory>."""
import base64
import hashlib
import http.client
import http.server
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

from PIL import Image

# wsproto ships with mitmproxy. It handles masking and fragmented messages.
from wsproto.connection import CLIENT, SERVER, Connection
from wsproto.events import CloseConnection, TextMessage


HOST = "127.0.0.1"
LIMIT = 5_000_000
MARKER = "synthetic-private-marker"
PATH = "/backend-api/codex/responses?trace=" + MARKER


def cases(apply):
    image = {"type": "input_image", "image_url": "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="}
    rows = [{"type": "function_call_output", "call_id": str(i), "output": [image] * (i+1)}
            for i in range(3)]
    def payload(items, pad=""):
        return json.dumps({"instructions": MARKER + pad, "input": items},
                          separators=(",", ":")).encode()
    for size in (LIMIT - 1, LIMIT):
        pad = "a" * (size - len(payload(rows)))
        raw = payload(rows, pad)
        expected = raw if not apply or size < LIMIT else payload([dict(rows[0], output="")] + rows[1:], pad)
        yield raw, MARKER + hashlib.sha256(expected).hexdigest()

    # Same synthetic picture, different positions. At the threshold, both
    # sources must omit the seven-turn-old group and thumbnail the other.
    def picture(fmt, size, **options):
        encoded = io.BytesIO()
        Image.new("RGB", size, (42, 120, 80)).save(encoded, fmt, **options)
        url = f"data:image/{fmt};base64," + base64.b64encode(encoded.getvalue()).decode()
        return {"type": "input_image", "image_url": url, "detail": "low"}
    src = picture("png", (1152, 576), compress_level=1)
    thumb = picture("webp", (768, 384), quality=62, method=4)
    def pair(images, key):
        return [{"role": "user", "content": images},
                {"type": "function_call_output", "call_id": key, "output": images}]
    tail = [{"role": "user", "content": "continue"}] * 4
    gap = tail[:2]
    rows = pair([src], "a") + gap + pair([src], "b") + tail
    changed = pair("", "a") + gap + pair([thumb], "b") + tail
    for size in (LIMIT - 1, LIMIT):
        pad = "b" * (size - len(payload(rows)))
        raw = payload(rows, pad)
        assert len(raw) == size
        expected = payload(changed, pad) if apply and size >= LIMIT else raw
        yield raw, MARKER + hashlib.sha256(expected).hexdigest()


def receive(ws, stream):
    parts = []
    while chunk := stream.read1(65536):
        ws.receive_data(chunk)
        for event in ws.events():
            if isinstance(event, CloseConnection):
                return event
            if isinstance(event, TextMessage):
                parts.append(event.data)
                if event.message_finished:
                    return "".join(parts)
    raise EOFError("WebSocket closed unexpectedly")


class Origin(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        reply = (MARKER + hashlib.sha256(raw).hexdigest()).encode()
        self.send_response(400 if len(raw) == LIMIT - 1 else 200)  # exercise error logging
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def do_GET(self):
        self.close_connection = True
        key = self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        self.send_response(101)
        self.send_header("Connection", "Upgrade")
        self.send_header("Upgrade", "websocket")
        self.send_header("Sec-WebSocket-Accept", base64.b64encode(hashlib.sha1(key.encode()).digest()).decode())
        self.end_headers()
        ws = Connection(SERVER)
        while True:
            msg = receive(ws, self.rfile)
            if isinstance(msg, CloseConnection):
                self.wfile.write(ws.send(msg.response()))
                return
            reply = MARKER + hashlib.sha256(msg.encode()).hexdigest()
            self.wfile.write(ws.send(TextMessage(data=reply)))


def probe(port, origin, apply):
    authority = f"{HOST}:{origin}"
    url = f"http://{authority}{PATH}"
    for raw, expected in cases(apply):
        client = http.client.HTTPConnection(HOST, port, timeout=10)
        try:
            client.request("POST", url, raw, {"Content-Type": "application/json"})
            response = client.getresponse()
            assert response.status == (400 if len(raw) < LIMIT else 200), response.status
            assert response.read().decode() == expected, ("HTTP digest", len(raw))
        finally:
            client.close()
    print("HTTP digest verified", flush=True)

    with socket.create_connection((HOST, port), timeout=10) as sock, sock.makefile("rb") as stream:
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f"GET {url} HTTP/1.1\r\nHost: {authority}\r\nConnection: Upgrade\r\n"
                      f"Upgrade: websocket\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n").encode())
        status = stream.readline()
        assert b" 101 " in status, status
        http.client.parse_headers(stream)
        ws = Connection(CLIENT)
        for raw, expected in cases(apply):
            sock.sendall(ws.send(TextMessage(data=raw.decode())))
            assert receive(ws, stream) == expected, ("WS digest", len(raw))
        sock.sendall(ws.send(CloseConnection(code=1000)))
        assert isinstance(receive(ws, stream), CloseConnection)
    print("WS digest verified", flush=True)


def run(src, tmp, origin, apply):
    with socket.socket() as reservation:
        reservation.bind((HOST, 0))
        port = reservation.getsockname()[1]
    tmp.mkdir(mode=0o700)
    logs = tmp / "events.jsonl"
    marker = tmp / "runtime.json"
    env = dict(HOME=str(tmp), TMPDIR=str(tmp), PATH="/usr/bin:/bin", PYTHONDONTWRITEBYTECODE="1",
               SLIM_HOSTS=HOST, SLIM_MIN_BYTES=str(LIMIT), SLIM_MODE="recent",
               SLIM_LOG=str(logs), SLIM_DRY_RUN="0" if apply else "1",
               SLIM_RUNTIME=str(marker), SLIM_PAUSE_FILE=str(tmp / "PAUSE"))
    args = [sys.executable, "-IB", "-c", "from mitmproxy.tools.main import mitmdump; mitmdump()",
            "-q", "--listen-host", HOST,
            "--listen-port", str(port), "--set", f"confdir={tmp / 'conf'}",
            "-s", src / "codex_slim.py", "-s", src / "codex_slim_ws.py", "-s", src / "scripts/standalone.py"]
    proc = subprocess.Popen(args, cwd=tmp, env=env)
    try:
        for _ in range(150):
            if proc.poll() is not None:
                raise RuntimeError(f"mitmdump startup failed ({proc.returncode})")
            if marker.exists():
                break
            time.sleep(0.1)
        else:
            raise TimeoutError("mitmdump startup")
        assert json.loads(marker.read_bytes()) == {
            "pid": proc.pid, "port": port, "dry_run": not apply, "min_bytes": LIMIT}
        assert marker.stat().st_mode & 0o777 == 0o600
        probe(port, origin, apply)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    assert not marker.exists(), "stale runtime marker"
    events = [json.loads(line) for line in logs.read_bytes().splitlines()]
    kinds = [item["event"] for item in events]
    action = "rewrite" if apply else "dry-run"
    for key in (action, "ws-" + action):
        counts = [(e["removed"], e["thumbs"], e["placeholders"]) for e in events if e["event"] == key]
        assert counts == [(1, 0, 0), (2, 2, 0)], (key, counts)
    if not apply:
        assert not {"rewrite", "ws-rewrite"}.intersection(kinds), kinds
    assert "backend-error" in kinds and "fallback" not in kinds, kinds
    for path in tmp.glob("*.jsonl"):
        assert MARKER.encode() not in path.read_bytes(), f"payload leaked into {path.name}"
    print("PASS: HTTP/WS event counts, no content marker in diagnostic logs")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not __debug__:
        sys.exit("Use: <venv>/bin/python -IB loopback.py <source-directory>")
    with tempfile.TemporaryDirectory() as tmp, http.server.ThreadingHTTPServer((HOST, 0), Origin) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for apply in (False, True):
                name = "apply" if apply else "dry-run"
                print("Testing", name, flush=True)
                run(Path(sys.argv[1]).resolve(), Path(tmp) / name, server.server_port, apply)
        finally:
            server.shutdown()
