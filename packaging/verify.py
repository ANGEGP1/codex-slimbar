"""Check an installed bundle using an isolated home, no external service or real user data."""
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import socket
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parents[1]


def audit(bundle):
    info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == "local.codex-slim.desktop"
    assert info["CFBundleShortVersionString"] == (SOURCE / "packaging/VERSION").read_text().strip()
    assert info["CFBundleName"] == info["CFBundleDisplayName"] == "Codex SlimBar"
    assert info["LSMinimumSystemVersion"] == "13.0"
    subprocess.run(["codesign", "--verify", "--strict", "--deep", bundle], check=True)
    for name in ("CodexSlim", "system-route"):
        binary = bundle / "Contents/MacOS" / name
        assert subprocess.check_output(["xcrun", "lipo", "-archs", binary]).strip() == b"arm64"
        subprocess.run(["codesign", "--verify", "--strict", binary], check=True)
    native = 0
    home = os.fsencode(Path.home()) + b"/"
    # Some upstream wheels include the generic GitHub hosted runner's home.
    # Always reject our workspace and every non-hosted builder's home path.
    hosted = os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and Path.home().name == "runner"
    for f in bundle.rglob("*"):
        assert not f.is_symlink(), f
        if not f.is_file():
            continue
        assert f.suffix.lower() not in {".key", ".p12", ".env", ".pyc", ".der", ".crt", ".log", ".jsonl"}, f
        if f.suffix == ".pem":
            assert f.parts[-2:] == ("certifi", "cacert.pem")
        data = f.read_bytes()
        assert (hosted or home not in data) and os.fsencode(SOURCE) not in data, f
        assert not re.search(rb"-----BEGIN (?:\w+ )?PRIVATE KEY-----\s+[a-zA-Z0-9+/]{32}", data), f
        if f.suffix in {".dylib", ".so"} or f.name == "python3.12":
            native += 1
            assert b"arm64" in subprocess.check_output(["xcrun", "lipo", "-archs", f]).split(), f
            listing = subprocess.check_output(["otool", "-arch", "arm64", "-L", f]).decode()
            # For dylibs the first entry is LC_ID_DYLIB (the file's own name).
            dependencies = listing.splitlines()[1:]
            if f.suffix == ".dylib":
                ident = subprocess.check_output(["otool", "-arch", "arm64", "-D", f]).decode().splitlines()[-1]
                assert dependencies[0].strip().startswith(ident.strip() + " (")
                dependencies = dependencies[1:]
            for line in dependencies:
                assert line.strip().startswith(("/System/Library/", "/usr/lib/", "@")), (f, line)
    assert native >= 20
    print("Signature, metadata, file privacy checks and", native, "arm64 runtime components verified.", flush=True)


def lifecycle(resources, python, home, apply):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    # Substitute a test resolver so building never accesses a user's real proxies or PAC.
    helper = home / "fixture-route"
    helper.write_text("#!/bin/sh\nread -r origin\nprintf '%s\\n' '{\"type\":\"direct\"}'\n")
    helper.chmod(0o700)
    code = ('import runpy; start=runpy.run_path("scripts/standalone.py")["main"]; '
            f'start.__globals__["ROUTE_HELPER"]={str(helper)!r}; '
            f'start.__globals__["PORT"]={port}; start()')
    env = dict(HOME=str(home), TMPDIR=str(home), PATH="/usr/bin:/bin", CODEX_SLIM_DESKTOP="1")
    flag = "--apply" if apply else "--dry-run"
    proc = subprocess.Popen([python, "-IB", "-c", code, flag], env=env, cwd=resources, stdin=subprocess.PIPE)
    root = home / ".local/state/codex-slim"
    marker = root / "runtime.json"
    try:
        for _ in range(300):
            if proc.poll() is not None or marker.exists():
                break
            time.sleep(0.1)
        assert proc.poll() is None and marker.is_file(), "Proxy did not start"
        state = json.loads(marker.read_bytes())
        assert state == dict(pid=proc.pid, port=port, dry_run=not apply, min_bytes=5000000, route="direct")
        ca = (root / "mitmproxy/mitmproxy-ca-cert.pem").read_bytes()
        assert ca.startswith(b"-----BEGIN CERTIFICATE-----") and b"PRIVATE KEY" not in ca
        assert not (home / ".mitmproxy").exists() and not (home / ".codex").exists()
        with socket.create_connection(("127.0.0.1", port), timeout=3):
            pass
        if apply:
            proc.terminate()
        else:
            proc.stdin.close()
        assert proc.wait(timeout=10) == 0
        assert not marker.exists()
        print(flag, "startup, isolated CA and shutdown passed.", flush=True)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdin.close()


def verify(bundle):
    assert platform.machine() == "arm64" and sys.platform == "darwin"
    audit(bundle)
    resources = bundle / "Contents/Resources"
    python = resources / "python/bin/python3.12"
    with tempfile.TemporaryDirectory(prefix="Slim Test ") as tmp:
        home = Path(tmp)
        for apply in (False, True):
            lifecycle(resources, python, home, apply)
        subprocess.run([python, "-IB", SOURCE / "scripts/loopback.py", resources], check=True, cwd=home,
                       env=dict(HOME=tmp, TMPDIR=tmp, PATH="/usr/bin:/bin"))
        subprocess.run([python, "-IB", SOURCE / "scripts/route_probe.py", resources], check=True, cwd=home,
                       env=dict(HOME=tmp, TMPDIR=tmp, PATH="/usr/bin:/bin"))
    subprocess.run(["codesign", "--verify", "--strict", "--deep", bundle], check=True)


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        sys.exit("Use: python3.12 -IB packaging/verify.py /path/to/Codex SlimBar.app")
    verify(Path(sys.argv[1]).resolve())
