"""Dependency-free GitHub updater and launcher for the Reave Discord bot."""

import argparse
import base64
import binascii
import getpass
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath


DEFAULT_REPOSITORY = "TheeFizzjay/Re_Reave"
DEFAULT_BRANCH = "arena/2c7706d6-re-reave"
API = "https://api.github.com"
BOT_PREFIX = "discord_bot/"
SUFFIXES = {".py", ".md", ".txt", ".bat", ".sh"}
SKIP_DIRS = {"data", "__pycache__", ".venv", ".update-backups", ".git", "node_modules"}
RETIRED_FILES = {"level_roles.py"}
_SHA = re.compile(r"^[0-9a-f]{40}$")
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ENV_TOKEN = re.compile(r"^\s*(?:export\s+)?DISCORD_TOKEN\s*=", re.I)


class UpdateError(Exception):
    pass


def bot_directory():
    return Path(__file__).resolve().parent


def bot_processes(directory, proc_root="/proc"):
    target = (Path(directory) / "bot.py").resolve()
    root = Path(proc_root)
    if not root.is_dir():
        return []
    matches = []
    for entry in root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            arguments = [os.fsdecode(value) for value in (entry / "cmdline").read_bytes().split(b"\0") if value]
            if not arguments or not re.fullmatch(r"(?:python(?:\d+(?:\.\d+)*)?|pypy(?:\d+(?:\.\d+)*)?)", Path(arguments[0]).name):
                continue
            skip_next = False
            for index, argument in enumerate(arguments[1:], 1):
                if skip_next:
                    skip_next = False
                    continue
                if argument == "-c":
                    break
                if argument == "-m":
                    module = arguments[index + 1] if index + 1 < len(arguments) else ""
                    if module in {"bot", "discord_bot.bot"}:
                        cwd = (entry / "cwd").resolve()
                        candidate = cwd / ("bot.py" if module == "bot" else "discord_bot/bot.py")
                        if candidate.resolve() == target:
                            matches.append(int(entry.name))
                    break
                if argument.startswith("-"):
                    if argument in {"-W", "-X", "--check-hash-based-pycs"}:
                        skip_next = True
                    continue
                if Path(argument).name == "bot.py":
                    candidate = Path(argument)
                    if not candidate.is_absolute():
                        candidate = (entry / "cwd").resolve() / candidate
                    if candidate.resolve() == target:
                        matches.append(int(entry.name))
                break
        except (OSError, ValueError):
            continue
    return sorted(matches)


def process_running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        state = (Path("/proc") / str(pid) / "stat").read_text().rpartition(")")[2].strip().split()[0]
        return state not in {"Z", "X"}
    except (OSError, IndexError):
        return True


def stop_existing_bot(directory, timeout=10):
    if not Path("/proc").is_dir():
        raise UpdateError("--restart can stop existing bot processes only on Linux/Termux; stop the old process manually on this platform.")
    pids = [pid for pid in bot_processes(directory) if pid != os.getpid()]
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            continue
        except PermissionError as error:
            raise UpdateError(f"Could not stop Reave bot process {pid}: {error}") from None
    deadline = time.monotonic() + timeout
    while any(process_running(pid) for pid in pids):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise UpdateError("The old Reave bot is still running; stop it manually before starting another instance.")
        time.sleep(min(0.1, remaining))
    return pids


def repository(value):
    if not isinstance(value, str) or not _REPO.fullmatch(value):
        raise UpdateError("Invalid GitHub repository; use OWNER/REPOSITORY.")
    return value


def branch(value):
    if not isinstance(value, str) or not value.strip() or value.startswith("-") or ".." in value or any(c in value for c in " \t\r\n\\"):
        raise UpdateError("Invalid GitHub branch or tag.")
    return value.strip()


