"""Shared, dependency-free event schema and privacy filters for the Discord bot."""

import ipaddress
import re
from datetime import datetime, timezone

LOG_CATEGORY = "🧾 LOGS"
LOG_CHANNELS = (
    ("game-logs", "📥・game-logs", "Sanitized MelonLoader and Unity game output"),
    ("server-logs", "🖥️・server-logs", "Community relay startup, shutdown and diagnostics"),
    ("joins-leaves", "🚪・joins-leaves", "Community relay joins and departures"),
    ("online-status", "🟢・online-status", "Live community relay player and room counts"),
    ("errors", "🚨・errors", "Game and relay errors, including trace IDs"),
    ("outbound", "🌐・outbound", "Community-only firewall and outbound policy notices"),
    ("bot-logs", "🤖・bot-logs", "Discord bot setup and event receiver diagnostics"),
)
CHANNEL_NAMES = {key: name for key, name, _ in LOG_CHANNELS}
EVENT_TYPES = {
    "game_log", "server_log", "server_start", "server_stop", "join", "leave",
    "online", "error", "outbound", "bot_log",
}
LEVELS = {"debug", "info", "warning", "error"}

_WINDOWS_USER = re.compile(r"(?i)([A-Z]:\\Users\\)[^\\/:]+")
_UNIX_USER = re.compile(r"(?i)(/home/)[^/\s:]+")
_SECRET = re.compile(r"(?i)\b([A-Za-z0-9_]*(?:token|password|passwd|secret|proof|authorization|cookie|api[_-]?key|session|link[_-]?code))\b([\"']?\s*[:=]\s*[\"']?)([^\s,;\"']+)")
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_URL = re.compile(r"(?i)\bhttps?://[^\s<>\"']+")
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_IPV6 = re.compile(r"(?<![\w:])(?:(?:[0-9a-f]{0,4}:){3,}[0-9a-f]{0,4}|[0-9a-f]{0,4}::(?:[0-9a-f]{0,4}:)*[0-9a-f]{0,4})(?![\w:])", re.I)
_MENTIONS = re.compile(r"@(everyone|here)", re.I)


def channel_slug(name):
    return re.sub(r"[^a-z0-9]+", "-", str(name).casefold()).strip("-")


def loopback_host(host):
    if not host:
        return False
    if host.casefold().rstrip(".") == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
        return address.is_loopback or (getattr(address, "ipv4_mapped", None) is not None and address.ipv4_mapped.is_loopback)
    except ValueError:
        return False


def sanitize(text, maximum=4000):
    if text is None:
        return ""
    text = str(text).replace("\x00", "")
    text = _WINDOWS_USER.sub(r"\1<user>", text)
    text = _UNIX_USER.sub(r"\1<user>", text)
    text = _BEARER.sub("Bearer [REDACTED]", text)
    text = _SECRET.sub(lambda match: match.group(1) + match.group(2) + "[REDACTED]", text)

    def url(match):
        value = match.group(0)
        authority = value.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if "@" in authority:
            authority = authority.rsplit("@", 1)[-1]
        return value.split("://", 1)[0] + "://" + authority + "/[path-redacted]"

    text = _URL.sub(url, text)
    text = _IPV4.sub(lambda match: match.group(0) if match.group(0) in {"127.0.0.1", "0.0.0.0"} else "[IP]", text)
    text = _IPV6.sub(lambda match: match.group(0) if match.group(0) in {"::1", "::"} else "[IPv6]", text)
    text = _MENTIONS.sub(r"@ \1", text)
    text = text.replace("```", "` ` `")
    return text[:maximum]


def _integer(value, default=0, maximum=10000):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
        return default
    return value


