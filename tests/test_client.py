"""Optional compiled C# client integration test (requires pythonnet and a MelonLoader DLL)."""

import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import time
import unittest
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
        from ReaveCommunity.Client import CommunityClient, DesktopControls, DesktopInput, Json, Pose, Protocol, Settings
        from System import Action, String
        cls.CommunityClient, cls.DesktopControls, cls.DesktopInput, cls.Json, cls.Pose, cls.Protocol, cls.Settings = CommunityClient, DesktopControls, DesktopInput, Json, Pose, Protocol, Settings
        cls.Action, cls.String = Action, String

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
        process = subprocess.Popen([sys.executable, str(ROOT / "server" / "reave_server.py"), "--host", "127.0.0.1", "--port", str(port), "--token", "secret"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        client = None
        peer = None
        try:
            self.assertIn("listening", process.stdout.readline())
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
            try:
                Environment.SetEnvironmentVariable("REAVE_DESKTOP", None)
                Environment.SetEnvironmentVariable("REAVE_COMMUNITY_ONLY", None)
                settings = self.Settings.Load(str(path), self.Action[self.String](lambda value: None))
                self.assertTrue(settings.DesktopMode)
                self.assertTrue(settings.CommunityOnly)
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

    def test_json_and_proof(self):
        value = self.Json.ParseObject('{"name":"A\\nB","n":1.5,"ok":true}')
        self.assertEqual(self.Protocol.GetString(value, "name"), "A\nB")
        self.assertEqual(self.Protocol.GetDouble(value, "n"), 1.5)
        self.assertEqual(self.Protocol.Proof("secret", "nonce"), hmac.new(b"secret", b"reave-community-v1:nonce", hashlib.sha256).hexdigest())
        self.assertIn('"ok":true', self.Json.Stringify(value))


if __name__ == "__main__":
    unittest.main()
