#!/usr/bin/env python3
"""Launch Windows Reave with a process-local, verified OpenXR headset simulator."""

import argparse
import base64
import ctypes
import hashlib
import html
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import queue
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

VERSION = "0.2.0"
ASSET = "puppetxr-0.2.0-windows-x64.zip"
URL = "https://github.com/FlexW/puppetxr/releases/download/v0.2.0/" + ASSET
SHA256 = "13accc4d9a5873784732133a119fa1128970754be8d79bef355c6a1303037e00"
RUNTIME_DLL = "bin/puppetxr.dll"
RUNTIME_MANIFEST = "share/openxr/1/puppetxr.json"
DEFAULT_EVENTS_URL = "http://127.0.0.1:8787/events"
FIREWALL_PREFIX = "Reave Community block Internet"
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


def redact(text, maximum=4000):
    text = str(text or "").replace("\x00", "")
    text = re.sub(r"(?i)([A-Z]:\\Users\\)[^\\/:]+", r"\1<user>", text)
    text = re.sub(r"(?i)(/home/)[^/\s:]+", r"\1<user>", text)
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [REDACTED]", text)
    text = re.sub(r"(?i)\b([A-Za-z0-9_]*(?:token|password|passwd|secret|proof|authorization|cookie|api[_-]?key|session|link[_-]?code))\b([\"']?\s*[:=]\s*[\"']?)([^\s,;\"']+)", r"\1\2[REDACTED]", text)
    text = re.sub(r"(?i)\bhttps?://[^\s<>\"']+", lambda match: match.group(0).split("://", 1)[0] + "://" + match.group(0).split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].rsplit("@", 1)[-1] + "/[path-redacted]", text)
    text = re.sub(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])", lambda match: match.group(0) if match.group(0) in {"127.0.0.1", "0.0.0.0"} else "[IP]", text)
    text = re.sub(r"(?<![\w:])(?:(?:[0-9a-f]{0,4}:){3,}[0-9a-f]{0,4}|[0-9a-f]{0,4}::(?:[0-9a-f]{0,4}:)*[0-9a-f]{0,4})(?![\w:])", lambda match: match.group(0) if match.group(0) in {"::1", "::"} else "[IPv6]", text, flags=re.I)
    return text.replace("@everyone", "@ everyone").replace("@here", "@ here").replace("```", "` ` `")[:maximum]


def loopback_url(url):
    try:
        host = urllib.parse.urlparse(url).hostname
        if host and host.rstrip(".") == "localhost":
            return True
        address = ipaddress.ip_address(host)
        return address.is_loopback or (getattr(address, "ipv4_mapped", None) is not None and address.ipv4_mapped.is_loopback)
    except (TypeError, ValueError):
        return False


