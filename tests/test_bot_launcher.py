"""GitHub updater, launcher, and private token tests; no network is used."""

import base64
import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from discord_bot import launcher


class FakeGitHub:
    def __init__(self, files, *, extra=None, corrupt=None):
        self.files = files
        self.extra = extra or []
        self.corrupt = corrupt or set()
        self.requests = []

    def __call__(self, request, timeout=8):
        url = request.full_url
        self.requests.append(url)
        if "/git/trees/" in url:
            tree = []
            for path, (data, mode) in self.files.items():
                tree.append({"path": path, "type": "blob", "mode": mode, "sha": launcher.git_blob_hash(data), "size": len(data)})
            tree.extend(self.extra)
            return io.BytesIO(json.dumps({"tree": tree, "truncated": False}).encode())
        if "/git/blobs/" in url:
            sha = url.rsplit("/", 1)[1]
            for data, _ in self.files.values():
                if launcher.git_blob_hash(data) == sha:
                    value = b"corrupt" if sha in self.corrupt else data
                    return io.BytesIO(json.dumps({"sha": sha, "encoding": "base64", "content": base64.b64encode(value).decode()}).encode())
        raise urllib.error.URLError("not found")


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def files(self, bot=b"new bot\n", requirements=b"discord.py>=2.4,<3\n", **others):
        result = {"discord_bot/bot.py": (bot, "100644"), "discord_bot/requirements.txt": (requirements, "100644")}
        result.update(others)
        return result

    def test_managed_paths_are_whitelisted(self):
        self.assertEqual(launcher.managed_path("discord_bot/features.py"), "features.py")
        self.assertEqual(launcher.managed_path("discord_bot/automod.py"), "automod.py")
        self.assertEqual(launcher.managed_path("discord_bot/gateway_diagnostics.py"), "gateway_diagnostics.py")
        self.assertIsNone(launcher.managed_path("discord_bot/level_roles.py"))
        self.assertEqual(launcher.managed_path("discord_bot/start-termux.sh"), "start-termux.sh")
        for path in ("client/Assembly.cs", "discord_bot/.env", "discord_bot/data/community.sqlite3", "discord_bot/.venv/python", "discord_bot/__pycache__/bot.pyc", "discord_bot/../escape.py", "discord_bot/a\\b.py", "discord_bot/config.json"):
            self.assertIsNone(launcher.managed_path(path))

    def test_update_downloads_only_changed_bot_files_and_preserves_local_data(self):
        (self.root / "bot.py").write_bytes(b"local custom bot\n")
        (self.root / "requirements.txt").write_bytes(b"discord.py>=2.4,<3\n")
        (self.root / ".env").write_text("DISCORD_TOKEN=private\n")
        (self.root / "data").mkdir()
        (self.root / "data" / "community.sqlite3").write_bytes(b"database")
        remote = self.files(**{"discord_bot/features.py": (b"features\n", "100644"), "discord_bot/start-bot.sh": (b"#!/bin/sh\n", "100755")})
        github = FakeGitHub(remote, extra=[{"path": "client/GameAssembly.dll", "type": "blob", "mode": "100644", "sha": "a" * 40},
                                           {"path": "discord_bot/data/private.py", "type": "blob", "mode": "100644", "sha": "b" * 40},
                                           {"path": "discord_bot/link.py", "type": "blob", "mode": "120000", "sha": "c" * 40}])
        changed = launcher.update(self.root, opener=github)
        self.assertEqual(set(changed), {"bot.py", "features.py", "start-bot.sh"})
        self.assertEqual((self.root / "bot.py").read_bytes(), b"new bot\n")
        self.assertEqual((self.root / "features.py").read_bytes(), b"features\n")
        self.assertEqual((self.root / ".env").read_text(), "DISCORD_TOKEN=private\n")
        self.assertEqual((self.root / "data" / "community.sqlite3").read_bytes(), b"database")
        backups = list((self.root / ".update-backups").glob("*/bot.py"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b"local custom bot\n")
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE((self.root / "start-bot.sh").stat().st_mode), 0o755)
        self.assertFalse(any(launcher.git_blob_hash(b"discord.py>=2.4,<3\n") in url for url in github.requests))
        self.assertEqual(launcher.update(self.root, opener=github), [])

    def test_check_only_does_not_download_or_change_files(self):
        (self.root / "bot.py").write_bytes(b"old\n")
        (self.root / "requirements.txt").write_bytes(b"discord.py>=2.4,<3\n")
        github = FakeGitHub(self.files())
        changed = launcher.update(self.root, check=True, opener=github)
        self.assertEqual(changed, ["bot.py"])
        self.assertEqual((self.root / "bot.py").read_bytes(), b"old\n")
        self.assertFalse(any("/git/blobs/" in url for url in github.requests))

    def test_retired_level_role_module_is_backed_up_and_removed(self):
        (self.root / "level_roles.py").write_bytes(b"old level rewards\n")
        (self.root / "custom.py").write_bytes(b"keep custom\n")
        github = FakeGitHub(self.files())
        self.assertIn("level_roles.py", launcher.update(self.root, check=True, opener=github))
        self.assertTrue((self.root / "level_roles.py").exists())
        self.assertIn("level_roles.py", launcher.update(self.root, opener=github))
        self.assertFalse((self.root / "level_roles.py").exists())
        self.assertEqual((self.root / "custom.py").read_bytes(), b"keep custom\n")
        backups = list((self.root / ".update-backups").glob("*/level_roles.py"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b"old level rewards\n")
        self.assertEqual(launcher.update(self.root, opener=github), [])

    def test_hash_failure_leaves_all_local_files_intact(self):
        (self.root / "bot.py").write_bytes(b"old bot\n")
        (self.root / "requirements.txt").write_bytes(b"old requirements\n")
        github = FakeGitHub(self.files(), corrupt={launcher.git_blob_hash(b"discord.py>=2.4,<3\n")})
        with self.assertRaisesRegex(launcher.UpdateError, "hash verification"):
            launcher.update(self.root, opener=github)
        self.assertEqual((self.root / "bot.py").read_bytes(), b"old bot\n")
        self.assertEqual((self.root / "requirements.txt").read_bytes(), b"old requirements\n")

    def test_crlf_local_text_is_not_repeatedly_updated(self):
        (self.root / "bot.py").write_bytes(b"new bot\r\n")
        (self.root / "requirements.txt").write_bytes(b"discord.py>=2.4,<3\r\n")
        github = FakeGitHub(self.files())
        self.assertEqual(launcher.update(self.root, opener=github), [])
        self.assertFalse(any("/git/blobs/" in url for url in github.requests))

    @unittest.skipIf(os.name == "nt", "creating symlinks may require Windows developer mode")
    def test_symlink_cannot_escape_bot_directory(self):
        outside = self.root / "outside.py"
        outside.write_bytes(b"outside")
        (self.root / "bot.py").symlink_to(outside)
        github = FakeGitHub(self.files())
        with self.assertRaisesRegex(launcher.UpdateError, "symbolic link"):
            launcher.update(self.root, opener=github)
        self.assertEqual(outside.read_bytes(), b"outside")

    def test_invalid_repository_and_branch_are_rejected(self):
        with self.assertRaises(launcher.UpdateError):
            launcher.repository("https://github.com/user/repo")
        for ref in ("", "-bad", "bad..ref", "bad ref", "bad\\ref"):
            with self.assertRaises(launcher.UpdateError):
                launcher.branch(ref)
        self.assertEqual(launcher.branch("arena/2c7706d6-re-reave"), "arena/2c7706d6-re-reave")

    def test_missing_expected_remote_files_is_rejected(self):
        github = FakeGitHub({"discord_bot/features.py": (b"features", "100644")})
        with self.assertRaisesRegex(launcher.UpdateError, "expected bot files"):
            launcher.update(self.root, opener=github)

    def test_token_is_private_and_environment_takes_precedence(self):
        (self.root / ".env").write_text("REAVE_DISCORD_GUILD_ID=123\nDISCORD_TOKEN=old\n", encoding="utf-8")
        with patch.dict(os.environ, {}, clear=True):
            path = launcher.write_token(self.root, "new-private-token")
            self.assertEqual(path, self.root / ".env")
            self.assertEqual(path.read_text(), "REAVE_DISCORD_GUILD_ID=123\nDISCORD_TOKEN=new-private-token\n")
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            os.environ.clear()
            os.environ["DISCORD_TOKEN"] = "environment-token"
            launcher.load_environment(self.root)
            self.assertEqual(os.environ["DISCORD_TOKEN"], "environment-token")
            self.assertEqual(os.environ["REAVE_DISCORD_GUILD_ID"], "123")

    def test_repo_root_env_is_fallback_but_bot_local_wins(self):
        bot = self.root / "discord_bot"
        bot.mkdir()
        (self.root / ".env").write_text("DISCORD_TOKEN=root-token\nREAVE_DISCORD_GUILD_ID=123\n")
        with patch.dict(os.environ, {}, clear=True):
            launcher.load_environment(bot)
            self.assertEqual(os.environ["DISCORD_TOKEN"], "root-token")
            self.assertEqual(os.environ["REAVE_DISCORD_GUILD_ID"], "123")
        (bot / ".env").write_text("DISCORD_TOKEN=bot-token\n")
        with patch.dict(os.environ, {}, clear=True):
            launcher.load_environment(bot)
            self.assertEqual(os.environ["DISCORD_TOKEN"], "bot-token")
            self.assertEqual(os.environ["REAVE_DISCORD_GUILD_ID"], "123")
        (bot / ".env").write_text("DISCORD_TOKEN=\n")
        with patch.dict(os.environ, {}, clear=True):
            launcher.load_environment(bot)
            self.assertEqual(os.environ["DISCORD_TOKEN"], "root-token")

    def test_token_path_flag_prints_path_without_token_or_network(self):
        output = io.StringIO()
        with patch.object(launcher, "bot_directory", return_value=self.root), patch.object(launcher, "load_environment"), \
                patch.object(launcher, "update", side_effect=AssertionError("unexpected network")), contextlib.redirect_stdout(output):
            self.assertEqual(launcher.main(["--token-path"]), 0)
        self.assertEqual(output.getvalue().strip(), str(self.root / ".env"))

    def test_shared_storage_chmod_failure_does_not_block_token_or_updates(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(launcher.os, "chmod", side_effect=PermissionError("not supported")):
            path = launcher.write_token(self.root, "private-token")
        self.assertEqual(path.read_text(), "DISCORD_TOKEN=private-token\n")

    def test_dependency_hash_triggers_reinstall_only_when_changed(self):
        (self.root / "requirements.txt").write_text("discord.py>=2.4,<3\n")
        with patch.object(launcher, "_requirements_satisfied", return_value=True), patch.object(launcher.subprocess, "run") as run:
            self.assertTrue(launcher.ensure_dependencies(self.root, "python-test"))
            run.assert_not_called()
            (self.root / "data" / ".dependency-hash").write_text("old-hash")
            run.return_value = SimpleNamespace(returncode=0)
            self.assertTrue(launcher.ensure_dependencies(self.root, "python-test"))
            self.assertIn("pip", run.call_args.args[0])
            self.assertIn(str(self.root / "requirements.txt"), run.call_args.args[0])

    def test_offline_update_falls_back_but_strict_fails(self):
        output = io.StringIO()
        with patch.object(launcher, "bot_directory", return_value=self.root), patch.object(launcher, "load_environment"), \
                patch.object(launcher, "update", side_effect=launcher.UpdateError("offline")), \
                patch.object(launcher, "ensure_dependencies", return_value=True), \
                patch.object(launcher, "get_token", return_value="private"), \
                patch.object(launcher.subprocess, "call", return_value=0) as call, \
                contextlib.redirect_stderr(output), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(launcher.main([]), 0)
            call.assert_called_once()
            self.assertEqual(call.call_args.args[0][1], str(self.root / "bot.py"))
            call.reset_mock()
            self.assertEqual(launcher.main(["--strict-update"]), 1)
            call.assert_not_called()
        self.assertIn("Starting with the local bot files", output.getvalue())

    def test_restart_only_matches_python_bot_processes_in_this_checkout(self):
        bot = self.root / "discord_bot"
        bot.mkdir()
        target = bot / "bot.py"
        target.write_text("# bot\n")
        proc = self.root / "proc"
        proc.mkdir()
        for pid, arguments in {
            "101": [b"python3", str(target).encode()],
            "102": [b"python3.11", str(self.root / "other" / "bot.py").encode()],
            "103": [b"sh", b"-c", str(target).encode()],
            "104": [b"python3", b"-m", b"py_compile", str(target).encode()],
            "105": [b"python3", b"-c", b"pass", str(target).encode()],
        }.items():
            process = proc / pid
            process.mkdir()
            (process / "cmdline").write_bytes(b"\0".join(arguments) + b"\0")
        self.assertEqual(launcher.bot_processes(bot, proc), [101])

    @unittest.skipUnless(Path("/proc").is_dir(), "restart process scanning uses Linux /proc")
    def test_restart_stops_only_discovered_processes(self):
        with patch.object(launcher, "bot_processes", return_value=[123, os.getpid()]), \
                patch.object(launcher, "process_running", return_value=False), \
                patch.object(launcher.os, "kill") as kill:
            self.assertEqual(launcher.stop_existing_bot(self.root), [123])
            kill.assert_called_once_with(123, launcher.signal.SIGTERM)

    def test_restart_flag_stops_before_launch(self):
        with patch.object(launcher, "bot_directory", return_value=self.root), patch.object(launcher, "load_environment"), \
                patch.object(launcher, "ensure_dependencies", return_value=True), patch.object(launcher, "get_token", return_value="private"), \
                patch.object(launcher, "stop_existing_bot", return_value=[123]) as stop, \
                patch.object(launcher.subprocess, "call", return_value=0) as call, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(launcher.main(["--no-update", "--restart"]), 0)
            stop.assert_called_once_with(self.root)
            call.assert_called_once()

    def test_launchers_delegate_to_updater_and_termux_venv(self):
        root = Path(__file__).resolve().parents[1] / "discord_bot"
        windows = (root / "start-bot.bat").read_text()
        shell = (root / "start-bot.sh").read_text()
        termux = (root / "start-termux.sh").read_text()
        self.assertIn('"%SCRIPT_DIR%launcher.py" %*', windows)
        self.assertIn("api.github.com/repos/", windows)
        self.assertIn('"$SCRIPT_DIR/launcher.py" "$@"', shell)
        self.assertIn("-m venv", shell)
        self.assertIn("--system-site-packages", shell)
        self.assertIn("/.local/share/reave-bot/venv", shell)
        self.assertIn("HOME", shell)
        self.assertIn("termux-wake-lock", termux)


if __name__ == "__main__":
    unittest.main()