def managed_path(path):
    if not isinstance(path, str) or not path.startswith(BOT_PREFIX) or "\\" in path:
        return None
    relative = path[len(BOT_PREFIX):]
    parts = PurePosixPath(relative).parts
    if not parts or any(part in {"", ".", ".."} or part.startswith(".") or part in SKIP_DIRS for part in parts):
        return None
    if relative in RETIRED_FILES or parts[-1] in {".env", "config.json", "settings.json"} or PurePosixPath(relative).suffix.casefold() not in SUFFIXES:
        return None
    return relative


def git_blob_hash(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()


def _canonical(path, data):
    if Path(path).suffix.casefold() in {".bat", ".py", ".md", ".txt"}:
        return data.replace(b"\r\n", b"\n")
    return data


def same_content(path, local, remote):
    return _canonical(path, local) == _canonical(path, remote)


def api_json(url, timeout=8, opener=None):
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "Reave-Discord-Bot-Updater/1.0"})
    open_url = opener if opener is not None else urllib.request.urlopen
    try:
        with open_url(request, timeout=timeout) as response:
            data = response.read(4 * 1024 * 1024 + 1)
    except (OSError, urllib.error.URLError, ValueError) as error:
        raise UpdateError(f"GitHub request failed: {error}") from None
    if len(data) > 4 * 1024 * 1024:
        raise UpdateError("GitHub response was unexpectedly large.")
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise UpdateError("GitHub returned invalid JSON.") from None


def remote_files(repo, ref, *, timeout=8, opener=None):
    repo, ref = repository(repo), branch(ref)
    url = f"{API}/repos/{repo}/git/trees/{urllib.parse.quote(ref, safe='')}?recursive=1"
    payload = api_json(url, timeout=timeout, opener=opener)
    if not isinstance(payload, dict) or payload.get("truncated") or not isinstance(payload.get("tree"), list):
        raise UpdateError("GitHub returned an incomplete bot file list; no files were changed.")
    files = {}
    for item in payload["tree"]:
        if not isinstance(item, dict):
            continue
        relative = managed_path(item.get("path"))
        if relative is None or item.get("type") != "blob" or item.get("mode") not in {"100644", "100755"}:
            continue
        sha = item.get("sha")
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise UpdateError(f"GitHub returned an invalid hash for {relative}.")
        if not isinstance(item.get("size", 0), int) or not 0 <= item.get("size", 0) <= 2 * 1024 * 1024:
            raise UpdateError(f"GitHub bot file is too large: {relative}.")
        files[relative] = (sha, item.get("mode") == "100755")
    if "bot.py" not in files or "requirements.txt" not in files:
        raise UpdateError("GitHub did not contain the expected bot files; no files were changed.")
    return files


def download_blob(repo, sha, *, timeout=8, opener=None):
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise UpdateError("Invalid GitHub blob hash.")
    payload = api_json(f"{API}/repos/{repository(repo)}/git/blobs/{sha}", timeout=timeout, opener=opener)
    if not isinstance(payload, dict) or payload.get("encoding") != "base64" or not isinstance(payload.get("content"), str):
        raise UpdateError("GitHub returned an unsupported bot file encoding.")
    try:
        data = base64.b64decode("".join(payload["content"].split()), validate=True)
    except (ValueError, TypeError, binascii.Error):
        raise UpdateError("GitHub returned an invalid bot file.") from None
    if len(data) > 2 * 1024 * 1024 or git_blob_hash(data) != sha or (payload.get("sha") and payload["sha"] != sha):
        raise UpdateError("GitHub bot file hash verification failed.")
    return data


def _safe_destination(directory, relative):
    destination = directory.joinpath(*PurePosixPath(relative).parts)
    if not destination.resolve().is_relative_to(directory.resolve()):
        raise UpdateError(f"Refusing to update outside the bot directory: {relative}")
    if destination.is_symlink():
        raise UpdateError(f"Refusing to overwrite a symbolic link: {relative}")
    for parent in destination.parents:
        if parent == directory:
            break
        if parent.is_symlink():
            raise UpdateError(f"Refusing to update through a symbolic link: {relative}")
    return destination