class EventSender:
    def __init__(self, url, token, enabled=None):
        self.url, self.token = url, token
        self.enabled = (bool(token) or loopback_url(url)) if enabled is None else enabled
        if self.enabled and not token and not loopback_url(url):
            self.enabled = False
            print("[Reave desktop] Discord events disabled: remote event URLs require REAVE_EVENTS_TOKEN.", file=sys.stderr)
        self.queue = queue.Queue(maxsize=1000)
        self.worker = None
        self.warned_delivery = False
        self.warned_queue = False
        self.warned_channels = False

    def start(self):
        if self.enabled:
            self.worker = threading.Thread(target=self.run, name="ReaveDiscordEvents", daemon=True)
            self.worker.start()

    def emit(self, event):
        if not self.enabled:
            return
        event = dict(event)
        if "message" in event:
            event["message"] = redact(event["message"])
        try:
            self.queue.put_nowait(event)
        except queue.Full:
            if not self.warned_queue:
                self.warned_queue = True
                print("[Reave desktop] Discord event queue is full; dropping new log events.", file=sys.stderr)

    def run(self):
        while True:
            event = self.queue.get()
            if event is None:
                self.queue.task_done()
                return
            for attempt in range(2):
                try:
                    data = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                    headers = {"Content-Type": "application/json", "User-Agent": "ReaveCommunity-Launcher/1.3"}
                    if self.token:
                        headers["Authorization"] = "Bearer " + self.token
                    request = urllib.request.Request(self.url, data=data, method="POST", headers=headers)
                    with urllib.request.urlopen(request, timeout=3) as response:
                        if response.status not in (200, 202):
                            raise OSError("unexpected event receiver status " + str(response.status))
                        try:
                            result = json.loads(response.read(4096).decode("utf-8"))
                        except (UnicodeDecodeError, ValueError):
                            result = {}
                        if isinstance(result, dict) and isinstance(result.get("missing_channels"), list) and result["missing_channels"] and not self.warned_channels:
                            self.warned_channels = True
                            print("[Reave desktop] Discord accepted events, but private channels are missing; run !setupupdate or /setupupdate in Discord. Missing: " + ", ".join(str(item) for item in result["missing_channels"]), file=sys.stderr)
                    break
                except (OSError, urllib.error.URLError) as error:
                    if attempt == 1 and not self.warned_delivery:
                        self.warned_delivery = True
                        print("[Reave desktop] Discord event delivery failed: " + self.failure_detail(error), file=sys.stderr)
                    if attempt == 0:
                        time.sleep(0.25)
            self.queue.task_done()

    @staticmethod
    def failure_detail(error):
        if isinstance(error, urllib.error.HTTPError):
            try:
                body = json.loads(error.read(4096).decode("utf-8"))
                detail = body.get("error") if isinstance(body, dict) else None
            except (UnicodeDecodeError, ValueError, OSError):
                detail = None
            if error.code == 401:
                detail = "401 unauthorized; if the bot uses REAVE_EVENTS_TOKEN, set the same value on the launcher"
            elif error.code == 409:
                detail = detail or "409; set REAVE_DISCORD_GUILD_ID when the bot is in multiple servers"
            elif error.code == 503:
                detail = detail or "503; Discord bot is not ready or its event queue is full"
            return redact(detail or str(error))
        return redact(error)

    def close(self):
        if self.worker is None:
            return
        try:
            self.queue.put_nowait(None)
        except queue.Full:
            try:
                self.queue.get_nowait(); self.queue.task_done()
            except queue.Empty:
                pass
            self.queue.put_nowait(None)
        self.worker.join(timeout=3)


GAME_TRACE = re.compile(r"(?i)\btrace[_ -]?id\s*[:=]?\s*([A-Za-z0-9_.-]{8,120})|(?<![A-Za-z0-9_])(-?\d{8,}_\d{10,}_\d+)(?![A-Za-z0-9_])")
GAME_ERROR = re.compile(r"(?i)\b(error|exception|failed|fatal|occurr?ed)\b|\b[A-Za-z_][A-Za-z0-9_.]*Exception\b|\bXR_ERROR_[A-Z0-9_]+\b")
GAME_WARNING = re.compile(r"(?i)\bwarn(?:ing)?\b")
GAME_EXPLICIT_ERROR = re.compile(r"(?i)\[(?:ERROR|FATAL)\]|\{!ERROR!\}|\b(?:fatal|error):")
GAME_EXPLICIT_WARNING = re.compile(r"(?i)\[(?:WARN(?:ING)?)\]|\{WARNING\}|\bwarning:")
GAME_SCREEN = re.compile(r"(?i)\ban error has occurr?ed\b")
GAME_TELEMETRY = re.compile(r"(?i)\b(?:www\.)?facebook\.com\b|\b(?:config\.uca|cdp)\.cloud\.unity3d\.com\b|trimSchemaRequest|AnalyticsLifeTime")
GAME_TELEMETRY_FAILURE = re.compile(r"(?i)curl|could not connect|couldn't connect|\b(?:failed|failure|error|errored|transienterror)\b|\b(?:timed?\s*out|timeout)\b")
GAME_LOADER_WARNING = re.compile(r"(?i)\bRemoteAPI(?:\s+is)?\s+(?:unavailable|disabled)|\bRemoteAPI\b.*\b(?:continuing with cached|using cached|cached generation settings)")
GAME_HTTP_EXCEPTION = re.compile(r"(?i)\b(?:System\.Net\.Http\.)?HttpRequestException\b")
GAME_LOADER_STACK = re.compile(r"(?i)(?:^|\s)(?:at|--->)\s+(?:MelonLoader|System\.Net\.Http|RemoteAPI)\b")
GAME_TIMESTAMP = re.compile(r"^\s*(?:\[\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?\]\s*|(?P<code>E\d{4})\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?\s*|\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?\s+)")
GAME_NOISE = re.compile(r"(?i)(?:\bName=XR_[A-Z0-9_]+\b|\bXR_[A-Z0-9_]+\s*:\s*Version=|\bXR_[A-Z0-9_]+\s+(?:extension\s+)?(?:available|supported|enabled)\b|\bXR_(?:EXT|KHR|FB|META|OCULUS|MSFT|VARJO|HTC|VALVE|ULTRALEAP|ALMALENCE|MNDX|QCOM|PICO|BYTEDANCE|EPIC|MONADO|VIVE)_[A-Z0-9_]+\b|XRTextureManager::|RenderTexture::Create|IVRDeviceCallback_[A-Za-z0-9_]*Texture)")
GAME_BOUNDARY = re.compile(r"(?i)(?=\[OVRPlugin\]\[(?:INFO|ERROR|WARN(?:ING)?|DEBUG|TRACE|VERBOSE)\])|(?=E\d{4}\s+\d{2}:\d{2}:\d{2})|(?=\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3}\s+\{)")


