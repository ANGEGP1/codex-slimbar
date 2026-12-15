"""No network, system settings or real home directory."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from scripts import standalone as app


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_arm64_only(self):
        with (patch.object(app.sys, "platform", "darwin"), patch.object(app.sys, "version_info", (3, 12)),
              patch.object(app.platform, "machine", return_value="arm64") as cpu,
              patch.object(app.platform, "mac_ver", return_value=("13.0",)) as version):
            app.check_platform()
            cpu.return_value = "x86_64"
            with self.assertRaises(SystemExit):
                app.check_platform()
            cpu.return_value = "arm64"
            version.return_value = ("12.7",)
            with self.assertRaises(SystemExit):
                app.check_platform()

    def test_private_directories_and_ca_configuration(self):
        root = app.prepare_state(self.home)
        for path in (root, root / "logs", root / "mitmproxy"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
        for name in ("config.yaml", "Config.YaML", "CONFIG.YML"):
            with self.subTest(name=name):
                path = root / "mitmproxy" / name
                path.touch()
                with self.assertRaises(SystemExit):
                    app.prepare_state(self.home)
                path.unlink()

    def test_damaged_desktop_ca_never_reports_ready(self):
        root = app.prepare_state(self.home)
        marker = root / "runtime.json"
        ca = root / "mitmproxy" / "mitmproxy-ca-cert.pem"
        ca.write_bytes(b"-----BEGIN CERTIFICATE-----\ntruncated!\n-----END CERTIFICATE-----\n")
        with (patch.dict(os.environ, SLIM_RUNTIME=str(marker), CODEX_SLIM_DESKTOP="1"),
              patch("mitmproxy.ctx.master", create=True) as master,
              patch("mitmproxy.ctx.options", SimpleNamespace(listen_port=8081), create=True)):
            master.addons.get.return_value.listen_addrs.return_value = [("127.0.0.1", 8081)]
            with self.assertRaisesRegex(RuntimeError, "Invalid local public CA"):
                app.running()
            master.shutdown.assert_called_once()
            self.assertFalse(marker.exists())

    def test_unsafe_directory_is_refused(self):
        root = app.prepare_state(self.home)
        (root / "logs").chmod(0o755)
        with self.assertRaises(SystemExit):
            app.prepare_state(self.home)
        (root / "logs").rmdir()
        (root / "logs").symlink_to(self.home)
        with self.assertRaises(SystemExit):
            app.prepare_state(self.home)

    def test_isolated_settings(self):
        for mode in ([], ["--apply"]):
            with (patch.dict(os.environ, {"HOME": str(self.home), "SLIM_LOG": "/not-used",
                                          "SLIM_DRY_RUN": "0", "SLIM_HOSTS": "other.test"}),
                  patch.object(app.sys, "argv", ["standalone.py", *mode]),
                  patch("mitmproxy.tools.main.mitmdump") as start):
                old = os.umask(0o077)
                try:
                    app.main()
                finally:
                    os.umask(old)
                self.assertEqual(os.environ["SLIM_DRY_RUN"], "0" if mode else "1")
                self.assertEqual(os.environ["SLIM_MODE"], "recent")
                self.assertNotIn("SLIM_HOSTS", os.environ)
                self.assertTrue(Path(os.environ["SLIM_LOG"]).is_relative_to(self.home))
                args, = start.call_args.args
                self.assertEqual(args[args.index("--listen-host")+1], "127.0.0.1")
                self.assertIn("ssl_insecure=false", args)
                self.assertEqual(args.count("-s"), 3)
                self.assertIn("flow_detail=0", args)

    def test_only_own_runtime_file_is_removed(self):
        root = app.prepare_state(self.home)
        target = root / "runtime.json"
        with (patch.dict(os.environ, SLIM_RUNTIME=str(target), SLIM_MIN_BYTES="5000000", SLIM_DRY_RUN="1"),
              patch("mitmproxy.ctx.master", create=True) as master,
              patch("mitmproxy.ctx.options", SimpleNamespace(listen_port=8081), create=True),
              patch.object(app, "_marker", None)):
            master.addons.get.return_value.listen_addrs.return_value = [("127.0.0.1", 8081)]
            app.running()
            self.assertEqual(json.loads(target.read_text())["pid"], os.getpid())
            successor = root / "next"
            successor.write_text("another launcher")
            successor.replace(target)
            app.done()
            self.assertEqual(target.read_text(), "another launcher")
            app.running()
            app.done()
            self.assertFalse(target.exists())