def _output_bytes(path, data):
    if os.name == "nt" and Path(path).suffix.casefold() == ".bat":
        return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    return data


def atomic_write(path, data, *, mode=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".reave-update-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
        if os.name != "nt":
            try:
                if mode is not None:
                    os.chmod(temporary, mode)
                elif path.exists():
                    os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
            except (OSError, NotImplementedError):
                # Android shared storage may reject chmod; mkstemp still creates a private file when supported.
                pass
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def update(directory, repo=DEFAULT_REPOSITORY, ref=DEFAULT_BRANCH, *, check=False, timeout=8, opener=None):
    directory = Path(directory).resolve()
    files = remote_files(repo, ref, timeout=timeout, opener=opener)
    changed = []
    for relative, (sha, executable) in files.items():
        destination = _safe_destination(directory, relative)
        if destination.exists():
            local = destination.read_bytes()
            if git_blob_hash(local) == sha or (Path(relative).suffix.casefold() != ".sh" and git_blob_hash(_canonical(relative, local)) == sha):
                continue
        changed.append((relative, sha, executable, destination))
    retired = {}
    for relative in sorted(RETIRED_FILES):
        destination = _safe_destination(directory, relative)
        if destination.exists() or destination.is_symlink():
            if not destination.is_file():
                raise UpdateError(f"Refusing to remove a non-file bot path: {relative}")
            retired[relative] = destination
    if check or not (changed or retired):
        return [relative for relative, _, _, _ in changed] + list(retired)
    changed.sort(key=lambda item: (item[0] == "start-bot.bat", item[0]))
    downloaded = {}
    for relative, sha, executable, destination in changed:
        data = download_blob(repo, sha, timeout=timeout, opener=opener)
        if destination.exists() and same_content(relative, destination.read_bytes(), data):
            continue
        downloaded[relative] = (data, executable, destination)
    for relative, destination in retired.items():
        downloaded[relative] = (None, False, destination)
    if not downloaded:
        return []
    backup_root = directory / ".update-backups" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if (directory / ".update-backups").is_symlink():
        raise UpdateError("Refusing to write backups through a symbolic link.")
    originals = {}
    for relative, (_, _, destination) in downloaded.items():
        original = destination.read_bytes() if destination.exists() else None
        originals[relative] = original
        if original is not None:
            backup = backup_root.joinpath(*PurePosixPath(relative).parts)
            atomic_write(backup, original, mode=0o600)
    applied = []
    for relative, (data, executable, destination) in downloaded.items():
        try:
            if data is None:
                destination.unlink()
            else:
                mode = 0o755 if executable else (stat.S_IMODE(destination.stat().st_mode) if destination.exists() else 0o644)
                atomic_write(destination, _output_bytes(relative, data), mode=mode)
            applied.append(relative)
        except OSError as error:
            if os.name == "nt" and relative == "start-bot.bat" and isinstance(error, PermissionError):
                pending = directory / ".update-backups" / "start-bot.bat.pending"
                atomic_write(pending, _output_bytes(relative, data), mode=0o600)
                print(f"Windows is using start-bot.bat; saved the update to {pending}. Run python launcher.py --update-only outside the .bat to apply it.", file=sys.stderr)
                applied.append("start-bot.bat (pending)")
                continue
            for previous in reversed(applied):
                if previous not in originals:
                    continue
                old = originals[previous]
                target = downloaded[previous][2]
                if old is None:
                    target.unlink(missing_ok=True)
                else:
                    atomic_write(target, old)
            raise UpdateError(f"Could not install {relative}: {error}") from None
    return applied


def env_file(directory):
    return Path(directory) / ".env"


def env_files(directory):
    directory = Path(directory)
    paths = [env_file(directory)]
    if directory.name == "discord_bot":
        parent = directory.parent / ".env"
        if parent.is_file() and parent.resolve() != paths[0].resolve():
            paths.append(parent)
    return paths


def load_environment(directory):
    for path in env_files(directory):
        if not path.is_file():
            continue
        try:
            contents = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        for line in contents.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].lstrip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if not _ENV_KEY.fullmatch(key) or not (key == "DISCORD_TOKEN" or key.startswith("REAVE_")):
                continue
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            else:
                value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
            if key == "DISCORD_TOKEN" and not value.strip():
                continue
            if key not in os.environ or (key == "DISCORD_TOKEN" and not os.environ[key].strip()):
                os.environ[key] = value