def classify_game_line(line):
    if GAME_SCREEN.search(line):
        return "error"
    if GAME_TELEMETRY.search(line) and GAME_TELEMETRY_FAILURE.search(line):
        return "warning"
    if GAME_LOADER_WARNING.search(line) or ("remoteapi" in line.lower() and GAME_HTTP_EXCEPTION.search(line)):
        return "warning"
    if GAME_EXPLICIT_WARNING.search(line):
        return "warning"
    if GAME_EXPLICIT_ERROR.search(line):
        return "error"
    if GAME_WARNING.search(line):
        return "warning"
    return "error" if GAME_ERROR.search(line) else "info"


def game_trace(line):
    match = GAME_TRACE.search(line)
    if not match:
        return ""
    value = (match.group(1) or match.group(2)).rstrip(".")
    return value if match.group(2) or re.search(r"[0-9_-]", value) else ""


def game_dedupe_key(line, loader_context=False):
    if GAME_TELEMETRY.search(line) and GAME_TELEMETRY_FAILURE.search(line):
        lower = line.lower()
        if "facebook.com" in lower:
            return "telemetry:facebook"
        if "config.uca.cloud.unity3d.com" in lower:
            return "telemetry:unity-config"
        if "cdp.cloud.unity3d.com" in lower:
            return "telemetry:unity-cdp"
        return "telemetry:other"
    if GAME_LOADER_WARNING.search(line):
        return "loader:remoteapi:status"
    if GAME_HTTP_EXCEPTION.search(line) and (loader_context or "remoteapi" in line.lower()):
        return "loader:remoteapi:exception"
    return GAME_TIMESTAMP.sub(lambda match: (match.group("code") + " ") if match.group("code") else "", line).strip()


