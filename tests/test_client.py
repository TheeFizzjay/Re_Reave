"""Optional compiled C# client integration test (requires pythonnet and a MelonLoader DLL)."""

import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get("REAVE_TEST_CLIENT") == "1", "set REAVE_TEST_CLIENT=1 and REAVE_MELONLOADER_DLL to run")
class ClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import clr_loader
        import pythonnet
        dotnet = os.environ.get("REAVE_DOTNET_ROOT")
        if not dotnet:
            raise unittest.SkipTest("REAVE_DOTNET_ROOT is not set")
        loader = os.environ.get("REAVE_MELONLOADER_DLL")
        if not loader or not Path(loader).exists():
            raise unittest.SkipTest("REAVE_MELONLOADER_DLL is not set or does not exist")
        pythonnet.load(clr_loader.get_coreclr(dotnet_root=dotnet, runtime_version="3.1"))
        import clr
        clr.AddReference(loader)
        clr.AddReference(str(ROOT / "client" / "ReaveCommunity.Client.dll"))
        from ReaveCommunity.Client import AccountScreen, AccountStorage, CommunityClient, DesktopControls, DesktopInput, GameDiagnostics, Json, Pose, Protocol, Settings
        from System import Action, Array, DateTime, Object, String
        from System.Collections.Generic import Dictionary
        cls.AccountScreen, cls.AccountStorage, cls.CommunityClient, cls.DesktopControls, cls.DesktopInput, cls.GameDiagnostics, cls.Json, cls.Pose, cls.Protocol, cls.Settings = AccountScreen, AccountStorage, CommunityClient, DesktopControls, DesktopInput, GameDiagnostics, Json, Pose, Protocol, Settings
        cls.Action, cls.Array, cls.DateTime, cls.Object, cls.String, cls.Dictionary = Action, Array, DateTime, Object, String, Dictionary

    def port(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    def wait(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate(): return
            time.sleep(0.025)
        self.fail("timed out")

    def send(self, sock, message):
        sock.sendall((json.dumps(message, separators=(",", ":")) + "\n").encode())

    def read(self, sock):
        data = b""
        while not data.endswith(b"\n"):
            chunk = sock.recv(1)
            if not chunk: self.fail("connection closed")
            data += chunk
        return json.loads(data.decode())

    def test_compiled_client_connects_and_relays(self):
        port = self.port()
        process = subprocess.Popen([sys.executable, str(ROOT / "server" / "reave_server.py"), "--host", "127.0.0.1", "--port", str(port), "--token", "secret", "--accounts-db", ":memory:"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        client = None
        peer = None
        try:
            startup = process.stdout.readline()
            while "listening" not in startup and startup:
                startup = process.stdout.readline()
            self.assertIn("listening", startup)
            settings = self.Settings(); settings.Host = "127.0.0.1"; settings.Port = port; settings.Room = "lobby"; settings.Name = "CSharp"; settings.Token = "secret"; settings.AutoConnect = True; settings.SendHz = 10; settings.ReconnectSeconds = 1
            logs = []
            client = self.CommunityClient(settings, self.Action[self.String](lambda value: logs.append(str(value))), self.Action[self.String](lambda value: logs.append(str(value))))
            client.Start()
            self.wait(lambda: client.Connected)
            pose = self.Pose(); pose.Scene = "Dungeon"; pose.X = 1; pose.Y = 2; pose.Z = 3; pose.Qw = 1
            client.UpdatePose(pose)
            peer = socket.create_connection(("127.0.0.1", port), timeout=3); peer.settimeout(3)
            hello = self.read(peer)
            proof = hmac.new(b"secret", ("reave-community-v1:" + hello["nonce"]).encode(), hashlib.sha256).hexdigest()
            self.send(peer, {"type": "join", "protocol": 1, "name": "Python", "room": "lobby", "proof": proof})
            welcome = self.read(peer)
            self.assertEqual(welcome["type"], "welcome")
            self.assertEqual([p["name"] for p in welcome["players"]], ["CSharp"])
            self.wait(lambda: client.PeerCount == 1)
            received = self.read(peer)
            self.assertEqual((received["type"], received["name"], received["x"]), ("pose", "CSharp", 1))
            self.send(peer, {"type": "pose", "scene": "Dungeon", "x": 4, "y": 5, "z": 6, "qw": 1})
            self.wait(lambda: any(p.Name == "Python" and p.HasPose and p.X == 4 for p in client.Snapshot()))
            client.Stop()
            self.assertEqual(self.read(peer)["type"], "left")
            peer.close()
        finally:
            if client is not None: client.Stop()
            if peer is not None: peer.close()
            process.terminate(); process.wait(timeout=5); process.stdout.close()

    def test_vr_client_forwards_through_relay_without_discord_token(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append((self.headers.get("Authorization"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(202); self.end_headers()

            def log_message(self, format, *args):
                pass

        receiver = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=receiver.serve_forever, daemon=True); thread.start()
        port = self.port(); env = os.environ.copy(); env.update({"REAVE_EVENTS_ENABLED": "1", "REAVE_EVENTS_TOKEN": ""})
        process = subprocess.Popen([sys.executable, str(ROOT / "server" / "reave_server.py"), "--host", "127.0.0.1", "--port", str(port), "--events-url", f"http://127.0.0.1:{receiver.server_port}/events", "--online-interval", "0", "--accounts-db", ":memory:"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        client = None
        try:
            startup = process.stdout.readline()
            while "listening" not in startup and startup:
                startup = process.stdout.readline()
            self.assertIn("listening", startup)
            settings = self.Settings(); settings.Host = "127.0.0.1"; settings.Port = port; settings.Name = "VR"; settings.DesktopMode = False; settings.Diagnostics = True
            logs = []
            client = self.CommunityClient(settings, self.Action[self.String](lambda value: logs.append(str(value))), self.Action[self.String](lambda value: logs.append(str(value))))
            for index in range(40):
                client.QueueDiagnostic(self.GameDiagnostics.GameEvent("game_log", "info", "routine startup " + str(index)))
            event = self.GameDiagnostics.GameEvent("game_log", "error", "Trace ID: -826143806_639385065486252530_0 token=hidden", "-826143806_639385065486252530_0")
            client.QueueDiagnostic(event)
            client.Start(); self.wait(lambda: client.Connected)
            self.wait(lambda: any(item[1].get("type") == "game_log" and item[1].get("trace_id") == "-826143806_639385065486252530_0" for item in received))
            game_logs = [item for item in received if item[1].get("type") == "game_log"]
            self.assertEqual(game_logs[0][1].get("trace_id"), "-826143806_639385065486252530_0")
            forwarded = game_logs[0]
            self.assertIsNone(forwarded[0]); self.assertEqual(forwarded[1]["name"], "VR")
            self.assertNotIn("hidden", forwarded[1]["message"])
            self.assertTrue(any("forwarding through the community relay" in line for line in logs))
            self.assertFalse(any("queue is full" in line for line in logs))
        finally:
            if client is not None: client.Stop()
            process.terminate(); process.wait(timeout=5); process.stdout.close()
            receiver.shutdown(); receiver.server_close(); thread.join(timeout=2)

    def test_desktop_movement_and_hands(self):
        pose = self.Pose(); pose.Qw = 1
        controls = self.DesktopControls(); controls.Initialize(pose)
        key = self.DesktopInput(); key.Focused = True; key.W = True
        controls.Update(key, 1)
        self.assertAlmostEqual(controls.Z, 0.3, places=5)  # dt is capped at 0.1 seconds
        key.W = False; key.Three = True
        controls.Update(key, 0.1)
        self.assertEqual(controls.Mode, 3)
        key.Three = False; key.D = True; key.I = True
        controls.Update(key, 0.1)
        self.assertGreater(controls.LeftX, -0.2)
        self.assertGreater(controls.RightZ, 0.4)
        key.D = False; key.I = False; key.Zero = True
        controls.Update(key, 0.1)
        self.assertAlmostEqual(controls.LeftX, -0.2, places=5)
        self.assertAlmostEqual(controls.RightZ, 0.4, places=5)
        key.Zero = False; key.One = True
        controls.Update(key, 0.1)
        self.assertEqual(controls.Mode, 1)
        key.One = False; key.Look = True; key.MouseX = 100; key.MouseY = 100
        controls.Update(key, 0.1)
        key.MouseX = 110; key.MouseY = 105
        controls.Update(key, 0.1)
        self.assertGreater(controls.Yaw, 0)
        self.assertGreater(controls.Pitch, 0)
        camera = controls.CameraPose("Dungeon")
        self.assertTrue(camera.IsValid())
        self.assertAlmostEqual(camera.Qx*camera.Qx + camera.Qy*camera.Qy + camera.Qz*camera.Qz + camera.Qw*camera.Qw, 1, places=5)
        left = controls.HandPose(True, "Dungeon")
        self.assertTrue(left.IsValid())
        self.assertLess(left.Y, controls.Y - 0.3)
        self.assertAlmostEqual(left.Qx, camera.Qx, places=5)
        self.assertAlmostEqual(left.Qy, camera.Qy, places=5)

    def test_desktop_settings_and_environment(self):
        import tempfile
        from System import Environment
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"desktop_mode":true}')
            old = Environment.GetEnvironmentVariable("REAVE_DESKTOP")
            old_community = Environment.GetEnvironmentVariable("REAVE_COMMUNITY_ONLY")
            old_diagnostics = Environment.GetEnvironmentVariable("REAVE_DIAGNOSTICS")
            try:
                Environment.SetEnvironmentVariable("REAVE_DESKTOP", None)
                Environment.SetEnvironmentVariable("REAVE_COMMUNITY_ONLY", None)
                Environment.SetEnvironmentVariable("REAVE_DIAGNOSTICS", None)
                settings = self.Settings.Load(str(path), self.Action[self.String](lambda value: None))
                self.assertTrue(settings.DesktopMode)
                self.assertTrue(settings.CommunityOnly)
                self.assertTrue(settings.Diagnostics)
                Environment.SetEnvironmentVariable("REAVE_DIAGNOSTICS", "0")
                settings = self.Settings.Load(str(path), self.Action[self.String](lambda value: None))
                self.assertFalse(settings.Diagnostics)
                Environment.SetEnvironmentVariable("REAVE_DIAGNOSTICS", None)
                Environment.SetEnvironmentVariable("REAVE_COMMUNITY_ONLY", "0")
                settings = self.Settings.Load(str(path), self.Action[self.String](lambda value: None))
                self.assertFalse(settings.CommunityOnly)
                Environment.SetEnvironmentVariable("REAVE_DESKTOP", "0")
                settings = self.Settings.Load(str(path), self.Action[self.String](lambda value: None))
                self.assertFalse(settings.DesktopMode)
                Environment.SetEnvironmentVariable("REAVE_DESKTOP", "1")
                settings = self.Settings.Load(str(path), self.Action[self.String](lambda value: None))
                self.assertTrue(settings.DesktopMode)
            finally:
                Environment.SetEnvironmentVariable("REAVE_DESKTOP", old)
                Environment.SetEnvironmentVariable("REAVE_COMMUNITY_ONLY", old_community)
                Environment.SetEnvironmentVariable("REAVE_DIAGNOSTICS", old_diagnostics)

    def test_vr_log_reader_captures_current_trace_and_ignores_old_logs(self):
        import tempfile
        from System import Environment
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); log = root / "Latest.log"
            log.write_text("old log should not be forwarded\n", encoding="utf-8")
            old = time.time() - 600; os.utime(log, (old, old))
            events = []
            action = self.Action[self.Dictionary[self.String, self.Object]](lambda value: events.append({str(key): str(value[key]) for key in value.Keys}))
            reader = self.GameDiagnostics(self.Array[self.String]([str(log)]), action, self.DateTime.UtcNow)
            reader.Poll()
            with log.open("a", encoding="utf-8") as output:
                output.write("[17:56] AN ERROR HAS OCCURED AND BEEN SENT TO THE DEVELOPER. Trace ID: -826143806_639385065486252530_0 token=hidden\n")
                output.write("[17:56] INFO ready\n")
                output.write("[17:56] INFO ready\n")
            reader.Poll(); reader.Stop()
            self.assertTrue(any(event.get("trace_id") == "-826143806_639385065486252530_0" and event.get("level") == "error" for event in events))
            self.assertFalse(any("old log" in event.get("message", "") for event in events))
            self.assertFalse(any("hidden" in event.get("message", "") for event in events))
            self.assertEqual(sum("INFO ready" in event.get("message", "") for event in events), 1)

    def test_vr_log_reader_tails_current_startup_and_detects_rotation(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "Latest.log"
            log.write_text("startup before mod initialized\n", encoding="utf-8")
            events = []
            action = self.Action[self.Dictionary[self.String, self.Object]](lambda value: events.append({str(key): str(value[key]) for key in value.Keys}))
            reader = self.GameDiagnostics(self.Array[self.String]([str(log)]), action, self.DateTime.UtcNow.AddMinutes(-1))
            reader.Poll()
            self.assertTrue(any("startup before mod" in event.get("message", "") for event in events))
            events.clear(); log.write_text("new run after rotation\n", encoding="utf-8")
            reader.Poll(); reader.Stop()
            self.assertTrue(any("new run" in event.get("message", "") for event in events))

    def test_vr_diagnostics_filter_xr_noise_and_separate_warnings(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "Latest.log"
            lines = ["[OVRPlugin][INFO] OpenXR initialized for Oculus Quest2"]
            lines += [f"[OVRPlugin][INFO] Name=XR_TEST_EXTENSION_{index} Version=1" for index in range(100)]
            lines += ["[OVRPlugin][INFO] - XR_KHR_D3D11_enable", "[OVRPlugin][INFO] XR_EXT_debug_utils: Version=1",
                      "[OVRPlugin][INFO] XRTextureManager::RequestCreateTexture (texture 123)",
                      "[OVRPlugin][INFO] IVRDeviceCallback_CreateEyeTextureResources (eye 0)",
                      "[OVRPlugin][INFO] RenderTexture::Create (texture 456)"]
            lines += ["[OVRPlugin][INFO] XR session state: FOCUSED",
                      "[20:13:17.503] startup heartbeat", "[20:13:18.503] startup heartbeat",
                      "[OVRPlugin][ERROR] curl: (7) Failed to connect to www.facebook.com port 443 (trimSchemaRequest)",
                      "[OVRPlugin][ERROR] curl: (7) Failed to connect to www.facebook.com port 443 (retry 2)",
                      "[OVRPlugin][ERROR] curl: (6) Could not resolve config.uca.cloud.unity3d.com",
                      "[OVRPlugin][INFO] concatenated ready[OVRPlugin][ERROR] curl: (7) Failed cdp.cloud.unity3d.com",
                      "[OVRPlugin][INFO] XR session state: VISIBLE",
                      "[17:56] AN ERROR HAS OCCURED AND BEEN SENT TO THE DEVELOPER. Trace ID: -826143806_639385065486252530_0"]
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")
            events = []
            action = self.Action[self.Dictionary[self.String, self.Object]](lambda value: events.append({str(key): str(value[key]) for key in value.Keys}))
            reader = self.GameDiagnostics(self.Array[self.String]([str(log)]), action, self.DateTime.UtcNow.AddMinutes(-1))
            reader.Poll(); reader.Stop()
            game = [event for event in events if event.get("type") == "game_log"]
            self.assertEqual(sum(event.get("level") == "warning" for event in game), 3)
            self.assertEqual(sum(event.get("level") == "error" for event in game), 1)
            self.assertEqual(next(event for event in game if event.get("level") == "error")["trace_id"], "-826143806_639385065486252530_0")
            self.assertTrue(all("XRTextureManager" not in event.get("message", "") and "IVRDeviceCallback" not in event.get("message", "") and "Name=XR_" not in event.get("message", "") and "XR_KHR_D3D11" not in event.get("message", "") and "XR_EXT_debug_utils" not in event.get("message", "") for event in events))
            self.assertTrue(all("FOCUSED" not in event.get("message", "") and "VISIBLE" not in event.get("message", "") and "concatenated ready" not in event.get("message", "") for event in game if event.get("level") in {"error", "warning"}))
            self.assertTrue(any("FOCUSED" in event.get("message", "") and event.get("level") == "info" for event in game))
            self.assertEqual(sum("startup heartbeat" in event.get("message", "") for event in game), 1)
            self.assertEqual(sum("facebook.com" in event.get("message", "") for event in events if event.get("type") == "outbound"), 1)

    def test_vr_diagnostics_classify_loader_and_genuine_errors(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "Latest.log"
            log.write_text("[MelonLoader] [WARNING] RemoteAPI is unavailable. Continuing with cached generation settings.\n"
                           "System.Net.Http.HttpRequestException: first attempt\n"
                           "   at MelonLoader.InternalUtils.RemoteAPI.Get()\n"
                           "System.Net.Http.HttpRequestException: second attempt\n"
                           "System.InvalidOperationException: real game failure\n", encoding="utf-8")
            events = []
            action = self.Action[self.Dictionary[self.String, self.Object]](lambda value: events.append({str(key): str(value[key]) for key in value.Keys}))
            reader = self.GameDiagnostics(self.Array[self.String]([str(log)]), action, self.DateTime.UtcNow.AddMinutes(-1))
            reader.Poll(); reader.Stop()
            game = [event for event in events if event.get("type") == "game_log"]
            self.assertEqual([event.get("level") for event in game], ["warning", "warning", "error"])
            self.assertTrue(any("first attempt" in event.get("message", "") for event in game))
            self.assertFalse(any("second attempt" in event.get("message", "") or "at MelonLoader" in event.get("message", "") for event in game))
            self.assertTrue(any("real game failure" in event.get("message", "") and event.get("level") == "error" for event in game))
            self.assertEqual(self.GameDiagnostics.Classify("[OVRPlugin][ERROR] XR_ERROR_FORM_FACTOR_UNAVAILABLE"), "error")
            self.assertEqual(self.GameDiagnostics.Classify("[OVRPlugin][ERROR] curl: (7) Failed to connect to www.facebook.com port 443"), "warning")
            self.assertEqual(self.GameDiagnostics.Classify("Trace ID: unavailable"), "info")

    def test_vr_log_reader_keeps_trace_in_long_unterminated_lines(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "Latest.log"; log.write_bytes(b"")
            events = []
            action = self.Action[self.Dictionary[self.String, self.Object]](lambda value: events.append({str(key): str(value[key]) for key in value.Keys}))
            reader = self.GameDiagnostics(self.Array[self.String]([str(log)]), action, self.DateTime.UtcNow.AddMinutes(-1))
            reader.Poll()
            with log.open("ab") as output:
                output.write(b"x" * 430 + b" Trace ID: -111111111_639385065486252530_0 " + b"x" * 70000 + b" Trace ID: -826143806_639385065486252530_0")
            for _ in range(4): reader.Poll()
            reader.Stop()
            self.assertTrue(any(event.get("trace_id") == "-111111111_639385065486252530_0" and event.get("level") == "error" for event in events))
            self.assertTrue(any(event.get("trace_id") == "-826143806_639385065486252530_0" and event.get("level") == "error" for event in events))
            backfill = Path(directory) / "Player.log"
            backfill.write_bytes(b"x" * 70000 + b" Trace ID: -222222222_639385065486252530_0")
            events.clear()
            reader = self.GameDiagnostics(self.Array[self.String]([str(backfill)]), action, self.DateTime.UtcNow.AddMinutes(-1))
            reader.Poll(); reader.Poll(); reader.Stop()
            self.assertTrue(any(event.get("trace_id") == "-222222222_639385065486252530_0" and event.get("level") == "error" for event in events))

    def test_vr_log_reader_preserves_utf8_across_reads(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "Latest.log"; log.write_bytes(b"")
            events = []
            action = self.Action[self.Dictionary[self.String, self.Object]](lambda value: events.append({str(key): str(value[key]) for key in value.Keys}))
            reader = self.GameDiagnostics(self.Array[self.String]([str(log)]), action, self.DateTime.UtcNow.AddMinutes(-1))
            reader.Poll()
            with log.open("ab") as output: output.write(b"x" * 32766 + b"\n\xe2")
            reader.Poll()
            with log.open("ab") as output: output.write(b"\x82\xac ready\n")
            reader.Poll(); reader.Stop()
            self.assertTrue(any("€ ready" in event.get("message", "") and "�" not in event.get("message", "") for event in events))

    def test_vr_diagnostics_sanitize_without_losing_trace(self):
        text = r"C:\Users\Jay\Reave\Player.log token=secret https://example.test/private?key=hidden 203.0.113.4 @here Trace ID: -826143806_639385065486252530_0"
        result = self.GameDiagnostics.Sanitize(text)
        self.assertIn(r"C:\Users\<user>\Reave\Player.log", result)
        self.assertIn("token=[REDACTED]", result)
        self.assertIn("https://example.test/[path-redacted]", result)
        self.assertIn("[IP]", result)
        self.assertIn("@ here", result)
        self.assertIn("-826143806_639385065486252530_0", result)
        self.assertNotIn("secret", result)
        self.assertNotIn("hidden", result)
        self.assertNotIn("hidden", self.GameDiagnostics.Sanitize('REAVE_EVENTS_TOKEN=hidden {"token":"hidden"}'))
        self.assertNotIn("account-secret", self.GameDiagnostics.Sanitize('session=account-secret link_code=ABCDE-FGHIJ'))

    def test_account_screen_validation_masking_and_local_session(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.json"
            storage = self.AccountStorage(str(path), "127.0.0.1", 7777)
            storage.Save("Jay", "saved-session-token")
            self.assertIn("Jay", path.read_text())
            self.assertNotIn("password", path.read_text())
            restored = self.AccountStorage(str(path), "127.0.0.1", 7777)
            self.assertEqual(restored.Username, "Jay")
            self.assertEqual(restored.Session, "saved-session-token")
            self.assertEqual(self.AccountStorage(str(path), "other-host", 7777).Session, "")
            screen = self.AccountScreen(None, restored)
            self.assertTrue(screen.Visible)
            screen.Click("switch")
            self.assertEqual(screen.Mode, "register")
            screen.SetField("username", "Jay")
            screen.SetField("password", "correct horse")
            screen.SetField("confirm", "wrong")
            screen.Submit("register")
            self.assertTrue(screen.Error)
            self.assertIn("do not match", screen.Message)
            self.assertTrue(any(item.Id == "password" and "*" in item.Text and "correct" not in item.Text for item in screen.Items()))
            screen.SetField("confirm", "correct horse")
            screen.Click("remember")
            self.assertFalse(screen.Remember)
            self.assertFalse(path.exists())

    def test_compiled_client_account_register_link_and_resume(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            port = self.port(); database = Path(directory) / "accounts.sqlite3"; session = Path(directory) / "session.json"
            env = os.environ.copy(); env["REAVE_EVENTS_ENABLED"] = "0"
            process = subprocess.Popen([sys.executable, str(ROOT / "server" / "reave_server.py"), "--host", "127.0.0.1", "--port", str(port), "--accounts-db", str(database)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
            client = None
            try:
                startup = process.stdout.readline()
                while "listening" not in startup and startup:
                    startup = process.stdout.readline()
                self.assertIn("listening", startup)
                settings = self.Settings(); settings.Host = "127.0.0.1"; settings.Port = port; settings.Name = "Guest"; settings.Diagnostics = False
                client = self.CommunityClient(settings, self.Action[self.String](lambda value: None), self.Action[self.String](lambda value: None))
                storage = self.AccountStorage(str(session), "127.0.0.1", port)
                screen = self.AccountScreen(client, storage); client.Start(); self.wait(lambda: client.Connected)
                screen.Click("switch"); screen.SetField("username", "Jay"); screen.SetField("password", "correct horse"); screen.SetField("confirm", "correct horse"); screen.Click("register")
                def registered(): screen.Poll(); return screen.SignedIn
                self.wait(registered)
                self.assertEqual(screen.Username, "Jay")
                self.assertTrue(session.exists())
                screen.Click("discord")
                def code_ready(): screen.Poll(); return len(screen.LinkCode) > 0
                self.wait(code_ready)
                link_peer = socket.create_connection(("127.0.0.1", port), timeout=3); link_peer.settimeout(3)
                try:
                    hello = self.read(link_peer)
                    self.send(link_peer, {"type": "discord_link", "code": screen.LinkCode, "discord_id": "123456789012345678", "discord_name": "Jay#1234"})
                    self.assertTrue(self.read(link_peer)["ok"])
                finally:
                    link_peer.close()
                screen.Click("refresh")
                def linked(): screen.Poll(); return len(screen.DiscordId) > 0
                self.wait(linked)
                self.assertEqual(screen.DiscordName, "Jay#1234")
                client.Stop(); client = None
                client = self.CommunityClient(settings, self.Action[self.String](lambda value: None), self.Action[self.String](lambda value: None))
                restored = self.AccountScreen(client, self.AccountStorage(str(session), "127.0.0.1", port)); client.Start()
                def resumed(): restored.Poll(); return restored.SignedIn
                self.wait(resumed)
                self.assertEqual(restored.Username, "Jay")
                self.assertEqual(restored.DiscordId, "123456789012345678")
                self.assertFalse(restored.Visible)
            finally:
                if client is not None: client.Stop()
                process.terminate(); process.wait(timeout=5); process.stdout.close()

    def test_json_and_proof(self):
        value = self.Json.ParseObject('{"name":"A\\nB","n":1.5,"ok":true}')
        self.assertEqual(self.Protocol.GetString(value, "name"), "A\nB")
        self.assertEqual(self.Protocol.GetDouble(value, "n"), 1.5)
        self.assertEqual(self.Protocol.Proof("secret", "nonce"), hmac.new(b"secret", b"reave-community-v1:nonce", hashlib.sha256).hexdigest())
        self.assertIn('"ok":true', self.Json.Stringify(value))


if __name__ == "__main__":
    unittest.main()
