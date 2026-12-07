"""Launcher trust boundaries and side-effect-free plans; no desktop is needed."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import native_launcher as launcher


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="native-launcher-test-")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def config(self, **changes):
        value = {"schemaVersion": 1, "mode": "existing-runtime",
                 "endpoint": "ws://127.0.0.1:12345/", "dataDir": "private-data"}
        value.update(changes)
        return value

    def validate(self, **changes):
        return launcher.validate_config(self.config(**changes), base_dir=self.folder)

    def write_config(self, value):
        path = self.folder / "config.json"
        path.write_text(json.dumps(value), encoding="utf-8-sig")
        return path

    def test_plan_preserves_legacy_and_never_claims_desktop_sharing(self):
        plan = launcher.build_plan(self.validate())
        self.assertFalse(plan["startsEngine"])
        self.assertEqual(plan["desktopSharing"], "unverified")
        self.assertEqual(plan["mode"], "existing-runtime")
        self.assertFalse(plan["legacyServiceModified"])
        self.assertEqual(plan["legacyServicePort"], 8765)
        command = plan["commands"]["serve"]
        self.assertEqual(command[2], str(launcher.SERVER))
        self.assertEqual(command[3], "serve")
        self.assertEqual(command[command.index("--port") + 1], "8766")

    def test_dry_run_does_not_open_tokens_create_data_or_spawn(self):
        value = self.config(nativeTokenFile="token-file-does-not-exist")
        path = self.write_config(value)
        output = io.StringIO()
        with patch.object(launcher.subprocess, "Popen", side_effect=AssertionError("must not spawn")):
            with contextlib.redirect_stdout(output):
                self.assertEqual(launcher.main(["--config", str(path)]), 0)
        self.assertFalse((self.folder / "private-data").exists())
        self.assertIn("--native-token-file", json.loads(output.getvalue())["commands"]["serve"])

    def test_endpoint_userinfo_plaintext_query_and_invalid_ports_fail_closed(self):
        for endpoint in ("ws://127.0.0.1:80@evil.example/", "ws://evil.example/",
                         "wss://token@host.example/", "wss://host.example/?token=secret",
                         "ws://127.0.0.1:99999/", "ws://127.0.0.1:bad/",
                         "ws://127.0.0.1/\n", "ws://127.0.0.1\\@evil.example/",
                         "unix:///some/control.sock"):
            with self.subTest(endpoint=endpoint), self.assertRaises(launcher.ConfigError):
                self.validate(endpoint=endpoint)

    def test_valid_tls_and_ipv6_endpoints(self):
        for endpoint in ("wss://host.example/runtime", "ws://[::1]:12345/", "ws://localhost:12345/"):
            self.assertEqual(self.validate(endpoint=endpoint)["endpoint"], endpoint)

    def test_bind_requires_tls_or_explicit_private_transport_opt_in(self):
        with self.assertRaises(launcher.ConfigError):
            self.validate(bind="0.0.0.0")
        self.assertTrue(self.validate(bind="0.0.0.0", allowPrivateHttp=True)["allowPrivateHttp"])
        self.assertIn("tlsKey", self.validate(bind="0.0.0.0", tlsCert="cert.pem", tlsKey="key.pem"))
        with self.assertRaises(launcher.ConfigError):
            self.validate(tlsCert="cert.pem")
        with self.assertRaises(launcher.ConfigError):
            self.validate(allowPrivateHttp="false")
        with self.assertRaises(launcher.ConfigError):
            self.validate(bind="192.168.1.10", allowPrivateHttp=True)
        with self.assertRaises(launcher.ConfigError):
            self.validate(publicUrl="https://phone.example/prefix")

    def test_invalid_port_types_and_bounds(self):
        for port in (True, "8766", 0, 65536, -1):
            with self.subTest(port=port), self.assertRaises(launcher.ConfigError):
                self.validate(port=port)

    def test_unknown_fields_cannot_select_a_command_or_claim_verified_sharing(self):
        for key in ("command", "sharedDesktopVerified", "autoStartEngine", "adminToken"):
            with self.subTest(key=key), self.assertRaises(launcher.ConfigError):
                self.validate(**{key: "forbidden-value"})
        with self.assertRaises(launcher.ConfigError):
            self.validate(mode="managed-runtime")

    def test_bom_and_relative_paths_resolve_against_config_location(self):
        path = self.write_config(self.config(nativeTokenFile="token-path"))
        config = launcher.load_config(path)
        self.assertEqual(config["dataDir"], str(self.folder / "private-data"))
        self.assertEqual(config["nativeTokenFile"], str(self.folder / "token-path"))

    def test_pairing_delegates_local_admin_workflow_and_defaults_to_pinned_account(self):
        config = self.validate(publicUrl="https://phone.example/")
        command = launcher.server_command(config, "pair")
        self.assertIn("--data-dir", command)
        self.assertIn("--public-url", command)
        self.assertNotIn("--follow-account", command)
        self.assertNotIn("--endpoint", command)
        self.assertNotIn("--native-token-file", command)
        self.assertIn("--follow-account", launcher.server_command(config, "pair", follow_account=True))

    def test_proxy_plan_uses_fixed_server_flags_and_preserves_paths_as_argv(self):
        raw = {"proxyBinary": "a folder/codex.exe", "proxySocket": "control folder/a;not-a-command.sock",
               "dataDir": "private-data"}
        config = launcher.validate_config(raw, base_dir=self.folder)
        plan = launcher.build_plan(config)
        command = plan["commands"]["serve"]
        self.assertEqual(plan["transport"], "official-byte-proxy")
        self.assertEqual(plan["desktopSharing"], "unverified")
        self.assertFalse(plan["startsEngine"])
        self.assertNotIn("--endpoint", command)
        self.assertEqual(command[command.index("--proxy-binary") + 1], str(self.folder / "a folder/codex.exe"))
        self.assertEqual(command[command.index("--proxy-socket") + 1], str(self.folder / "control folder/a;not-a-command.sock"))

    def test_proxy_rejects_conflicting_modes_missing_pair_and_shell_shims(self):
        invalid = [self.config(proxyBinary="codex.exe", proxySocket="control.sock"),
                   {"dataDir": "data", "proxyBinary": "codex.exe"},
                   {"dataDir": "data", "proxySocket": "control.sock"},
                   {"dataDir": "data", "proxyBinary": "codex.exe", "proxySocket": "control.sock", "nativeTokenFile": "token"}]
        invalid += [{"dataDir": "data", "proxyBinary": binary, "proxySocket": "control.sock"}
                    for binary in ("codex.cmd", "codex.bat", "wrapper.ps1")]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(launcher.ConfigError):
                launcher.validate_config(value, base_dir=self.folder)

    def test_start_delegates_only_to_owned_bridge_script(self):
        path = self.write_config(self.config())
        with patch.object(launcher, "run_child", return_value=7) as run:
            with patch.object(launcher.SERVER.__class__, "is_file", return_value=True):
                self.assertEqual(launcher.main(["start", "--config", str(path)]), 7)
        command = run.call_args.args[0]
        self.assertEqual(command[:4], [sys.executable, "-B", str(launcher.SERVER), "serve"])

    def test_packaged_start_uses_bundled_server_without_spawning_python(self):
        path = self.write_config(self.config())
        with patch.object(sys, "frozen", True, create=True), patch("native_server.main", return_value=7) as serve:
            with patch.object(launcher, "run_child") as run:
                self.assertEqual(launcher.main(["start", "--config", str(path)]), 7)
            command = launcher.build_plan(launcher.load_config(path))["commands"]["serve"]
        run.assert_not_called()
        self.assertEqual(command[:3], [sys.executable, "--server", "serve"])
        serve.assert_called_once_with(command[2:])

    def test_config_error_does_not_echo_embedded_url_credentials(self):
        path = self.write_config(self.config(endpoint="wss://synthetic-secret@host.example/"))
        error = io.StringIO()
        with contextlib.redirect_stderr(error), patch.object(launcher, "run_child") as run:
            self.assertEqual(launcher.main(["start", "--config", str(path)]), 2)
        run.assert_not_called()
        self.assertNotIn("synthetic-secret", error.getvalue())


if __name__ == "__main__":
    unittest.main()
