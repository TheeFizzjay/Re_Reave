"""Tests for the process-local Windows desktop launcher (no game or network required)."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("reave_desktop_launcher", ROOT / "client" / "desktop_launcher.py")
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


class DesktopLauncherTests(unittest.TestCase):
    def archive(self, root, entries=None):
        path = root / "runtime.zip"
        if entries is None:
            entries = {
                "puppetxr-0.2.0-windows-x64/bin/puppetxr.dll": b"fake native runtime",
                "puppetxr-0.2.0-windows-x64/share/openxr/1/puppetxr.json": json.dumps({
                    "file_format_version": "1.0.0", "runtime": {"name": "puppetxr", "library_path": "../../../bin/puppetxr.dll"}
                }).encode(),
                "puppetxr-0.2.0-windows-x64/share/doc/puppetxr/LICENSE": b"MIT license",
            }
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        return path

    def test_config_matches_bundled_json(self):
        bundled = json.loads((ROOT / "client" / "desktop-runtime.json").read_text())
        self.assertEqual(bundled, launcher.DEFAULT_CONFIG)
        self.assertEqual(bundled["device"], "quest2")
        self.assertEqual(bundled["runtime_name"], "Oculus")
        self.assertTrue(bundled["accept_time_zero"])
        self.assertTrue(bundled["discover_before_running"])

    def test_verified_archive_installs_without_network(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = self.archive(root)
            destination = root / "installed"
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            with patch.object(launcher, "SHA256", digest), patch.object(launcher, "download", side_effect=AssertionError("unexpected network")):
                manifest = launcher.install(destination, archive)
                self.assertEqual(manifest, destination / launcher.RUNTIME_MANIFEST)
                self.assertTrue(launcher.installed(destination))
                self.assertEqual((destination / launcher.RUNTIME_DLL).read_bytes(), b"fake native runtime")
                self.assertEqual((destination / "share/doc/puppetxr/LICENSE").read_bytes(), b"MIT license")
                self.assertEqual(launcher.install(destination), manifest)

    def test_bad_checksum_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = self.archive(Path(temp))
            with self.assertRaisesRegex(launcher.LauncherError, "SHA-256 mismatch"):
                launcher.verify(archive)

    def test_nonempty_destination_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = self.archive(root)
            destination = root / "installed"
            destination.mkdir()
            existing = destination / "important.txt"
            existing.write_bytes(b"keep")
            with self.assertRaisesRegex(launcher.LauncherError, "not empty"):
                launcher.extract(archive, destination)
            self.assertEqual(existing.read_bytes(), b"keep")

    def test_archive_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = self.archive(root, {"../outside": b"bad"})
            with self.assertRaisesRegex(launcher.LauncherError, "Unsafe path"):
                launcher.extract(archive, root / "installed")
            self.assertFalse((root / "outside").exists())

    def test_archive_rejects_manifest_outside_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            outside = root / "outside.dll"
            outside.write_bytes(b"outside")
            archive = self.archive(root, {
                "bin/puppetxr.dll": b"inside",
                "share/openxr/1/puppetxr.json": json.dumps({"file_format_version": "1.0.0", "runtime": {"library_path": str(outside)}}).encode(),
            })
            with self.assertRaisesRegex(launcher.LauncherError, "inside the archive"):
                launcher.extract(archive, root / "installed")

    def test_archive_rejects_wrong_runtime_library(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = self.archive(root, {
                "bin/puppetxr.dll": b"expected",
                "bin/other.dll": b"wrong",
                "share/openxr/1/puppetxr.json": json.dumps({"file_format_version": "1.0.0", "runtime": {"library_path": "../../../bin/other.dll"}}).encode(),
            })
            with self.assertRaisesRegex(launcher.LauncherError, "does not point to bin/puppetxr.dll"):
                launcher.extract(archive, root / "installed")

    def test_dry_run_is_process_local_and_passes_game_arguments(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            game = root / "Reave.exe"
            game.write_bytes(b"fake")
            output = io.StringIO()
            with contextlib.redirect_stdout(output), patch.dict(os.environ, {"REAVE_RUNTIME_DIR": str(root / "runtime")}, clear=False):
                code = launcher.main(["--game", str(game), "--dry-run", "--no-stereo", "--", "-screen-fullscreen", "0"])
            text = output.getvalue()
            self.assertEqual(code, 0)
            self.assertIn("XR_RUNTIME_JSON=" + str(root / "runtime" / launcher.RUNTIME_MANIFEST), text)
            self.assertIn("REAVE_DESKTOP=1", text)
            self.assertIn("-no-stereo-rendering", text)
            self.assertIn("-screen-fullscreen 0", text)

    def test_flat_mode_does_not_select_runtime(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            game = root / "Reave.exe"
            game.write_bytes(b"fake")
            output = io.StringIO()
            with contextlib.redirect_stdout(output), patch.dict(os.environ, {"XR_RUNTIME_JSON": "old", "REAVE_DESKTOP_RUNTIME": "old"}, clear=False):
                code = launcher.main(["--game", str(game), "--flat", "--dry-run"])
            self.assertEqual(code, 0)
            self.assertIn("flat Unity fallback", output.getvalue())
            self.assertNotIn("XR_RUNTIME_JSON=", output.getvalue())
            env = launcher.environment(flat=True)
            self.assertNotIn("XR_RUNTIME_JSON", env)
            self.assertNotIn("REAVE_DESKTOP_RUNTIME", env)

    def test_game_directory_detection(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            game = root / "Reave-Win64-Shipping.exe"
            game.write_bytes(b"fake")
            self.assertEqual(launcher.find_game(str(root)), game)


if __name__ == "__main__":
    unittest.main()