class LogForwarder:
    def __init__(self, game, sender, extra=()):
        self.game, self.sender = game, sender
        self.paths = game_log_paths(game, extra)
        self.states = {}
        self.seen = {}
        self.loader_warnings = {}
        self.batch = []
        self.batch_size = 0
        self.stop_event = threading.Event()
        self.worker = None
        self.last_flush = time.monotonic()

    def start(self):
        if not self.sender.enabled:
            return
        for path in self.paths:
            try:
                info = path.stat()
                with path.open("rb") as stream:
                    prefix = stream.read(256)
                self.states[str(path)] = {"position": info.st_size, "identity": (info.st_dev, info.st_ino), "pending": b"", "prefix": prefix}
            except OSError:
                pass
        self.worker = threading.Thread(target=self.run, name="ReaveGameLogs", daemon=True)
        self.worker.start()

    def run(self):
        while not self.stop_event.wait(0.25):
            self.scan()
            if time.monotonic() - self.last_flush >= 0.75:
                self.flush()

    def stop(self):
        if self.worker is None:
            return
        self.stop_event.set()
        self.worker.join(timeout=2)
        self.scan()
        for path, state in self.states.items():
            if state["pending"]:
                self.add_raw(state["pending"], Path(path).name)
                state["pending"] = b""
        self.flush()

    def scan(self):
        for path in self.paths:
            try:
                info = path.stat()
                key = str(path)
                state = self.states.get(key)
                identity = (info.st_dev, info.st_ino)
                if state is None:
                    state = {"position": 0, "identity": identity, "pending": b"", "prefix": None}
                    self.states[key] = state
                with path.open("rb") as stream:
                    prefix = stream.read(256)
                    if state["identity"] != identity or info.st_size < state["position"] or (state["prefix"] is not None and prefix[:len(state["prefix"])] != state["prefix"]):
                        state.update(position=0, identity=identity, pending=b"")
                        self.loader_warnings.pop(path.name, None)
                    state["prefix"] = prefix
                    if info.st_size <= state["position"]:
                        continue
                    stream.seek(state["position"])
                    data = stream.read(65536)
                if not data:
                    continue
                state["position"] += len(data)
                data = state["pending"] + data
                lines = data.split(b"\n")
                state["pending"] = lines.pop()[-65536:]
                for raw in lines:
                    self.add_raw(raw, path.name)
            except OSError:
                continue

    def add_raw(self, raw, source):
        text = raw.decode("utf-8-sig", errors="replace").rstrip("\r")
        for line in GAME_BOUNDARY.split(text):
            self.add(line, source)

    def add(self, line, source):
        line = line.strip()
        if not line:
            return
        now = time.monotonic()
        if GAME_LOADER_WARNING.search(line):
            self.loader_warnings[source] = now
        loader_context = source in self.loader_warnings and now - self.loader_warnings[source] < 10
        if loader_context and GAME_LOADER_STACK.search(line):
            return
        level = classify_game_line(line)
        if loader_context and GAME_HTTP_EXCEPTION.search(line) and not GAME_SCREEN.search(line):
            level = "warning"
        if level == "info" and GAME_NOISE.search(line):
            return
        key = game_dedupe_key(line, loader_context)
        cooldown = 300 if key.startswith(("telemetry:", "loader:")) else 30
        if key in self.seen and now - self.seen[key] < cooldown:
            return
        self.seen[key] = now
        if len(self.seen) > 2000:
            self.seen = {key: value for key, value in self.seen.items() if now - value < 300}
        trace = game_trace(line)
        if level == "error" or GAME_SCREEN.search(line) or (trace and level != "warning"):
            self.flush()
            event = {"type": "error", "source": "game", "level": "error", "message": line}
            if trace:
                event["trace_id"] = trace
            self.sender.emit(event)
        elif level == "warning":
            self.flush()
            event = {"type": "game_log", "source": "game", "level": "warning", "message": "[" + source + "] " + line}
            if trace:
                event["trace_id"] = trace
            self.sender.emit(event)
        else:
            self.batch.append((source, line))
            self.batch_size += len(line) + 1
            if len(self.batch) >= 10 or self.batch_size >= 2500:
                self.flush()
        if re.search(r"(?i)https?://|www\.facebook\.com|(?:config\.uca|cdp)\.cloud\.unity3d\.com|\b(?:analytics|telemetry|remoteapi)\b|crash\s*report|sent to (?:the )?developer|sending|outbound", line):
            self.sender.emit({"type": "outbound", "source": "game", "message": "Game log notice (not proof of delivery): " + line})

    def flush(self):
        if not self.batch:
            self.last_flush = time.monotonic()
            return
        grouped = {}
        for source, line in self.batch:
            grouped.setdefault(source, []).append(line)
        for source, lines in grouped.items():
            self.sender.emit({"type": "game_log", "source": "game", "level": "info",
                              "message": "[" + source + "]\n" + "\n".join(lines)})
        self.batch = []
        self.batch_size = 0
        self.last_flush = time.monotonic()


def game_log_paths(game, extra=()):
    paths = [game.parent / "MelonLoader" / "Latest.log", game.parent / "MelonLoader" / "Logs" / "Latest.log",
             game.parent / "Player.log", game.parent / (game.stem + "_Data") / "output_log.txt"]
    profile = os.environ.get("USERPROFILE")
    if profile:
        company, product = "Alta", "Reave"
        info = game.parent / (game.stem + "_Data") / "app.info"
        try:
            lines = info.read_text(encoding="utf-8-sig", errors="replace").splitlines()
            if len(lines) >= 2 and lines[0].strip() and lines[1].strip():
                company, product = lines[0].strip(), lines[1].strip()
        except OSError:
            pass
        paths.append(Path(profile) / "AppData" / "LocalLow" / company / product / "Player.log")
    for value in extra:
        path = Path(value).expanduser()
        paths.append(path if path.is_absolute() else game.parent / path)
    unique = []
    for path in paths:
        if path not in unique:
            unique.append(path)
    return unique


