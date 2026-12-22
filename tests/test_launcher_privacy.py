"""Windows community-only policy and game log forwarding tests (no Windows game needed)."""

import base64
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("reave_privacy_launcher", ROOT / "client" / "desktop_launcher.py")
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


class CaptureSender:
    enabled = True

    def __init__(self):
        self.events = []

    def emit(self, event):
        event = dict(event)
        if "message" in event:
            event["message"] = launcher.redact(event["message"])
        self.events.append(event)


class LauncherPrivacyTests(unittest.TestCase):
    def test_community_only_is_default_and_opt_out_is_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            game = Path(directory) / "Reave.exe"
            game.write_bytes(b"fake")
            for flags, expected in (([], "1"), (["--allow-internet"], "0")):
                output = io.StringIO()
                with contextlib.redirect_stdout(output), patch.object(launcher, "configure_firewall", side_effect=AssertionError("dry-run changed firewall")):
                    code = launcher.main(["--game", str(game), "--dry-run", *flags])
                self.assertEqual(code, 0)
                self.assertIn("REAVE_COMMUNITY_ONLY=" + expected, output.getvalue())

    def test_default_launch_never_touches_firewall_or_requires_admin(self):
        game = Path("Reave.exe")
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(launcher.os, "name", "nt"), \
                patch.object(launcher, "find_game", return_value=game), \
                patch.object(launcher, "configure_firewall", side_effect=AssertionError("default launch changed firewall")), \
                patch.object(launcher.subprocess, "call", return_value=0) as call:
            self.assertEqual(launcher.main(["--flat", "--no-log-forwarding"]), 0)
        self.assertIn("unchanged by this launch; no Administrator required", output.getvalue())
        self.assertEqual(call.call_args.kwargs["env"]["REAVE_DIAGNOSTICS"], "0")
        self.assertEqual(call.call_args.kwargs["env"]["REAVE_COMMUNITY_ONLY"], "1")

    def test_explicit_firewall_option_is_opt_in(self):
        game = Path("Reave.exe")
        with contextlib.redirect_stdout(io.StringIO()), patch.object(launcher.os, "name", "nt"), \
                patch.object(launcher, "find_game", return_value=game), \
                patch.object(launcher, "configure_firewall", return_value=[]) as configure, \
                patch.object(launcher.subprocess, "call", return_value=0):
            self.assertEqual(launcher.main(["--flat", "--community-only", "--no-log-forwarding"]), 0)
        configure.assert_called_once_with(game, remove=False)

    def test_firewall_rules_target_game_and_crash_handler_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game = root / "Reave.exe"
            crash = root / "UnityCrashHandler64.exe"
            game.write_bytes(b"fake"); crash.write_bytes(b"fake")
            rules = launcher.firewall_rules(game)
            self.assertEqual([Path(rule["program"]).name for rule in rules], ["Reave.exe", "UnityCrashHandler64.exe"])
            self.assertTrue(all(rule["name"].startswith(launcher.FIREWALL_PREFIX) for rule in rules))
            self.assertEqual(rules, launcher.firewall_rules(game))
            with patch.object(launcher, "powershell", return_value=subprocess.CompletedProcess([], 0, "", "")) as command:
                launcher.firewall_apply(rules)
            script = command.call_args.args[0]
            self.assertIn("-Direction Outbound -Action Block", script)
            self.assertIn("-RemoteAddress Internet", script)
            self.assertIn("Get-NetFirewallApplicationFilter", script)
            self.assertIn("Get-NetFirewallAddressFilter", script)

    def test_firewall_scripts_preserve_singleton_and_string_parameters(self):
        game = {"name": "Reave Community block Internet abc", "program": r"C:\Program Files\Reave\Reave.exe"}
        crash = {"name": "Reave Community block Internet def", "program": r"C:\Program Files\Reave\UnityCrashHandler64.exe"}
        for rules in ([game], [game, crash]):
            with patch.object(launcher, "powershell", return_value=subprocess.CompletedProcess([], 0, "REAVE_FIREWALL_NONE", "")) as command:
                self.assertEqual(launcher.firewall_state(rules), "none")
            state = command.call_args.args[0]
            with patch.object(launcher, "powershell", return_value=subprocess.CompletedProcess([], 0, "", "")) as command:
                launcher.firewall_apply(rules)
            apply = command.call_args.args[0]
            with patch.object(launcher, "powershell", return_value=subprocess.CompletedProcess([], 0, "", "")) as command:
                launcher.firewall_apply(rules, remove=True)
            remove = command.call_args.args[0]
            for script in (state, apply, remove):
                data = script.split("FromBase64String('", 1)[1].split("')", 1)[0]
                self.assertEqual(json.loads(base64.b64decode(data)), {"rules": rules})
                self.assertIn("$items=@($payload.rules)", script)
                self.assertIn("$name=[string]$item.name", script)
                self.assertIn("-DisplayName $name", script)
                self.assertNotIn("-DisplayName $item.name", script)
                self.assertIn("$ProgressPreference='SilentlyContinue'", script)
            for script in (state, apply):
                self.assertIn("$program=[string]$item.program", script)
                self.assertNotIn("-Program $item.program", script)
            self.assertIn("-Program $program", apply)

    def test_powershell_clixml_errors_are_readable(self):
        output = '''#< CLIXML
<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04"><Obj S="progress"><MS><AV>Preparing modules for first use.</AV></MS></Obj><S S="Error">New-NetFirewallRule : Cannot process argument transformation on parameter 'DisplayName'. Cannot convert value to type _x000D__x000A_</S><S S="Error">System.String._x000D__x000A_</S><S S="Error">At line:1 char:696_x000D__x000A_</S><S S="Error">+ New-NetFirewallRule -DisplayName $item.name_x000D__x000A_</S></Objs>'''
        detail = launcher.powershell_detail(subprocess.CompletedProcess([], 1, "", output))
        self.assertIn("Cannot process argument transformation", detail)
        self.assertIn("System.String.", detail)
        self.assertNotIn("CLIXML", detail)
        self.assertNotIn("Preparing modules", detail)
        self.assertNotIn("At line:", detail)
        self.assertNotIn("$item.name", detail)
        self.assertEqual(launcher.powershell_detail(subprocess.CompletedProcess([], 1, "", "plain error")), "plain error")

    def test_setup_firewall_does_not_launch_game_or_simulator(self):
        game = Path("Reave.exe")
        runtime = Path("runtime")
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(launcher.os, "name", "nt"), \
                patch.object(launcher, "find_game", return_value=game), \
                patch.object(launcher, "runtime_directory", return_value=runtime), \
                patch.object(launcher, "configure_firewall") as configure, \
                patch.object(launcher, "install", side_effect=AssertionError("setup must not download puppetxr")), \
                patch.object(launcher.subprocess, "call", side_effect=AssertionError("setup must not launch Reave")):
            self.assertEqual(launcher.main(["--setup-firewall"]), 0)
        configure.assert_called_once_with(game, remove=False)
        self.assertIn("installed and verified", output.getvalue())

    def test_firewall_verification_is_fail_closed(self):
        game = Path("Reave.exe")
        with patch.object(launcher.os, "name", "nt"), patch.object(launcher, "firewall_state", side_effect=["none", "unknown"]), patch.object(launcher, "firewall_apply"):
            with self.assertRaisesRegex(launcher.LauncherError, "verification failed"):
                launcher.configure_firewall(game)
        with patch.object(launcher.os, "name", "nt"), patch.object(launcher, "firewall_state", side_effect=["all", "none"]), patch.object(launcher, "firewall_apply") as apply:
            launcher.configure_firewall(game, remove=True)
            apply.assert_called_once()
            self.assertTrue(apply.call_args.kwargs["remove"])
        with patch.object(launcher.os, "name", "nt"), patch.object(launcher, "firewall_state", side_effect=["all", "unknown"]), patch.object(launcher, "firewall_apply"):
            with self.assertRaisesRegex(launcher.LauncherError, "removal could not be verified"):
                launcher.configure_firewall(game, remove=True)

    def test_game_log_forwarding_captures_errors_and_trace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game = root / "Reave.exe"
            game.write_bytes(b"fake")
            log = root / "MelonLoader" / "Latest.log"
            log.parent.mkdir()
            sender = CaptureSender()
            forwarder = launcher.LogForwarder(game, sender)
            log.write_text("[17:56:12] ERROR Trace ID: -1050598968_639335013722179822_0 token=hidden\nINFO ready\n", encoding="utf-8")
            forwarder.scan(); forwarder.flush()
            self.assertTrue(any(event["type"] == "error" and event.get("trace_id") == "-1050598968_639335013722179822_0" for event in sender.events))
            self.assertTrue(any(event["type"] == "game_log" and "INFO ready" in event["message"] for event in sender.events))
            self.assertNotIn("hidden", str(sender.events))
            forwarder.add("Analytics sent to developer https://example.test/private?key=secret", "Latest.log")
            forwarder.flush()
            self.assertTrue(any(event["type"] == "outbound" and "example.test" in event["message"] for event in sender.events))

    def test_game_log_forwarding_filters_xr_noise_and_classifies_warnings(self):
        sender = CaptureSender()
        forwarder = launcher.LogForwarder(Path("Reave.exe"), sender)
        for index in range(100):
            forwarder.add(f"[OVRPlugin][INFO] Name=XR_TEST_EXTENSION_{index} Version=1", "Latest.log")
        forwarder.add("[OVRPlugin][INFO] - XR_KHR_D3D11_enable", "Latest.log")
        forwarder.add("[OVRPlugin][INFO] XR_EXT_debug_utils: Version=1", "Latest.log")
        forwarder.add("[OVRPlugin][INFO] XRTextureManager::RequestCreateTexture (texture 123)", "Latest.log")
        forwarder.add("[OVRPlugin][INFO] IVRDeviceCallback_CreateEyeTextureResources (eye 0)", "Latest.log")
        forwarder.add("[OVRPlugin][INFO] XR session state: FOCUSED", "Latest.log")
        forwarder.add("[20:13:17.503] startup heartbeat", "Latest.log")
        forwarder.add("[20:13:18.503] startup heartbeat", "Latest.log")
        forwarder.add("[OVRPlugin][ERROR] curl: (7) Failed to connect to www.facebook.com port 443 (trimSchemaRequest)", "Latest.log")
        forwarder.add("[OVRPlugin][ERROR] curl: (7) Failed to connect to www.facebook.com port 443 (retry 2)", "Latest.log")
        forwarder.add_raw(b"[OVRPlugin][INFO] concatenated ready[OVRPlugin][ERROR] curl: (7) Failed cdp.cloud.unity3d.com", "Latest.log")
        forwarder.add("[OVRPlugin][INFO] XR session state: VISIBLE", "Latest.log")
        forwarder.add("[17:56] AN ERROR HAS OCCURED AND BEEN SENT TO THE DEVELOPER. Trace ID: -826143806_639385065486252530_0", "Latest.log")
        forwarder.flush()
        warnings = [event for event in sender.events if event.get("level") == "warning"]
        errors = [event for event in sender.events if event.get("type") == "error"]
        self.assertEqual(len(warnings), 2)
        self.assertIn("facebook.com", warnings[0]["message"])
        self.assertNotIn("FOCUSED", warnings[0]["message"])
        self.assertNotIn("concatenated ready", warnings[1]["message"])
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["trace_id"], "-826143806_639385065486252530_0")
        self.assertFalse(any("Name=XR_" in event.get("message", "") or "XRTextureManager" in event.get("message", "") or "IVRDeviceCallback" in event.get("message", "") or "XR_KHR_D3D11" in event.get("message", "") or "XR_EXT_debug_utils" in event.get("message", "") for event in sender.events))
        self.assertEqual(sum("facebook.com" in event.get("message", "") for event in sender.events if event.get("type") == "outbound"), 1)
        self.assertTrue(any("FOCUSED" in event.get("message", "") and event.get("level") == "info" for event in sender.events))
        self.assertEqual(sum("startup heartbeat" in event.get("message", "") for event in sender.events), 1)

    def test_game_log_forwarding_suppresses_repeated_loader_stack(self):
        sender = CaptureSender()
        forwarder = launcher.LogForwarder(Path("Reave.exe"), sender)
        forwarder.add("[MelonLoader] [WARNING] RemoteAPI is unavailable. Continuing with cached generation settings.", "Latest.log")
        forwarder.add("System.Net.Http.HttpRequestException: first attempt", "Latest.log")
        forwarder.add("   at MelonLoader.InternalUtils.RemoteAPI.Get()", "Latest.log")
        forwarder.add("System.Net.Http.HttpRequestException: second attempt", "Latest.log")
        forwarder.add("System.InvalidOperationException: real game failure", "Latest.log")
        forwarder.flush()
        warnings = [event for event in sender.events if event.get("type") == "game_log" and event.get("level") == "warning"]
        self.assertEqual(len(warnings), 2)
        self.assertTrue(any("first attempt" in event["message"] for event in warnings))
        self.assertFalse(any("second attempt" in event.get("message", "") or "at MelonLoader" in event.get("message", "") for event in sender.events))
        self.assertTrue(any(event.get("type") == "error" and "real game failure" in event["message"] for event in sender.events))
        self.assertEqual(launcher.classify_game_line("[OVRPlugin][ERROR] XR_ERROR_FORM_FACTOR_UNAVAILABLE"), "error")
        self.assertEqual(launcher.classify_game_line("Trace ID: unavailable"), "info")

    def test_log_rotation_restarts_at_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game = root / "Reave.exe"; game.write_bytes(b"fake")
            log = root / "MelonLoader" / "Latest.log"; log.parent.mkdir()
            log.write_text("old log that should not be forwarded\n", encoding="utf-8")
            sender = CaptureSender()
            forwarder = launcher.LogForwarder(game, sender)
            forwarder.start(); forwarder.stop()
            log.write_text("new run\n", encoding="utf-8")
            forwarder.scan(); forwarder.flush()
            self.assertTrue(any("new run" in event.get("message", "") for event in sender.events))
            self.assertFalse(any("old log" in event.get("message", "") for event in sender.events))

    def test_redaction_keeps_useful_context(self):
        text = "C:\\Users\\Jay\\Reave\\Player.log token=secret https://example.test/path?key=hidden 203.0.113.4 @here"
        result = launcher.redact(text)
        self.assertIn("C:\\Users\\<user>\\Reave\\Player.log", result)
        self.assertNotIn("secret", result)
        self.assertNotIn("hidden", result)
        self.assertIn("https://example.test/[path-redacted]", result)
        self.assertIn("[IP]", result)
        self.assertIn("@ here", result)

    def test_local_events_need_no_token_and_remote_requires_one(self):
        self.assertTrue(launcher.EventSender("http://127.0.0.1:8787/events", "").enabled)
        self.assertTrue(launcher.EventSender("http://[::1]:8787/events", "").enabled)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(launcher.EventSender("https://example.test/events", "").enabled)
        self.assertTrue(launcher.EventSender("https://example.test/events", "secret").enabled)
        self.assertFalse(launcher.EventSender("http://127.0.0.1:8787/events", "", enabled=False).enabled)

    def test_missing_channels_response_is_actionable(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(self.headers.get("Authorization"))
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(202); self.end_headers()
                self.wfile.write(b'{"ok":true,"missing_channels":["game-logs"]}')

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        output = io.StringIO()
        try:
            with contextlib.redirect_stderr(output):
                sender = launcher.EventSender(f"http://127.0.0.1:{server.server_port}/events", "")
                sender.start(); sender.emit({"type": "game_log", "message": "test"}); sender.close()
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)
        self.assertEqual(received, [None])
        self.assertIn("!setupupdate", output.getvalue())
        self.assertIn("game-logs", output.getvalue())

    def test_launcher_event_sender_uses_bearer_and_redacts(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append((self.headers.get("Authorization"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(202); self.end_headers()

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            sender = launcher.EventSender(f"http://127.0.0.1:{server.server_port}/events", "private-event-token")
            sender.start(); sender.emit({"type": "game_log", "source": "game", "message": "token=hidden"}); sender.close()
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)
        self.assertEqual(received[0][0], "Bearer private-event-token")
        self.assertNotIn("hidden", received[0][1]["message"])
        self.assertNotIn("private-event-token", str(received[0][1]))


if __name__ == "__main__":
    unittest.main()
