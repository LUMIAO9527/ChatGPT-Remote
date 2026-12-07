"""Windows desktop startup argument and loopback ownership regressions."""

import hashlib
import os
from pathlib import Path
import socket
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from native_desktop_host import WrapperError, app_server_command, owns_listener


ENDPOINT = "ws://127.0.0.1:18800"
TOKEN = "synthetic-host-capability"
DESKTOP_FLAGS = ["-c", "features.code_mode_host=true", "app-server",
                 "--analytics-default-enabled", "-c", 'mcp.name="my integration"']


class DesktopHostTests(unittest.TestCase):
    def test_official_setup_commands_keep_their_arguments_and_stdio(self):
        for flags in (["--startup-oauth"], ["--print-startup-config", "--startup-sign-out"],
                      ["--startup-oauth", "--startup-client-info", '{"name":"desktop"}']):
            with self.subTest(flags=flags):
                arguments = DESKTOP_FLAGS + flags
                self.assertEqual(app_server_command(arguments, ENDPOINT, TOKEN), ("setup", arguments))

    def test_shared_server_changes_only_the_transport(self):
        expected = DESKTOP_FLAGS + ["--listen", ENDPOINT, "--ws-auth", "capability-token",
                                    "--ws-token-sha256", hashlib.sha256(TOKEN.encode()).hexdigest()]
        for listen in ([], ["--stdio"], ["--listen=stdio://"], ["--listen", "stdio://"]):
            self.assertEqual(app_server_command(DESKTOP_FLAGS + listen, ENDPOINT, TOKEN), ("serve", expected))
            self.assertNotIn(TOKEN, expected)

    def test_duplicate_transport_and_non_startup_commands_are_rejected(self):
        for extra in (["--listen", "ws://127.0.0.1:9000"], ["--listen=stdio://", "--stdio"],
                      ["--ws-token-file", "unexpected"], ["daemon", "start"], ["-c"]):
            with self.subTest(extra=extra), self.assertRaises(WrapperError):
                app_server_command(DESKTOP_FLAGS + extra, ENDPOINT, TOKEN)

    @unittest.skipUnless(os.name == "nt", "Windows TCP owner table")
    def test_listener_must_belong_to_the_exact_pid(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            self.assertTrue(owns_listener(os.getpid(), port))
            self.assertFalse(owns_listener(os.getpid() + 1, port))