def firewall_rules(game):
    programs = [game]
    for name in ("UnityCrashHandler64.exe", "UnityCrashHandler32.exe", "UnityCrashHandler.exe"):
        for path in (game.parent / name, game.parent / (game.stem + "_Data") / "Plugins" / "x86_64" / name,
                     game.parent / (game.stem + "_Data") / "Plugins" / "x86" / name):
            if path.is_file() and path not in programs:
                programs.append(path)
    for path in game.parent.glob("UnityCrashHandler*.exe"):
        if path.is_file() and path not in programs:
            programs.append(path)
    rules = []
    for program in programs:
        path = str(program.resolve())
        digest = hashlib.sha256(os.path.normcase(path).encode("utf-8")).hexdigest()[:12]
        rules.append({"name": FIREWALL_PREFIX + " " + digest, "program": path})
    return rules


def powershell(script, elevate=False):
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    if elevate:
        outer = "$p = Start-Process -FilePath powershell.exe -Verb RunAs -Wait -PassThru -ArgumentList '-NoProfile -NonInteractive -EncodedCommand " + encoded + "'; exit $p.ExitCode"
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", outer]
    else:
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
    try:
        return subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=120, check=False)
    except subprocess.TimeoutExpired as error:
        raise LauncherError("Windows Firewall command timed out; no game was launched. Retry as Administrator.") from error


def powershell_detail(result):
    for output in (result.stderr, result.stdout):
        text = str(output or "").strip()
        if not text:
            continue
        if "#< CLIXML" in text or "<Objs" in text:
            start = text.find("<Objs")
            xml = text[start:] if start >= 0 else text
            errors = []
            try:
                root = ET.fromstring(xml)
                for item in root.iter():
                    if item.tag.rsplit("}", 1)[-1] == "S" and item.get("S") == "Error":
                        errors.append("".join(item.itertext()))
            except ET.ParseError:
                for match in re.findall(r'<S\b[^>]*\bS="Error"[^>]*>(.*?)</S>', xml, re.S):
                    errors.append(html.unescape(match))
            lines = []
            for error in errors:
                error = re.sub(r"_x([0-9A-Fa-f]{4})_", lambda match: chr(int(match.group(1), 16)), error)
                for line in error.splitlines():
                    line = line.strip()
                    if line and not line.startswith(("At line:", "+ ", "CategoryInfo", "FullyQualifiedErrorId")) and line not in lines:
                        lines.append(line)
            if lines:
                return redact("\n".join(lines))
            continue
        return redact(text)
    return "PowerShell exited with code " + str(result.returncode) + "."


def firewall_script_prefix(rules):
    # Keep the rules array inside an object: Windows PowerShell 5.1 otherwise
    # unwraps a single-item JSON array when ConvertFrom-Json writes to the pipeline.
    data = base64.b64encode(json.dumps({"rules": rules}).encode("utf-8")).decode("ascii")
    return ("$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
            "$json=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + data + "')); "
            "$payload=ConvertFrom-Json -InputObject $json; $items=@($payload.rules); ")


def firewall_state(rules):
    if not rules:
        return "none"
    script = firewall_script_prefix(rules) + """
$present=0; $valid=0
foreach ($item in $items) {
    $name=[string]$item.name; $program=[string]$item.program
    $rule=Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue
    if ($rule) {
        $present++
        $app=$rule | Get-NetFirewallApplicationFilter
        $address=$rule | Get-NetFirewallAddressFilter
        if (@($rule).Count -eq 1 -and $rule.Enabled -eq 'True' -and $rule.Action -eq 'Block' -and $rule.Direction -eq 'Outbound' -and $rule.Profile -eq 'Any' -and $app.Program -eq $program -and @($address.RemoteAddress) -contains 'Internet') { $valid++ }
    }
}
if ($valid -eq $items.Count) { 'REAVE_FIREWALL_ALL' } elseif ($present -gt 0) { 'REAVE_FIREWALL_PARTIAL' } else { 'REAVE_FIREWALL_NONE' }
"""
    result = powershell(script)
    if result.returncode != 0:
        return "unknown"
    if "REAVE_FIREWALL_ALL" in result.stdout:
        return "all"
    if "REAVE_FIREWALL_PARTIAL" in result.stdout:
        return "partial"
    return "none"


