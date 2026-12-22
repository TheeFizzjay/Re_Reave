#!/usr/bin/env python3
"""Reave Community headless relay. Python 3.10+, standard library only."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import ipaddress
import itertools
import json
import logging
import math
import os
import re
import secrets
import signal
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Optional

try:
    from .accounts import AccountError, AccountStore
except ImportError:
    from accounts import AccountError, AccountStore

PROTOCOL = 1
VERSION = "1.2.0"
DEFAULT_PORT = 7777
MAX_LINE = 4096
ROOM_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
LOG = logging.getLogger("reave.community")
EVENT_LOG = logging.getLogger("reave.community.events")
DEFAULT_EVENTS_URL = "http://127.0.0.1:8787/events"


def loopback_url(url: str) -> bool:
    try:
        host = urllib.parse.urlparse(url).hostname
        if host and host.rstrip(".") == "localhost":
            return True
        address = ipaddress.ip_address(host)
        return address.is_loopback or (getattr(address, "ipv4_mapped", None) is not None and address.ipv4_mapped.is_loopback)
    except (TypeError, ValueError):
        return False


def safe_event_text(value: Any, maximum: int = 2000) -> str:
    text = str(value or "").replace("\x00", "")
    text = re.sub(r"(?i)([A-Z]:\\Users\\)[^\\/:]+", r"\1<user>", text)
    text = re.sub(r"(?i)(/home/)[^/\s:]+", r"\1<user>", text)
    text = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [REDACTED]", text)
    text = re.sub(r"(?i)\b([A-Za-z0-9_]*(?:token|password|passwd|secret|proof|authorization|cookie|api[_-]?key|session|link[_-]?code))\b([\"']?\s*[:=]\s*[\"']?)([^\s,;\"']+)", r"\1\2[REDACTED]", text)
    text = re.sub(r"(?i)\bhttps?://[^\s<>\"']+", lambda match: match.group(0).split("://", 1)[0] + "://" + match.group(0).split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].rsplit("@", 1)[-1] + "/[path-redacted]", text)
    text = re.sub(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])", lambda match: match.group(0) if match.group(0) in {"127.0.0.1", "0.0.0.0"} else "[IP]", text)
    text = re.sub(r"(?<![\w:])(?:(?:[0-9a-f]{0,4}:){3,}[0-9a-f]{0,4}|[0-9a-f]{0,4}::(?:[0-9a-f]{0,4}:)*[0-9a-f]{0,4})(?![\w:])", lambda match: match.group(0) if match.group(0) in {"::1", "::"} else "[IPv6]", text, flags=re.I)
    return text.replace("@everyone", "@ everyone").replace("@here", "@ here").replace("```", "` ` `")[:maximum]


class EventSink:
    """Optional, bounded HTTP forwarding to the bot. Never sends the relay token."""

    def __init__(self, url: str = DEFAULT_EVENTS_URL, token: str = "", enabled: Optional[bool] = None):
        self.url = url
        self.token = token
        self.enabled = (bool(token) or loopback_url(url)) if enabled is None else enabled
        if self.enabled:
            parsed = urllib.parse.urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError("Discord event URL must be an http:// or https:// URL")
            if not token and not loopback_url(url):
                self.enabled = False
                EVENT_LOG.warning("Discord events disabled: remote event URLs require REAVE_EVENTS_TOKEN")
            elif parsed.scheme == "http" and not loopback_url(url):
                EVENT_LOG.warning("Discord event token will be sent over plain HTTP; use HTTPS or a trusted VPN")
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self.worker: Optional[asyncio.Task] = None
        self.warned_delivery = False
        self.warned_queue = False
        self.warned_channels = False

    def emit(self, event: dict[str, Any]) -> None:
        if not self.enabled:
            return
        if "message" in event:
            event = {**event, "message": safe_event_text(event["message"])}
        if self.queue.full():
            if not self.warned_queue:
                self.warned_queue = True
                EVENT_LOG.warning("Discord event queue is full; new events are being dropped")
            return
        self.queue.put_nowait(event)

    async def start(self) -> None:
        if self.enabled and self.worker is None:
            self.worker = asyncio.create_task(self.run())

    async def close(self) -> None:
        if self.worker is None:
            return
        try:
            await asyncio.wait_for(self.queue.join(), timeout=3)
        except asyncio.TimeoutError:
            pass
        self.worker.cancel()
        try:
            await self.worker
        except asyncio.CancelledError:
            pass

    async def run(self) -> None:
        while True:
            event = await self.queue.get()
            try:
                for attempt in range(2):
                    try:
                        await asyncio.to_thread(self.post, event)
                        break
                    except (OSError, urllib.error.URLError) as error:
                        if attempt == 1 and not self.warned_delivery:
                            self.warned_delivery = True
                            EVENT_LOG.warning("Discord event delivery failed: %s", self.failure_detail(error))
                        if attempt == 0:
                            await asyncio.sleep(0.25)
            finally:
                self.queue.task_done()

    def post(self, event: dict[str, Any]) -> None:
        data = json.dumps(event, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "User-Agent": "ReaveCommunity-Relay/1.2"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        request = urllib.request.Request(self.url, data=data, method="POST", headers=headers)
        with urllib.request.urlopen(request, timeout=3) as response:
            if response.status not in (200, 202):
                raise OSError("unexpected event receiver status " + str(response.status))
            try:
                result = json.loads(response.read(4096).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return
            if isinstance(result, dict) and isinstance(result.get("missing_channels"), list) and result["missing_channels"] and not self.warned_channels:
                self.warned_channels = True
                EVENT_LOG.warning("Discord accepted events, but private channels are missing; run !setupupdate or /setupupdate in Discord. Missing: %s", ", ".join(str(item) for item in result["missing_channels"]))

    @staticmethod
    def failure_detail(error):
        if isinstance(error, urllib.error.HTTPError):
            try:
                body = json.loads(error.read(4096).decode("utf-8"))
                detail = body.get("error") if isinstance(body, dict) else None
            except (UnicodeDecodeError, ValueError, OSError):
                detail = None
            if error.code == 401:
                detail = "401 unauthorized; if the bot uses REAVE_EVENTS_TOKEN, set the same value on the relay"
            elif error.code == 409:
                detail = detail or "409; set REAVE_DISCORD_GUILD_ID when the bot is in multiple servers"
            elif error.code == 503:
                detail = detail or "503; Discord bot is not ready or its event queue is full"
            return safe_event_text(detail or str(error))
        return safe_event_text(error)


class EventLogHandler(logging.Handler):
    def __init__(self, sink: EventSink):
        super().__init__(logging.INFO)
        self.sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        if record.name != LOG.name:
            return
        level = "error" if record.levelno >= logging.ERROR else "warning" if record.levelno >= logging.WARNING else "info"
        self.sink.emit({"type": "server_log", "source": "relay", "level": level, "message": safe_event_text(record.getMessage())})


class ProtocolError(Exception):
    pass


def clean_text(value: Any, maximum: int, *, label: str) -> str:
    if not isinstance(value, str):
        raise ProtocolError(f"invalid_{label}")
    value = value.strip()
    if not value or len(value) > maximum or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ProtocolError(f"invalid_{label}")
    return value


def room_name(value: Any) -> str:
    if not isinstance(value, str) or not ROOM_PATTERN.fullmatch(value):
        raise ProtocolError("invalid_room")
    return value


def coordinate(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProtocolError("invalid_pose")
    try:
        value = float(value)
    except (OverflowError, ValueError):
        raise ProtocolError("invalid_pose") from None
    if not math.isfinite(value) or abs(value) > 1_000_000:
        raise ProtocolError("invalid_pose")
    return value


def quaternion(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProtocolError("invalid_pose")
    try:
        value = float(value)
    except (OverflowError, ValueError):
        raise ProtocolError("invalid_pose") from None
    if not math.isfinite(value) or abs(value) > 10:
        raise ProtocolError("invalid_pose")
    return value


def proof(token: str, nonce: str) -> str:
    return hmac.new(token.encode("utf-8"), f"reave-community-v1:{nonce}".encode("ascii"), hashlib.sha256).hexdigest()


def encode(message: dict[str, Any]) -> bytes:
    return (json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def decode(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_LINE:
        raise ProtocolError("message_too_large")
    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result
    def invalid_constant(value: str) -> Any:
        raise ValueError("invalid constant")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs, parse_constant=invalid_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ProtocolError("invalid_json") from None
    if not isinstance(value, dict):
        raise ProtocolError("invalid_message")
    return value


@dataclass
class Peer:
    writer: asyncio.StreamWriter
    remote: str
    identifier: int
    nonce: str = field(default_factory=lambda: secrets.token_hex(16))
    name: str = ""
    guest_name: str = ""
    room: str = ""
    account_id: Optional[int] = None
    account_username: str = ""
    scene: Optional[str] = None
    pose: Optional[dict[str, float]] = None
    joined: bool = False
    authenticated: bool = False
    leave_reason: str = "disconnected"
    last_seen: float = field(default_factory=time.monotonic)
    last_ping: float = field(default_factory=time.monotonic)
    pose_window: float = field(default_factory=time.monotonic)
    pose_count: int = 0
    message_window: float = field(default_factory=time.monotonic)
    message_count: int = 0
    event_window: float = field(default_factory=time.monotonic)
    event_count: int = 0
    account_window: float = field(default_factory=time.monotonic)
    account_count: int = 0
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def public(self) -> dict[str, Any]:
        result: dict[str, Any] = {"id": self.identifier, "name": self.name}
        if self.scene is not None:
            result["scene"] = self.scene
        if self.pose is not None:
            result.update(self.pose)
        return result

    def rate_limit(self, kind: str) -> None:
        now = time.monotonic()
        if kind == "account":
            if now - self.account_window >= 10:
                self.account_window, self.account_count = now, 0
            self.account_count += 1
            if self.account_count > 12:
                raise ProtocolError("account_rate_limit")
            return
        if kind == "event":
            if now - self.event_window >= 10:
                self.event_window, self.event_count = now, 0
            self.event_count += 1
            if self.event_count > 15:
                raise ProtocolError("event_rate_limit")
            return
        if kind == "pose":
            if now - self.pose_window >= 1:
                self.pose_window, self.pose_count = now, 0
            self.pose_count += 1
            if self.pose_count > 30:
                raise ProtocolError("rate_limit")
        else:
            if now - self.message_window >= 10:
                self.message_window, self.message_count = now, 0
            self.message_count += 1
            if self.message_count > 60:
                raise ProtocolError("rate_limit")


class CommunityServer:
    def __init__(self, host: str = "0.0.0.0", port: int = DEFAULT_PORT, max_players: int = 16,
                 token: str = "", timeout: int = 30, events: Optional[EventSink] = None, online_interval: int = 60,
                 accounts: Optional[AccountStore] = None, require_accounts: bool = False, link_token: str = ""):
        if not 0 <= port <= 65535:
            raise ValueError("port must be between 0 and 65535")
        if not 1 <= max_players <= 64:
            raise ValueError("max players must be between 1 and 64")
        if timeout < 10:
            raise ValueError("timeout must be at least 10 seconds")
        if len(token) > 128:
            raise ValueError("token must be at most 128 characters")
        if len(link_token) > 128:
            raise ValueError("link token must be at most 128 characters")
        if online_interval < 0:
            raise ValueError("online interval cannot be negative")
        self.host = host
        self.port = port
        self.max_players = max_players
        self.token = token
        self.timeout = timeout
        self.events = events if events is not None else EventSink(enabled=False)
        self.accounts = accounts
        self.require_accounts = require_accounts
        self.link_token = link_token
        self.online_interval = online_interval
        self.online_task: Optional[asyncio.Task] = None
        self.peers: dict[int, Peer] = {}
        self.ids = itertools.count(1)
        self.server: Optional[asyncio.AbstractServer] = None
        self.stopping = False

    def snapshot(self) -> dict[str, Any]:
        players = [peer for peer in self.peers.values() if peer.joined]
        rooms: dict[str, int] = {}
        for peer in players:
            rooms[peer.room] = rooms.get(peer.room, 0) + 1
        return {"type": "online", "source": "relay", "online": len(players), "max_players": self.max_players,
                "rooms": rooms, "players": [{"id": peer.identifier, "name": peer.name, "room": peer.room} for peer in players]}

    def emit_online(self) -> None:
        self.events.emit(self.snapshot())

    async def online_loop(self) -> None:
        while not self.stopping:
            await asyncio.sleep(self.online_interval)
            self.emit_online()

    async def send(self, peer: Peer, message: dict[str, Any]) -> bool:
        if peer.writer.is_closing():
            return False
        try:
            async with peer.write_lock:
                peer.writer.write(encode(message))
                await asyncio.wait_for(peer.writer.drain(), timeout=5)
            return True
        except (ConnectionError, OSError, asyncio.TimeoutError, RuntimeError):
            return False

    async def broadcast(self, room: str, message: dict[str, Any], exclude: Optional[int] = None) -> None:
        targets = [p for p in self.peers.values() if p.joined and p.room == room and p.identifier != exclude]
        if targets:
            await asyncio.gather(*(self.send(p, message) for p in targets), return_exceptions=True)

    async def join(self, peer: Peer, message: dict[str, Any]) -> None:
        if peer.joined:
            raise ProtocolError("already_joined")
        if message.get("protocol") != PROTOCOL or isinstance(message.get("protocol"), bool):
            raise ProtocolError("protocol_mismatch")
        if self.token:
            supplied = message.get("proof")
            if not isinstance(supplied, str) or not hmac.compare_digest(supplied, proof(self.token, peer.nonce)):
                raise ProtocolError("bad_token")
        peer.authenticated = True
        name = clean_text(message.get("name"), 24, label="name")
        room = room_name(message.get("room", "lobby"))
        if self.require_accounts and self.accounts is not None and not peer.account_id:
            raise ProtocolError("account_required")
        if peer.account_id:
            name = peer.account_username
        if len([p for p in self.peers.values() if p.joined]) >= self.max_players:
            raise ProtocolError("server_full")
        peer.guest_name = name if not peer.account_id else peer.guest_name or clean_text(message.get("name"), 24, label="name")
        peer.name, peer.room, peer.joined = name, room, True
        peers = [p.public() for p in self.peers.values() if p.joined and p.room == room and p.identifier != peer.identifier]
        await self.send(peer, {"type": "welcome", "id": peer.identifier, "room": room,
                               "max_players": self.max_players, "players": peers, "events": bool(self.events.enabled),
                               "accounts": self.accounts is not None, "accounts_required": self.require_accounts and self.accounts is not None})
        await self.broadcast(room, {"type": "joined", "player": peer.public()}, exclude=peer.identifier)
        self.events.emit({"type": "join", "source": "relay", "name": name, "room": room,
                          "player_id": peer.identifier, "online": len([p for p in self.peers.values() if p.joined])})
        self.emit_online()
        LOG.info("+ %s (#%d) room=%s from %s (%d/%d)", name, peer.identifier, room, peer.remote,
                 len([p for p in self.peers.values() if p.joined]), self.max_players)

    async def pose(self, peer: Peer, message: dict[str, Any]) -> None:
        if not peer.joined:
            raise ProtocolError("not_joined")
        peer.rate_limit("pose")
        scene = clean_text(message.get("scene", ""), 128, label="scene") if message.get("scene") else ""
        x, y, z = (coordinate(message.get(k)) for k in ("x", "y", "z"))
        qx, qy, qz, qw = (quaternion(message.get(k, default)) for k, default in
                           (("qx", 0), ("qy", 0), ("qz", 0), ("qw", 1)))
        norm = math.sqrt(qx*qx + qy*qy + qz*qz + qw*qw)
        if norm < 0.1 or norm > 10:
            raise ProtocolError("invalid_pose")
        peer.scene = scene
        peer.pose = {"x": x, "y": y, "z": z, "qx": qx/norm, "qy": qy/norm,
                     "qz": qz/norm, "qw": qw/norm}
        await self.broadcast(peer.room, {"type": "pose", "id": peer.identifier, "name": peer.name,
                                         "scene": scene, **peer.pose}, exclude=peer.identifier)

    def client_event(self, peer: Peer, message: dict[str, Any]) -> None:
        if not peer.joined:
            raise ProtocolError("not_joined")
        try:
            peer.rate_limit("event")
        except ProtocolError:
            if peer.event_count == 16:
                LOG.warning("Game diagnostics rate limit reached for %s; dropping excess diagnostics, not disconnecting", peer.name)
            return
        if not self.events.enabled:
            return
        data = message.get("event")
        if not isinstance(data, dict) or not isinstance(data.get("type"), str) or data["type"] not in {"game_log", "error", "outbound"}:
            return
        text = data.get("message")
        if not isinstance(text, str) or not text.strip():
            return
        level = data.get("level", "info")
        if not isinstance(level, str) or level not in {"info", "warning", "error"}:
            level = "info"
        source = data.get("source")
        event = {"type": data["type"], "source": source if isinstance(source, str) and source in {"game", "client"} else "game",
                 "level": level, "message": safe_event_text(text, 1600), "name": peer.name,
                 "room": peer.room, "player_id": peer.identifier}
        trace = data.get("trace_id")
        if isinstance(trace, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", trace):
            event["trace_id"] = trace
        self.events.emit(event)

    async def account(self, peer: Peer, message: dict[str, Any]) -> None:
        operation = message.get("operation")
        request = message.get("request")
        if not isinstance(request, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", request):
            raise ProtocolError("invalid_request")
        if operation not in {"register", "login", "resume", "link_code", "profile", "logout"}:
            raise ProtocolError("invalid_account_operation")
        if self.accounts is None:
            await self.send(peer, {"type": "account", "request": request, "ok": False, "error": "accounts_disabled", "message": "Accounts are disabled on this relay."})
            return
        if self.token and not peer.authenticated:
            await self.send(peer, {"type": "account", "request": request, "ok": False, "error": "bad_token", "message": "The relay token is not configured correctly."})
            return
        try:
            if operation in {"register", "login"}:
                function = self.accounts.register if operation == "register" else self.accounts.login
                result = await asyncio.to_thread(function, message.get("username"), message.get("password"))
            elif operation == "resume":
                result = await asyncio.to_thread(self.accounts.resume, message.get("session"))
            elif operation == "profile":
                result = await asyncio.to_thread(self.accounts.resume, message.get("session"))
                result.pop("session", None)
            elif operation == "link_code":
                result = await asyncio.to_thread(self.accounts.link_code, message.get("session"))
            else:
                await asyncio.to_thread(self.accounts.logout, message.get("session"))
                result = {}
            if operation in {"register", "login", "resume"}:
                peer.account_id, peer.account_username = result["id"], result["username"]
                if peer.joined:
                    await self.rename(peer, peer.account_username)
            elif operation == "logout":
                peer.account_id, peer.account_username = None, ""
                if peer.joined and not self.require_accounts and peer.guest_name:
                    await self.rename(peer, peer.guest_name)
            await self.send(peer, {"type": "account", "request": request, "ok": True, "result": result})
            if operation == "logout" and self.require_accounts and peer.joined:
                peer.leave_reason = "logged_out"
                peer.writer.close()
        except AccountError as error:
            await self.send(peer, {"type": "account", "request": request, "ok": False, "error": error.code, "message": error.message})
        except (sqlite3.Error, OSError):
            LOG.exception("Account storage failed")
            await self.send(peer, {"type": "account", "request": request, "ok": False, "error": "account_unavailable", "message": "Account storage is unavailable. Please try again later."})

    async def discord_link(self, peer: Peer, message: dict[str, Any]) -> None:
        if self.link_token:
            supplied = message.get("proof")
            if not isinstance(supplied, str) or not hmac.compare_digest(supplied, proof(self.link_token, peer.nonce)):
                await self.send(peer, {"type": "discord_link", "ok": False, "error": "bad_token", "message": "Discord link token is not configured correctly."})
                return
        elif not loopback_url("http://[" + peer.remote + "]" if ":" in peer.remote else "http://" + peer.remote):
            await self.send(peer, {"type": "discord_link", "ok": False, "error": "link_token_required", "message": "Remote Discord linking requires REAVE_LINK_TOKEN on bot and relay."})
            return
        if self.accounts is None:
            await self.send(peer, {"type": "discord_link", "ok": False, "error": "accounts_disabled", "message": "Accounts are disabled on this relay."})
            return
        try:
            result = await asyncio.to_thread(self.accounts.link_discord, message.get("code"), message.get("discord_id"), message.get("discord_name", ""))
            await self.send(peer, {"type": "discord_link", "ok": True, "username": result["username"]})
        except AccountError as error:
            await self.send(peer, {"type": "discord_link", "ok": False, "error": error.code, "message": error.message})
        except (sqlite3.Error, OSError):
            LOG.exception("Discord link storage failed")
            await self.send(peer, {"type": "discord_link", "ok": False, "error": "account_unavailable", "message": "Account storage is unavailable. Please try again later."})

    async def rename(self, peer: Peer, name: str) -> None:
        if peer.name == name:
            return
        old = peer.name
        peer.name = name
        await self.broadcast(peer.room, {"type": "left", "id": peer.identifier, "name": old}, exclude=peer.identifier)
        await self.broadcast(peer.room, {"type": "joined", "player": peer.public()}, exclude=peer.identifier)
        self.emit_online()

    async def message(self, peer: Peer, message: dict[str, Any]) -> bool:
        kind = message.get("type")
        if not isinstance(kind, str):
            raise ProtocolError("invalid_message")
        peer.last_seen = time.monotonic()
        if kind == "discord_link":
            if peer.joined:
                raise ProtocolError("invalid_message")
            peer.rate_limit("account")
            await self.discord_link(peer, message)
            return False
        if kind == "account":
            if self.token and not peer.authenticated and message.get("proof") is not None:
                supplied = message.get("proof")
                if not isinstance(supplied, str) or not hmac.compare_digest(supplied, proof(self.token, peer.nonce)):
                    request = message.get("request")
                    await self.send(peer, {"type": "account", "request": request if isinstance(request, str) else "", "ok": False, "error": "bad_token", "message": "The relay token is not configured correctly."})
                    return True
                peer.authenticated = True
            if not self.token:
                peer.authenticated = True
            peer.rate_limit("account")
            await self.account(peer, message)
            return True
        if kind == "pose":
            await self.pose(peer, message)
            return True
        if kind == "event":
            self.client_event(peer, message)
            return True
        peer.rate_limit(kind)
        if kind == "join":
            await self.join(peer, message)
        elif kind == "ping":
            await self.send(peer, {"type": "pong"})
        elif kind == "pong":
            pass
        elif kind == "leave":
            peer.leave_reason = "left"
            return False
        else:
            raise ProtocolError("unknown_message")
        return True

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        address = writer.get_extra_info("peername")
        remote = str(address[0]) if address else "unknown"
        peer = Peer(writer, remote, next(self.ids))
        self.peers[peer.identifier] = peer
        try:
            if len(self.peers) > self.max_players + 8:
                await self.send(peer, {"type": "error", "reason": "server_full"})
                return
            if not await self.send(peer, {"type": "hello", "protocol": PROTOCOL, "version": VERSION,
                                          "nonce": peer.nonce, "accounts": self.accounts is not None,
                                          "accounts_required": self.require_accounts and self.accounts is not None}):
                return
            while not self.stopping:
                now = time.monotonic()
                if now - peer.last_seen >= self.timeout:
                    if peer.joined:
                        peer.leave_reason = "timeout"
                        LOG.info("- %s (#%d) timed out", peer.name, peer.identifier)
                    return
                if not peer.joined and now - peer.last_ping >= 10:
                    if self.accounts is not None and self.require_accounts:
                        await self.send(peer, {"type": "ping"})
                        peer.last_ping = now
                    else:
                        await self.send(peer, {"type": "error", "reason": "join_timeout"})
                        return
                if peer.joined and now - peer.last_ping >= 10:
                    await self.send(peer, {"type": "ping"})
                    peer.last_ping = now
                wait = max(0.05, min(10, self.timeout - (now - peer.last_seen)))
                try:
                    raw = await asyncio.wait_for(reader.readline(), timeout=wait)
                except asyncio.TimeoutError:
                    continue
                except (ValueError, asyncio.LimitOverrunError):
                    await self.send(peer, {"type": "error", "reason": "message_too_large"})
                    return
                if not raw:
                    return
                if len(raw) > MAX_LINE:
                    await self.send(peer, {"type": "error", "reason": "message_too_large"})
                    return
                if not raw.endswith(b"\n"):
                    await self.send(peer, {"type": "error", "reason": "invalid_frame"})
                    return
                try:
                    if not await self.message(peer, decode(raw)):
                        return
                except ProtocolError as error:
                    peer.leave_reason = str(error)
                    self.events.emit({"type": "error", "source": "relay", "level": "error", "reason": str(error),
                                      "message": "Rejected client message: " + str(error), "name": peer.name, "room": peer.room})
                    await self.send(peer, {"type": "error", "reason": str(error)})
                    return
        except (ConnectionError, OSError) as error:
            LOG.debug("connection %s: %s", remote, error)
        finally:
            self.peers.pop(peer.identifier, None)
            if peer.joined:
                await self.broadcast(peer.room, {"type": "left", "id": peer.identifier, "name": peer.name})
                self.events.emit({"type": "leave", "source": "relay", "name": peer.name, "room": peer.room,
                                  "player_id": peer.identifier, "reason": peer.leave_reason,
                                  "online": len([p for p in self.peers.values() if p.joined])})
                self.emit_online()
                LOG.info("- %s (#%d) room=%s", peer.name, peer.identifier, peer.room)
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def start(self) -> None:
        await self.events.start()
        self.server = await asyncio.start_server(self.handle, self.host, self.port, limit=MAX_LINE)
        self.port = self.server.sockets[0].getsockname()[1]
        self.events.emit({"type": "server_start", "source": "relay", "message": f"Community relay listening on port {self.port}; capacity {self.max_players}."})
        self.emit_online()
        if self.online_interval > 0 and self.events.enabled:
            self.online_task = asyncio.create_task(self.online_loop())
        LOG.info("Reave Community server v%s listening on %s:%d (TCP); max=%d; token=%s",
                 VERSION, self.host, self.port, self.max_players, "required" if self.token else "disabled")

    async def close(self) -> None:
        if self.stopping:
            return
        self.stopping = True
        if self.online_task is not None:
            self.online_task.cancel()
            try:
                await self.online_task
            except asyncio.CancelledError:
                pass
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        for peer in list(self.peers.values()):
            peer.writer.close()
        self.peers.clear()
        self.emit_online()
        self.events.emit({"type": "server_stop", "source": "relay", "message": "Community relay stopped."})
        await self.events.close()


def arguments(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Headless Reave Community relay (TCP, no game assets required).")
    parser.add_argument("--host", default="0.0.0.0", help="bind address (default: 0.0.0.0, all IPv4 interfaces)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="TCP port (default: 7777)")
    parser.add_argument("--max-players", type=int, default=16, help="global limit, 1-64 (default: 16)")
    parser.add_argument("--token", default=os.environ.get("REAVE_TOKEN", ""), help="shared token; prefer REAVE_TOKEN environment variable")
    parser.add_argument("--timeout", type=int, default=30, help="disconnect after seconds without traffic (minimum 10; default 30)")
    parser.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
    parser.add_argument("--events-url", default=os.environ.get("REAVE_EVENTS_URL", DEFAULT_EVENTS_URL), help="local Discord bot event receiver (default: http://127.0.0.1:8787/events)")
    parser.add_argument("--online-interval", type=int, default=60, help="seconds between Discord online snapshots; 0 disables periodic snapshots (default: 60)")
    parser.add_argument("--accounts-db", default=os.environ.get("REAVE_ACCOUNTS_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "accounts.sqlite3")), help="SQLite community account database (default: server/data/accounts.sqlite3)")
    parser.add_argument("--require-accounts", action="store_true", default=os.environ.get("REAVE_REQUIRE_ACCOUNTS", "0").strip().casefold() in {"1", "true", "yes", "on"}, help="require a community account before joining the relay (default: optional)")
    parser.add_argument("--link-token", default=os.environ.get("REAVE_LINK_TOKEN", ""), help="private Discord linking token; required only when the bot connects from another machine")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if not 1 <= args.max_players <= 64:
        parser.error("--max-players must be between 1 and 64")
    if args.timeout < 10:
        parser.error("--timeout must be at least 10")
    if len(args.token) > 128:
        parser.error("--token must be at most 128 characters")
    if len(args.link_token) > 128:
        parser.error("--link-token must be at most 128 characters")
    if args.online_interval < 0:
        parser.error("--online-interval cannot be negative")
    return args


async def main_async(args: argparse.Namespace) -> None:
    event_enabled = os.environ.get("REAVE_EVENTS_ENABLED", "1").strip().casefold() not in {"0", "false", "no", "off"}
    sink = EventSink(args.events_url, os.environ.get("REAVE_EVENTS_TOKEN", ""), enabled=event_enabled)
    handler = EventLogHandler(sink) if sink.enabled else None
    if handler is not None:
        LOG.addHandler(handler)
    if sink.enabled:
        LOG.info("Discord event forwarding: %s (%s); direct VR clients can forward game diagnostics through this relay", args.events_url, "bearer token" if sink.token else "loopback, no token required")
    else:
        LOG.warning("Discord event forwarding is disabled; direct VR logs stay local. Set REAVE_EVENTS_ENABLED=1 and a loopback URL, or configure a remote URL and token.")
    accounts = AccountStore(args.accounts_db)
    server = CommunityServer(args.host, args.port, args.max_players, args.token, args.timeout, sink, args.online_interval, accounts, args.require_accounts, args.link_token)
    LOG.info("Community accounts enabled; database: %s; login %s", args.accounts_db, "required to join" if args.require_accounts else "optional for existing relay clients")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    if sys.platform != "win32":
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass
    await server.start()
    try:
        await stop.wait()
    finally:
        LOG.info("server stopped")
        await server.close()
        accounts.close()
        if handler is not None:
            LOG.removeHandler(handler)


def main(argv: Optional[list[str]] = None) -> int:
    args = arguments(argv)
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, sqlite3.Error) as error:
        LOG.error("cannot start server: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
