"""Assemble a relocatable runtime from a pinned upstream archive and hashed wheels."""
import hashlib
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ARCHIVE = "cpython-3.12.16%2B20261201-aarch64-apple-darwin-install_only_stripped.tar.gz"
URL = "https://github.com/astral-sh/python-build-standalone/releases/download/20261201/" + ARCHIVE
DIGEST = "36a3944fac60849b70a557f7b3ae6bbe71ffd8776a903b836e9517067de83f65"


def extract_python(archive, resources):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != DIGEST:
        raise ValueError("Python archive checksum failed")
    prefix = "python/lib/python3.12/"
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if not member.isfile() or member.name.endswith(".pyc"):
                continue
            if member.name != "python/bin/python3.12":
                if not member.name.startswith(prefix):
                    continue
                rel = member.name[len(prefix):]
                if rel.startswith(("site-packages/", "ensurepip/", "idlelib/", "tkinter/",
                                   "turtledemo/", "lib-dynload/_tkinter", "config-")):
                    continue
            tar.extract(member, resources, filter="data")


def install_wheels(resources, wheels):
    dest = resources / "python/lib/python3.12/site-packages"
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        args = [sys.executable, "-IB", "-m", "pip", "--isolated", "--disable-pip-version-check",
                "install", "--no-compile", "--no-deps", "--require-hashes", "--only-binary=:all:",
                "--target", str(tmp), "--platform", "macosx_13_0_arm64",
                "-r", str(HERE / "wheels.txt")]
        if wheels:
            args.extend(["--no-index", "--find-links", str(wheels.resolve())])
        else:
            args.extend(["--index-url", "https://pypi.org/simple"])
        subprocess.run(args, check=True)
        # Skip installer-generated entry points with absolute shebangs and
        # third-party macOS trust/redirect apps. Neither is used by our proxy.
        shutil.copytree(tmp, dest, ignore=lambda p, names: (
            {"bin", "mitmproxy_macos"} if Path(p) == tmp else
            {"test", "__pycache__"} if Path(p) == tmp / "tornado" else {"__pycache__"}))
        (dest / "mitmproxy_macos").mkdir()
        shutil.copyfile(tmp / "mitmproxy_macos/__init__.py", dest / "mitmproxy_macos/__init__.py")
    # Do not redistribute the optional static certificate chain or its key.
    # The app uses only a fresh CA created privately for the current user.
    certs = dest / "mitmproxy/certs.py"
    if hashlib.sha256(certs.read_bytes()).hexdigest() != "bbeb79f2976fa345597f0ec5626216af56f9359a389b2b6205cb64e7a9d02937":
        raise RuntimeError("Review the certificate module before packaging a different wheel")
    source, count = re.subn(r'(?s)# Compromised eMudhra.*?EMUDHRA_CHAIN_PEM = b""".*?"""',
                            '# Static chain omitted by Codex SlimBar.\nEMUDHRA_CHAIN_PEM = b""', certs.read_text())
    if count != 1:
        raise RuntimeError("Unexpected certificate module layout")
    certs.write_text(source)
    for package in ("mitmproxy_macos", "mitmproxy_rs"):
        metadata, = dest.glob(package + "-*.dist-info")
        shutil.copyfile(HERE / "mitmproxy-rs.LICENSE", metadata / "LICENSE")
    suffix, = dest.glob("publicsuffix2-*.dist-info")
    shutil.copyfile(dest / "publicsuffix2/mpl-2.0.LICENSE", suffix / "LICENSE")
    packages = sorted(dest.glob("*.dist-info"))
    if len(packages) != 44:
        raise RuntimeError("Incomplete dependency set")
    notices = ["Codex SlimBar includes CPython from Astral python-build-standalone.",
               URL, "Python terms: python/lib/python3.12/LICENSE.txt",
               "The bundled mitmproxy excludes the static eMudhra chain and macOS redirect/trust helpers.",
               "Wheel metadata and license texts in python/lib/python3.12/site-packages/:"]
    for pkg in packages:
        notices.append(pkg.name)
        if not any(re.match("license|copying", f.name, re.I) for f in pkg.rglob("*") if f.is_file()):
            raise RuntimeError("Missing third-party license: " + pkg.name)
    (resources / "ThirdParty.txt").write_text("\n".join(notices) + "\n")


def assemble(bundle, cache):
    if sys.version_info[:2] != (3, 12) or os.uname().machine != "arm64" or sys.platform != "darwin":
        raise SystemExit("Build with native Apple Silicon Python 3.12")
    resources = bundle / "Contents/Resources"
    resources.mkdir(parents=True)
    (bundle / "Contents/MacOS").mkdir()
    if cache:
        extract_python(cache / "python.tar.gz", resources)
    else:
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "python.tar.gz"
            subprocess.run(["/usr/bin/curl", "-q", "-fsSL", "--proto", "=https", "--retry", "3",
                            "--max-time", "180", URL, "-o", str(archive)], check=True)
            extract_python(archive, resources)
    install_wheels(resources, cache / "wheels" if cache else None)
    for name in ("codex_slim.py", "codex_slim_ws.py", "scripts/standalone.py", "scripts/network.py",
                 "LICENSE", "SECURITY.md"):
        (resources / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / name, resources / name)
    version = (HERE / "VERSION").read_text().strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Invalid version")
    info = dict(CFBundleExecutable="CodexSlim", CFBundleName="Codex SlimBar", CFBundleDisplayName="Codex SlimBar",
                CFBundleIdentifier="local.codex-slim.desktop", CFBundlePackageType="APPL",
                CFBundleShortVersionString=version, CFBundleVersion=version, CFBundleIconFile="AppIcon",
                LSMinimumSystemVersion="13.0", LSUIElement=True, NSHighResolutionCapable=True,
                NSPrincipalClass="NSApplication", NSHumanReadableCopyright="Codex SlimBar · MIT")
    (bundle / "Contents/Info.plist").write_bytes(plistlib.dumps(info))


if __name__ == "__main__":
    assemble(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) == 3 else None)