def firewall_apply(rules, remove=False):
    prefix = firewall_script_prefix(rules)
    if remove:
        script = prefix + """
foreach ($item in $items) {
    $name=[string]$item.name
    Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule -Confirm:$false
}
foreach ($item in $items) {
    $name=[string]$item.name
    if (Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue) { throw 'Firewall removal verification failed' }
}
"""
    else:
        script = prefix + """
foreach ($item in $items) {
    $name=[string]$item.name; $program=[string]$item.program
    $rule=Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue
    if ($rule) { $rule | Remove-NetFirewallRule -Confirm:$false }
    New-NetFirewallRule -DisplayName $name -Direction Outbound -Action Block -Program $program -RemoteAddress Internet -Profile Any -Enabled True | Out-Null
}
foreach ($item in $items) {
    $name=[string]$item.name; $program=[string]$item.program
    $rule=Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue
    if (-not $rule -or @($rule).Count -ne 1 -or $rule.Enabled -ne 'True' -or $rule.Action -ne 'Block' -or $rule.Direction -ne 'Outbound' -or $rule.Profile -ne 'Any') { throw 'Firewall verification failed' }
    $app=$rule | Get-NetFirewallApplicationFilter
    $address=$rule | Get-NetFirewallAddressFilter
    if ($app.Program -ne $program -or -not (@($address.RemoteAddress) -contains 'Internet')) { throw 'Firewall filter verification failed' }
}
"""
    try:
        admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        admin = False
    result = powershell(script, elevate=not admin)
    if result.returncode != 0:
        detail = powershell_detail(result)
        raise LauncherError("Windows Firewall could not be updated. Run as Administrator or use --allow-internet explicitly. " + detail)


def configure_firewall(game, remove=False):
    rules = firewall_rules(game)
    if os.name != "nt":
        return rules
    state = firewall_state(rules)
    if remove:
        if state != "none":
            firewall_apply(rules, remove=True)
            if firewall_state(rules) != "none":
                raise LauncherError("Windows Firewall removal could not be verified; Reave was not launched. Run as Administrator.")
        return rules
    if state != "all":
        firewall_apply(rules)
        verified = firewall_state(rules)
        if verified != "all":
            raise LauncherError("Windows Firewall verification failed; Reave was not launched to avoid sending traffic to Alta. Run as Administrator.")
    return rules


def validate_event_url(url):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LauncherError("Discord event URL must be an http:// or https:// URL.")
    if parsed.scheme == "http" and not loopback_url(url):
        print("[Reave desktop] Warning: event token is sent over plain HTTP to a non-loopback host; use HTTPS or a trusted VPN.", file=sys.stderr)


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
    request = urllib.request.Request(URL, headers={"User-Agent": "ReaveCommunity-Desktop/1.2", "Accept": "application/octet-stream"})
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


def environment(manifest=None, config=None, flat=False, community_only=True, log_forwarding=True, diagnostics=True):
    result = os.environ.copy()
    result["REAVE_DESKTOP"] = "1"
    result["REAVE_COMMUNITY_ONLY"] = "1" if community_only else "0"
    result["REAVE_LAUNCHER_LOGS"] = "1" if log_forwarding else "0"
    if not diagnostics:
        result["REAVE_DIAGNOSTICS"] = "0"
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
    policy = result.add_mutually_exclusive_group()
    policy.add_argument("--community-only", dest="community_only", action="store_const", const=True, help="explicitly install persistent Windows Firewall rules (developer option; may require Administrator)")
    policy.add_argument("--allow-internet", dest="community_only", action="store_const", const=False, help="explicitly remove our firewall rules and allow original Internet traffic")
    policy.add_argument("--no-firewall", dest="community_only", action="store_const", const=None, help="leave Windows Firewall unchanged (default; no Administrator required)")
    result.set_defaults(community_only=None)
    result.add_argument("--setup-firewall", action="store_true", help="developer-only: install/verify persistent firewall rules; does not launch Reave or download puppetxr")
    result.add_argument("--remove-firewall", action="store_true", help="remove only the firewall rules created by this launcher")
    result.add_argument("--events-url", default=os.environ.get("REAVE_EVENTS_URL", DEFAULT_EVENTS_URL), help="Discord bot event receiver (default: http://127.0.0.1:8787/events)")
    result.add_argument("--log-file", action="append", default=[], metavar="PATH", help="additional game log file to forward; repeatable")
    result.add_argument("--no-log-forwarding", action="store_true", help="disable game log forwarding for this launch")
    result.add_argument("--dry-run", action="store_true", help="print the launch command and environment without starting Reave or changing firewall rules")
    result.add_argument("game_args", nargs=argparse.REMAINDER, help="arguments passed to Reave (prefix with --)")
    return result