def write_token(directory, token):
    if not isinstance(token, str) or not token.strip() or any(c in token for c in "\r\n"):
        raise ValueError("Enter a non-empty Discord bot token on one line.")
    token = token.strip()
    path = env_file(directory)
    if path.is_symlink():
        raise ValueError("Refusing to write a token through a symbolic link.")
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    lines = [line for line in lines if not _ENV_TOKEN.match(line)]
    lines.append("DISCORD_TOKEN=" + token)
    atomic_write(path, ("\n".join(lines) + "\n").encode("utf-8"), mode=0o600)
    os.environ["DISCORD_TOKEN"] = token
    return path


def get_token(directory, *, interactive=True, force=False):
    load_environment(directory)
    existing = os.environ.get("DISCORD_TOKEN", "").strip()
    if existing and not force:
        return existing
    if not interactive or not sys.stdin.isatty():
        return ""
    try:
        token = getpass.getpass("Discord bot token (hidden; it will be saved privately): ").strip()
    except (EOFError, KeyboardInterrupt):
        return ""
    if not token:
        return ""
    try:
        path = write_token(directory, token)
    except (OSError, ValueError) as error:
        print(f"Could not save token: {error}", file=sys.stderr)
        return ""
    print(f"Token saved in {path}. It is not uploaded to GitHub.")
    if os.name != "nt":
        try:
            if stat.S_IMODE(path.stat().st_mode) & 0o077:
                print("Warning: this filesystem did not allow private .env permissions; keep the file private and do not share it.", file=sys.stderr)
        except OSError:
            pass
    return token


