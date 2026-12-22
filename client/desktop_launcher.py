#!/usr/bin/env python3
"""Launch Windows Reave with a process-local, verified OpenXR headset simulator."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

VERSION = "0.2.0"
ASSET = "puppetxr-0.2.0-windows-x64.zip"
URL = "https://github.com/FlexW/puppetxr/releases/download/v0.2.0/" + ASSET
SHA256 = "13accc4d9a5873784732133a119fa1128970754be8d79bef355c6a1303037e00"
RUNTIME_DLL = "bin/puppetxr.dll"
RUNTIME_MANIFEST = "share/openxr/1/puppetxr.json"
DEFAULT_CONFIG = {
    "device": "quest2", "controller": "oculus_touch", "runtime_name": "Oculus",
    "accept_time_zero": True, "discover_before_running": True,
    "room": "none", "show_welcome": False, "show_ui": False,
    "window": {"width": 1280, "height": 720, "maximized": False},
    "views": {"width": 1024, "height": 1024, "mirror": "left"},
    "controls": {"move_speed": 2.0, "hand_speed": 0.3, "primary_hand": "right"},
}


class LauncherError(Exception):
    pass


def script_dir():
    return Path(__file__).resolve().parent


def find_game(explicit=None):
    if explicit:
        path = Path(explicit).expanduser().resolve()
        if path.is_dir():
            matches = sorted(path.glob("*.exe"), key=lambda value: value.name.lower())
            path = next((item for item in matches if item.stem.lower().startswith("reave") and "crash" not in item.stem.lower()), path)
        if not path.is_file():
            raise LauncherError("Reave executable not found: " + str(path))
        return path
    for directory in (script_dir(), Path.cwd()):
        for name in ("Reave.exe", "reave.exe", "REAVE.exe"):
            path = directory / name
            if path.is_file():
                return path.resolve()
        matches = sorted(directory.glob("*.exe"), key=lambda value: value.name.lower())
        for path in matches:
            if path.stem.lower().startswith("reave") and "crash" not in path.stem.lower() and path.is_file():
                return path.resolve()
    return None


def runtime_directory(game=None, explicit=None):
    if explicit:
        return Path(explicit).expanduser().resolve()
    if os.environ.get("REAVE_RUNTIME_DIR"):
        return Path(os.environ["REAVE_RUNTIME_DIR"]).expanduser().resolve()
    base = game.parent if game else script_dir()
    return base / "UserData" / "ReaveCommunity" / "puppetxr"


def installed(directory):
    marker = directory / "reave-runtime-version.txt"
    return (marker.is_file() and marker.read_text(encoding="ascii").strip() == VERSION
            and (directory / RUNTIME_DLL).is_file() and (directory / RUNTIME_MANIFEST).is_file())


def checksum(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(destination):
    request = urllib.request.Request(URL, headers={"User-Agent": "ReaveCommunity-Desktop/1.1", "Accept": "application/octet-stream"})
    try:
        with urllib.request.urlopen(request, timeout=45) as response, destination.open("wb") as output:
            shutil.copyfileobj(response, output, 1024 * 1024)
    except (OSError, ValueError) as error:
        raise LauncherError("Could not download puppetxr. Download " + URL + " manually and use --archive PATH. " + str(error)) from error


def verify(path):
    if not path.is_file():
        raise LauncherError("Runtime archive not found: " + str(path))
    if path.stat().st_size > 100 * 1024 * 1024:
        raise LauncherError("Runtime archive is unexpectedly large (maximum 100 MB).")
    actual = checksum(path)
    if actual != SHA256:
        raise LauncherError("Runtime SHA-256 mismatch: expected " + SHA256 + ", got " + actual)


def archive_members(archive):
    members = []
    total = 0
    for entry in archive.infolist():
        name = entry.filename.replace("\\", "/")
        parts = PurePosixPath(name).parts
        if (entry.is_dir()):
            continue
        if not parts or name.startswith("/") or any(":" in part for part in parts) or ".." in parts or stat.S_ISLNK(entry.external_attr >> 16):
            raise LauncherError("Unsafe path in runtime archive: " + entry.filename)
        if len(parts) > 1 and parts[0] == "puppetxr-" + VERSION + "-windows-x64":
            parts = parts[1:]
        total += entry.file_size
        if total > 100 * 1024 * 1024 or len(members) >= 1000:
            raise LauncherError("Runtime archive contains too many or too large entries.")
        members.append((entry, Path(*parts)))
    return members


def extract(archive_path, destination):
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="reave-runtime-", dir=str(destination.parent)) as temp:
        temporary = Path(temp) / "payload"
        temporary.mkdir()
        with zipfile.ZipFile(archive_path) as archive:
            members = archive_members(archive)
            for entry, relative in members:
                if not relative.parts:
                    continue
                path = temporary / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, path.open("wb") as output:
                    shutil.copyfileobj(source, output, 1024 * 1024)
        if not (temporary / RUNTIME_DLL).is_file() or not (temporary / RUNTIME_MANIFEST).is_file():
            raise LauncherError("Runtime archive is missing " + RUNTIME_DLL + " or " + RUNTIME_MANIFEST)
        manifest = json.loads((temporary / RUNTIME_MANIFEST).read_text(encoding="utf-8-sig"))
        if manifest.get("file_format_version") != "1.0.0" or not isinstance(manifest.get("runtime"), dict):
            raise LauncherError("Runtime archive has an invalid OpenXR manifest.")
        library = manifest["runtime"].get("library_path")
        if not isinstance(library, str) or not library:
            raise LauncherError("Runtime archive manifest has no string library_path.")
        library = library.replace("\\", "/")
        resolved = (temporary / RUNTIME_MANIFEST).parent.joinpath(library).resolve()
        if Path(library).is_absolute() or (len(library) > 1 and library[1] == ":") or os.path.commonpath((str(temporary), str(resolved))) != str(temporary) or not resolved.is_file():
            raise LauncherError("Runtime manifest does not point to an extracted library inside the archive.")
        if resolved != (temporary / RUNTIME_DLL).resolve():
            raise LauncherError("Runtime manifest does not point to " + RUNTIME_DLL)
        (temporary / "reave-runtime-version.txt").write_text(VERSION + "\n", encoding="ascii")
        if destination.is_symlink():
            raise LauncherError("Runtime destination must not be a symbolic link: " + str(destination))
        if destination.exists():
            if not destination.is_dir():
                raise LauncherError("Runtime destination is not a directory: " + str(destination))
            if any(destination.iterdir()):
                raise LauncherError("Runtime destination is not empty; choose a different directory to avoid overwriting files: " + str(destination))
            destination.rmdir()
        temporary.rename(destination)


def install(directory, archive=None):
    if archive:
        path = Path(archive).expanduser().resolve()
        verify(path)
        if installed(directory):
            return directory / RUNTIME_MANIFEST
        extract(path, directory)
    elif installed(directory):
        return directory / RUNTIME_MANIFEST
    else:
        directory.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="reave-download-", dir=str(directory.parent)) as temp:
            path = Path(temp) / ASSET
            print("Downloading puppetxr " + VERSION + " (MIT; verified SHA-256)...", flush=True)
            download(path)
            verify(path)
            extract(path, directory)
    return directory / RUNTIME_MANIFEST


def configuration(directory, explicit=None):
    if explicit:
        path = Path(explicit).expanduser().resolve()
        if not path.is_file():
            raise LauncherError("Runtime configuration not found: " + str(path))
        return path
    if os.environ.get("PUPPETXR_CONFIG"):
        path = Path(os.environ["PUPPETXR_CONFIG"]).expanduser().resolve()
        if not path.is_file():
            raise LauncherError("PUPPETXR_CONFIG does not exist: " + str(path))
        return path
    bundled = script_dir() / "desktop-runtime.json"
    if bundled.is_file():
        return bundled
    path = directory / "reave-desktop.json"
    if not path.exists():
        directory.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n", encoding="utf-8")
    return path


def environment(manifest=None, config=None, flat=False):
    result = os.environ.copy()
    result["REAVE_DESKTOP"] = "1"
    if flat:
        for name in ("REAVE_DESKTOP_RUNTIME", "XR_RUNTIME_JSON", "PUPPETXR_CONFIG", "PUPPETXR_RUNTIME_NAME"):
            result.pop(name, None)
    else:
        result["REAVE_DESKTOP_RUNTIME"] = "puppetxr"
        result["XR_RUNTIME_JSON"] = str(manifest)
        if config:
            result["PUPPETXR_CONFIG"] = str(config)
    return result


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--game", metavar="PATH", help="Reave.exe, or the folder that contains it")
    result.add_argument("--runtime-dir", metavar="PATH", help="runtime installation directory (default: <game>/UserData/ReaveCommunity/puppetxr)")
    result.add_argument("--archive", metavar="PATH", help="use a manually downloaded release ZIP instead of downloading")
    result.add_argument("--runtime-manifest", metavar="PATH", help="use an already installed puppetxr manifest without downloading")
    result.add_argument("--runtime-config", metavar="PATH", help="custom puppetxr configuration JSON")
    result.add_argument("--install-only", action="store_true", help="download and verify the runtime without starting Reave")
    result.add_argument("--flat", action="store_true", help="try Unity's flat-camera fallback without the native simulator")
    result.add_argument("--no-stereo", action="store_true", help="add Unity's -no-stereo-rendering flag (optional troubleshooting)")
    result.add_argument("--dry-run", action="store_true", help="print the launch command and environment without starting Reave")
    result.add_argument("game_args", nargs=argparse.REMAINDER, help="arguments passed to Reave (prefix with --)")
    return result


def main(argv=None):
    options = parser().parse_args(argv)
    try:
        game = find_game(options.game)
        directory = runtime_directory(game, options.runtime_dir)
        if options.install_only:
            if options.flat:
                raise LauncherError("--install-only cannot be combined with --flat.")
            if options.runtime_manifest:
                manifest = Path(options.runtime_manifest).expanduser().resolve()
                if not manifest.is_file():
                    raise LauncherError("Runtime manifest not found: " + str(manifest))
            else:
                manifest = install(directory, options.archive or os.environ.get("REAVE_RUNTIME_ARCHIVE"))
            print("Runtime ready: " + str(manifest))
            return 0
        if game is None:
            raise LauncherError("Could not find Reave.exe. Use: launch-desktop.bat --game \"C:\\path\\to\\Reave.exe\"")
        if options.flat:
            manifest = config = None
        else:
            if options.runtime_manifest:
                manifest = Path(options.runtime_manifest).expanduser().resolve()
                if not manifest.is_file():
                    raise LauncherError("Runtime manifest not found: " + str(manifest))
            elif options.dry_run:
                manifest = directory / RUNTIME_MANIFEST
            else:
                manifest = install(directory, options.archive or os.environ.get("REAVE_RUNTIME_ARCHIVE"))
            config = configuration(directory, options.runtime_config)
        env = environment(manifest, config, options.flat)
        arguments = list(options.game_args)
        if arguments and arguments[0] == "--":
            arguments.pop(0)
        if (options.flat or options.no_stereo) and "-no-stereo-rendering" not in arguments:
            arguments.insert(0, "-no-stereo-rendering")
        command = [str(game)] + arguments
        print("Reave desktop: " + ("flat Unity fallback" if options.flat else "puppetxr " + VERSION), flush=True)
        print("Game: " + str(game), flush=True)
        if manifest:
            print("OpenXR runtime (this process only): " + str(manifest), flush=True)
        if config:
            print("Controls config: " + str(config), flush=True)
        if options.dry_run:
            print("Command: " + subprocess.list2cmdline(command), flush=True)
            print("REAVE_DESKTOP=" + env["REAVE_DESKTOP"], flush=True)
            if manifest:
                print("XR_RUNTIME_JSON=" + env["XR_RUNTIME_JSON"], flush=True)
            return 0
        if os.name != "nt":
            raise LauncherError("Reave and its OpenXR runtime are Windows-only; use --dry-run to inspect the launch command.")
        return subprocess.call(command, cwd=str(game.parent), env=env)
    except (LauncherError, OSError, ValueError, zipfile.BadZipFile) as error:
        print("[Reave desktop] " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