def main(argv=None):
    options = parser().parse_args(argv)
    try:
        forwarding_requested = not options.no_log_forwarding and os.environ.get("REAVE_EVENTS_ENABLED", "1").strip().casefold() not in {"0", "false", "no", "off"}
        event_enabled = forwarding_requested
        event_token = os.environ.get("REAVE_EVENTS_TOKEN", "")
        if event_enabled:
            try:
                validate_event_url(options.events_url)
            except LauncherError as error:
                print("[Reave desktop] Discord events disabled: " + str(error), file=sys.stderr)
                event_enabled = False
        if event_enabled and not event_token and not loopback_url(options.events_url):
            print("[Reave desktop] Discord events disabled: remote event URLs require REAVE_EVENTS_TOKEN.", file=sys.stderr)
            event_enabled = False
        game = find_game(options.game)
        directory = runtime_directory(game, options.runtime_dir)
        if options.setup_firewall or options.remove_firewall:
            if options.setup_firewall and options.remove_firewall:
                raise LauncherError("Choose --setup-firewall or --remove-firewall, not both.")
            if options.setup_firewall and options.community_only is False:
                raise LauncherError("--setup-firewall cannot be combined with --allow-internet.")
            if game is None:
                raise LauncherError("Could not find Reave.exe. Use --game PATH.")
            if options.dry_run:
                print("Windows Firewall rules (no changes): " + ", ".join(rule["name"] for rule in firewall_rules(game)))
                return 0
            if os.name != "nt":
                raise LauncherError("Windows Firewall setup is Windows-only; use --dry-run to inspect the rules.")
            configure_firewall(game, remove=options.remove_firewall)
            print("Community firewall rules " + ("removed." if options.remove_firewall else "installed and verified."))
            return 0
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
        env = environment(manifest, config, options.flat, options.community_only is not False, event_enabled, forwarding_requested)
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
            print("REAVE_COMMUNITY_ONLY=" + env["REAVE_COMMUNITY_ONLY"], flush=True)
            print("Discord event forwarding: " + (options.events_url if event_enabled else "disabled"), flush=True)
            print("Windows Firewall: " + ("unchanged (no Administrator required)" if options.community_only is None else "explicitly install/verify" if options.community_only else "explicitly remove our rules"), flush=True)
            if manifest:
                print("XR_RUNTIME_JSON=" + env["XR_RUNTIME_JSON"], flush=True)
            return 0
        if os.name != "nt":
            raise LauncherError("Reave and its OpenXR runtime are Windows-only; use --dry-run to inspect the launch command.")
        rules = configure_firewall(game, remove=not options.community_only) if options.community_only is not None else None
        sender = EventSender(options.events_url, event_token, enabled=event_enabled)
        sender.start()
        print("Discord event forwarding: " + (options.events_url + (" (bearer token)" if event_token else " (loopback; no token required)") if sender.enabled else "disabled"), flush=True)
        if options.community_only is None:
            print("Windows Firewall: unchanged by this launch; no Administrator required. Previously installed rules, if any, remain.", flush=True)
            sender.emit({"type": "outbound", "source": "launcher", "message": "Windows Firewall was not changed; no admin is required. Previously installed rules, if any, remain. This is not a native traffic block claim."})
        else:
            if options.community_only:
                print("Developer firewall option: outbound Internet rules verified for Reave and Unity crash handlers; loopback/LAN relay allowed.", flush=True)
                sender.emit({"type": "outbound", "source": "launcher", "message": "Developer explicitly installed/verified outbound Internet rules for " + ", ".join(Path(rule["program"]).name for rule in rules) + "; loopback/LAN relay allowed."})
            else:
                print("Community firewall rules removed; original Internet traffic is explicitly allowed.", flush=True)
                sender.emit({"type": "outbound", "source": "launcher", "message": "Community firewall rules removed; original Internet traffic explicitly allowed."})
        logs = LogForwarder(game, sender, options.log_file)
        logs.start()
        try:
            return subprocess.call(command, cwd=str(game.parent), env=env)
        finally:
            logs.stop()
            sender.close()
    except (LauncherError, OSError, ValueError, zipfile.BadZipFile) as error:
        print("[Reave desktop] " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