def _requirements_satisfied(python, requirements):
    script = """import importlib.metadata as metadata, re, sys
from pathlib import Path
for line in Path(sys.argv[1]).read_text(encoding='utf-8').splitlines():
    line=line.strip()
    if not line or line.startswith('#'): continue
    match=re.match(r'[A-Za-z0-9_.-]+', line)
    if match: metadata.version(match.group())
import discord, aiohttp
from discord import app_commands
version=tuple(getattr(discord, 'version_info', (0, 0))[:2])
if not (2, 4) <= version < (3, 0): raise SystemExit(1)
"""
    if not requirements.exists():
        script = "import discord, aiohttp; from discord import app_commands; assert (2, 4) <= tuple(discord.version_info[:2]) < (3, 0)"
    try:
        result = subprocess.run([python, "-c", script, str(requirements)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        return result.returncode == 0
    except OSError:
        return False


def ensure_dependencies(directory, python=None):
    directory = Path(directory)
    python = python or sys.executable
    requirements = directory / "requirements.txt"
    if requirements.exists():
        digest = hashlib.sha256(requirements.read_bytes()).hexdigest()
    else:
        digest = hashlib.sha256(b"discord.py>=2.4,<3").hexdigest()
    state = directory / "data" / ".dependency-hash"
    previous = state.read_text(encoding="ascii").strip() if state.exists() else None
    satisfied = _requirements_satisfied(python, requirements)
    if satisfied and (previous is None or previous == digest):
        atomic_write(state, (digest + "\n").encode("ascii"), mode=0o600)
        return True
    command = [python, "-m", "pip", "install", "--disable-pip-version-check"]
    command += ["-r", str(requirements)] if requirements.exists() else ["discord.py>=2.4,<3"]
    print("Installing Discord bot dependencies with the selected Python interpreter...", flush=True)
    try:
        result = subprocess.run(command, check=False)
    except OSError:
        result = None
    if result is not None and result.returncode == 0:
        atomic_write(state, (digest + "\n").encode("ascii"), mode=0o600)
        return True
    if satisfied:
        print("Dependency update failed; starting with the installed packages. Run the launcher again when online.", flush=True)
        return True
    print("Dependency installation failed. Run this command with the same Python interpreter:", file=sys.stderr)
    print("  " + " ".join(command), file=sys.stderr)
    return False


def _parser():
    parser = argparse.ArgumentParser(description="Update and start the Reave Discord bot (Windows, Linux, and Termux).")
    parser.add_argument("--no-update", action="store_true", help="start without checking GitHub")
    parser.add_argument("--check-update", action="store_true", help="report changed bot files without downloading them")
    parser.add_argument("--update-only", action="store_true", help="download updates and exit without starting")
    parser.add_argument("--restart", action="store_true", help="stop an existing bot from this checkout, then start it (Linux/Termux)")
    parser.add_argument("--strict-update", action="store_true", help="fail instead of starting locally when GitHub is unavailable")
    parser.add_argument("--repo", default=os.environ.get("REAVE_BOT_REPO", DEFAULT_REPOSITORY), help="GitHub OWNER/REPOSITORY")
    parser.add_argument("--branch", default=os.environ.get("REAVE_BOT_BRANCH", DEFAULT_BRANCH), help="GitHub branch or tag")
    parser.add_argument("--setup-token", action="store_true", help="save a Discord token privately and exit")
    parser.add_argument("--token-path", action="store_true", help="show the bot token file path without printing the token")
    parser.add_argument("--no-prompt", action="store_true", help="do not prompt for a missing token")
    parser.add_argument("--no-deps", action="store_true", help="skip dependency installation (for automation)")
    return parser


def main(argv=None):
    directory = bot_directory()
    load_environment(directory)
    args = _parser().parse_args(argv)
    if args.token_path:
        print(env_file(directory))
        return 0
    if args.setup_token:
        if not get_token(directory, interactive=not args.no_prompt, force=True):
            print("No token saved. Run this command interactively or set DISCORD_TOKEN in your environment.", file=sys.stderr)
            return 1
        return 0
    if args.no_update or os.environ.get("REAVE_BOT_NO_UPDATE", "").strip().casefold() in {"1", "true", "yes", "on"}:
        if args.check_update or args.update_only:
            print("GitHub updates are disabled; remove --no-update or REAVE_BOT_NO_UPDATE to check.", file=sys.stderr)
            return 1
        print("GitHub update check skipped; using the local bot files.", flush=True)
    else:
        print(f"Checking GitHub for bot updates ({args.repo}@{args.branch})...", flush=True)
        try:
            changed = update(directory, args.repo, args.branch, check=args.check_update)
            if changed:
                print(("Available bot updates: " if args.check_update else "Updated bot files: ") + ", ".join(changed), flush=True)
            else:
                print("Bot files are up to date.", flush=True)
        except (UpdateError, OSError) as error:
            print(f"GitHub update unavailable: {error}", file=sys.stderr)
            if args.strict_update or args.check_update or args.update_only:
                return 1
            print("Starting with the local bot files.", file=sys.stderr, flush=True)
    if args.check_update or args.update_only:
        return 0
    if not args.no_deps and not ensure_dependencies(directory):
        return 1
    if not get_token(directory, interactive=not args.no_prompt):
        print("Set DISCORD_TOKEN in your environment, or run the launcher with --setup-token interactively. Never put the token in source or chat.", file=sys.stderr)
        return 1
    if args.restart:
        try:
            stopped = stop_existing_bot(directory)
        except (UpdateError, OSError) as error:
            print(f"Could not restart the Reave bot: {error}", file=sys.stderr)
            return 1
        if stopped:
            print("Stopped existing Reave bot process(es): " + ", ".join(map(str, stopped)) + ".", flush=True)
    try:
        return subprocess.call([sys.executable, str(directory / "bot.py")])
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
