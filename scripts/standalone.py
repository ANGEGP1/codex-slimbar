"""Launch the isolated foreground proxy, or report its lifecycle as a mitmproxy addon."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import platform
import stat
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ROUTE_HELPER = ROOT.parent / "MacOS/system-route"
PORT = 8081
MIN_BYTES = 5_000_000
_marker = None
_owner_loop = None


def check_platform():
    if (sys.platform != "darwin" or platform.machine() != "arm64"
            or int(platform.mac_ver()[0].split(".")[0]) < 13 or sys.version_info[:2] != (3, 12)):
        raise SystemExit("Requires macOS 13+ and native arm64 Python 3.12. Check Rosetta settings.")


def prepare_state(home):
    # Avoid following a symlink into another user's files, including when a
    # previous install left a writable directory in one of the parent paths.
    root = home / ".local/state/codex-slim"
    ca = root / "mitmproxy"
    for directory in (root.parent.parent, root.parent, root, root / "logs", ca):
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        forbidden = 0o022 if directory in root.parents else 0o077
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & forbidden:
            raise SystemExit(f"Unsafe {directory.name} directory. Check owner, permissions and symlinks.")
    for entry in ca.iterdir():
        if entry.name.casefold() in {"config.yaml", "config.yml"} or entry.is_symlink():
            raise SystemExit("Unexpected configuration or symlink in the dedicated CA directory.")
    return root


def check_public_ca(path):
    """Reject a damaged public certificate before reporting desktop readiness."""
    import ssl
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Unexpected public certificate file type")
    with path.open("rb") as handle:
        pem = handle.read(65537)
    if len(pem) > 65536 or b"PRIVATE KEY" in pem or pem.count(b"-----BEGIN CERTIFICATE-----") != 1:
        raise ValueError("Invalid public certificate file")
    # This temporary context has an empty store. No network or system trust changes.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=pem.decode("ascii"))
    if context.cert_store_stats()["x509_ca"] != 1:
        raise ValueError("Expected a CA certificate")


def running():
    """Called after mitmproxy binds its sockets, including on addon reload."""
    from mitmproxy import ctx

    global _owner_loop
    addresses = ctx.master.addons.get("proxyserver").listen_addrs()
    port = ctx.options.listen_port
    if not addresses or any(tuple(addr[:2]) != ("127.0.0.1", port) for addr in addresses):
        ctx.master.shutdown()
        raise RuntimeError("Expected a loopback-only proxy listener")
    target = Path(os.environ["SLIM_RUNTIME"])
    if os.environ.get("CODEX_SLIM_DESKTOP") == "1":
        try:
            check_public_ca(target.parent / "mitmproxy" / "mitmproxy-ca-cert.pem")
        except (OSError, ValueError):
            ctx.master.shutdown()
            raise RuntimeError("Invalid local public CA certificate") from None
        # The menu app holds the write end. EOF also handles a forced app exit.
        if not stat.S_ISFIFO(os.fstat(0).st_mode):
            ctx.master.shutdown()
            raise RuntimeError("Expected the desktop app's lifecycle pipe")
        loop = asyncio.get_running_loop()
        master = ctx.master

        def check_parent():
            if not os.read(0, 1):
                loop.remove_reader(0)
                master.shutdown()

        loop.add_reader(0, check_parent)
        _owner_loop = loop
    state = {"pid": os.getpid(), "port": port, "dry_run": os.environ["SLIM_DRY_RUN"] == "1",
             "min_bytes": int(os.environ["SLIM_MIN_BYTES"])}
    if os.environ.get("CODEX_SLIM_DESKTOP") == "1":
        state["route"] = os.environ["SLIM_INITIAL_ROUTE"]

        def route_changed(kind, error):
            if state.get("route") == kind and state.get("route_error") == error:
                return
            if _marker is None or target.lstat().st_ino != _marker[1]:
                return
            current = dict(state, route=kind)
            if error is None:
                current.pop("route_error", None)
            else:
                current["route_error"] = error
            publish(target, current)
            state.clear()
            state.update(current)

        loop.route_changed = route_changed
    publish(target, state)


def publish(target, state):
    global _marker
    tmp = tempfile.NamedTemporaryFile("w", dir=target.parent, delete=False)
    try:
        with tmp:
            json.dump(state, tmp)
            inode = os.fstat(tmp.fileno()).st_ino
        os.replace(tmp.name, target)
        _marker = (target, inode)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def done():
    global _owner_loop
    if _owner_loop is not None:
        _owner_loop.remove_reader(0)
        _owner_loop.route_changed = None
        _owner_loop = None
    # Never remove another launcher's replacement marker.
    if _marker is None:
        return
    target, inode = _marker
    try:
        if target.lstat().st_ino == inode:
            target.unlink()
    except FileNotFoundError:
        pass


def main():
    check_platform()
    parser = argparse.ArgumentParser(description="Codex SlimBar for Apple Silicon", allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="check the interpreter without starting the proxy")
    mode.add_argument("--dry-run", action="store_true", help="preview only (default)")
    mode.add_argument("--apply", action="store_true", help="apply verified reductions")
    args = parser.parse_args()
    if args.check:
        return
    from mitmproxy.tools.main import mitmdump

    os.umask(0o077)
    root = prepare_state(Path.home())
    for key in list(os.environ):
        if key.startswith("SLIM_"):
            del os.environ[key]
    os.environ.update(SLIM_LOG=str(root / "logs/events.jsonl"), SLIM_RUNTIME=str(root / "runtime.json"),
                      SLIM_PAUSE_FILE=str(root / "PAUSE"), SLIM_MODE="recent",
                      SLIM_MIN_BYTES=str(MIN_BYTES), SLIM_DRY_RUN="0" if args.apply else "1",
                      SLIM_VERIFY="1")
    network_args = []
    if os.environ.get("CODEX_SLIM_DESKTOP") == "1":
        import runpy
        path = ROOT / "scripts/network.py"
        net = runpy.run_path(str(path))
        try:
            os.environ["SLIM_INITIAL_ROUTE"] = net["preflight"](ROUTE_HELPER, PORT)
        except net["RouteError"] as exc:
            raise SystemExit(exc.code) from None
        net["install"](ROUTE_HELPER, PORT)
        network_args = ["-s", str(path)]
    print(f"Codex SlimBar · 127.0.0.1:{PORT} · {'apply' if args.apply else 'dry run'}", flush=True)
    return mitmdump([
        "--listen-host", "127.0.0.1", "--listen-port", str(PORT), "--mode", "regular",
        "--set", "connection_strategy=lazy", "--set", "ssl_insecure=false",
        "--set", f"confdir={root / 'mitmproxy'}", "--set", "flow_detail=0",
        "--set", "termlog_verbosity=warn",
        "--allow-hosts", r"^(chatgpt\.com|chat\.openai\.com)(:443)?$",
        *network_args, "-s", str(ROOT / "codex_slim.py"), "-s", str(ROOT / "codex_slim_ws.py"),
        "-s", str(Path(__file__).resolve()),
    ])


if __name__ == "__main__":
    sys.exit(main())