def validate_event(payload):
    if not isinstance(payload, dict):
        raise ValueError("event must be a JSON object")
    kind = payload.get("type")
    if not isinstance(kind, str) or kind not in EVENT_TYPES:
        raise ValueError("unsupported event type")
    event = {"type": kind}
    for key, maximum in (("source", 32), ("name", 64), ("room", 32), ("message", 4000), ("trace_id", 120), ("reason", 120)):
        if key in payload and payload[key] is not None:
            event[key] = sanitize(payload[key], maximum)
    level = payload.get("level", "info")
    if isinstance(level, str) and level.lower() in LEVELS:
        event["level"] = level.lower()
    else:
        event["level"] = "info"
    for key in ("player_id", "online", "max_players"):
        if key in payload:
            event[key] = _integer(payload[key])
    if isinstance(payload.get("rooms"), dict):
        event["rooms"] = {}
        for name, count in list(payload["rooms"].items())[:32]:
            safe = sanitize(name, 32)
            if safe:
                event["rooms"][safe] = _integer(count)
    if isinstance(payload.get("players"), list):
        event["players"] = []
        for player in payload["players"][:64]:
            if not isinstance(player, dict):
                continue
            event["players"].append({
                "name": sanitize(player.get("name", ""), 64),
                "room": sanitize(player.get("room", ""), 32),
                "id": _integer(player.get("id")),
            })
    event["received_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return event


def event_channels(event):
    kind = event["type"]
    if kind in {"join", "leave"}:
        return ("joins-leaves",)
    if kind == "online":
        return ("online-status",)
    if kind in {"server_start", "server_stop", "server_log"}:
        return ("server-logs", "errors") if event.get("level") == "error" else ("server-logs",)
    if kind == "game_log":
        return ("game-logs", "errors") if event.get("level") == "error" else ("game-logs",)
    if kind == "error":
        return ("errors",)
    if kind == "outbound":
        return ("outbound",)
    if kind == "bot_log":
        return ("bot-logs",)
    return ()


def event_display(event):
    kind = event["type"]
    if kind == "join":
        title = "Player joined"
        description = f"{event.get('name', 'Unknown')} joined `{event.get('room', 'lobby')}`."
    elif kind == "leave":
        title = "Player left"
        description = f"{event.get('name', 'Unknown')} left `{event.get('room', 'lobby')}`."
        if event.get("reason"):
            description += f" Reason: {event['reason']}."
    elif kind == "online":
        title = "Community relay online"
        description = f"**{event.get('online', 0)} / {event.get('max_players', 16)}** players online."
        rooms = event.get("rooms", {})
        if rooms:
            description += "\n" + ", ".join(f"`{name}`: {count}" for name, count in rooms.items())
        players = event.get("players", [])
        if players:
            description += "\n" + ", ".join(f"{player['name']} (`{player['room']}`)" for player in players if player.get("name"))
    elif kind == "server_start":
        title = "Community relay started"
        description = event.get("message", "The community relay is listening.")
    elif kind == "server_stop":
        title = "Community relay stopped"
        description = event.get("message", "The community relay stopped.")
    elif kind == "outbound":
        title = "Game outbound notice" if event.get("source") in {"game", "client"} else "Community outbound policy"
        description = event.get("message", "Community outbound policy notice.")
    elif kind == "bot_log":
        title = "Discord bot"
        description = event.get("message", "Discord bot event.")
    else:
        title = "Game error" if kind == "error" and event.get("source") in {"game", "launcher", "client"} else "Community event"
        if kind == "error":
            title = "Relay error" if event.get("source") == "relay" else title
        elif kind == "game_log":
            title = "Game error" if event.get("level") == "error" else "Game warning" if event.get("level") == "warning" else "Game log"
        elif kind == "server_log":
            title = "Relay log"
        description = event.get("message", "No details provided.")
    if event.get("trace_id"):
        description += f"\nTrace ID: `{event['trace_id']}`"
    if event.get("name") and kind in {"game_log", "error", "outbound"}:
        description += f"\nPlayer: {event['name']}" + (f" • room `{event['room']}`" if event.get("room") else "")
    return title, description[:3500]
