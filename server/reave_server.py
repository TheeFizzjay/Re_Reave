#!/usr/bin/env python3
"""Reave Community headless relay. Python 3.10+, standard library only."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import itertools
import json
import logging
import math
import os
import re
import secrets
import signal
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Optional

PROTOCOL = 1
VERSION = "1.0.0"
DEFAULT_PORT = 7777
MAX_LINE = 4096
ROOM_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
LOG = logging.getLogger("reave.community")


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
    room: str = ""
    scene: Optional[str] = None
    pose: Optional[dict[str, float]] = None
    joined: bool = False
    last_seen: float = field(default_factory=time.monotonic)
    last_ping: float = field(default_factory=time.monotonic)
    pose_window: float = field(default_factory=time.monotonic)
    pose_count: int = 0
    message_window: float = field(default_factory=time.monotonic)
    message_count: int = 0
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
                 token: str = "", timeout: int = 30):
        if not 0 <= port <= 65535:
            raise ValueError("port must be between 0 and 65535")
        if not 1 <= max_players <= 64:
            raise ValueError("max players must be between 1 and 64")
        if timeout < 10:
            raise ValueError("timeout must be at least 10 seconds")
        if len(token) > 128:
            raise ValueError("token must be at most 128 characters")
        self.host = host
        self.port = port
        self.max_players = max_players
        self.token = token
        self.timeout = timeout
        self.peers: dict[int, Peer] = {}
        self.ids = itertools.count(1)
        self.server: Optional[asyncio.AbstractServer] = None
        self.stopping = False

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
        name = clean_text(message.get("name"), 24, label="name")
        room = room_name(message.get("room", "lobby"))
        if len([p for p in self.peers.values() if p.joined]) >= self.max_players:
            raise ProtocolError("server_full")
        peer.name, peer.room, peer.joined = name, room, True
        peers = [p.public() for p in self.peers.values() if p.joined and p.room == room and p.identifier != peer.identifier]
        await self.send(peer, {"type": "welcome", "id": peer.identifier, "room": room,
                               "max_players": self.max_players, "players": peers})
        await self.broadcast(room, {"type": "joined", "player": peer.public()}, exclude=peer.identifier)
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

    async def message(self, peer: Peer, message: dict[str, Any]) -> bool:
        kind = message.get("type")
        if not isinstance(kind, str):
            raise ProtocolError("invalid_message")
        peer.last_seen = time.monotonic()
        if kind == "pose":
            await self.pose(peer, message)
            return True
        peer.rate_limit(kind)
        if kind == "join":
            await self.join(peer, message)
        elif kind == "ping":
            await self.send(peer, {"type": "pong"})
        elif kind == "pong":
            pass
        elif kind == "leave":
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
                                          "nonce": peer.nonce}):
                return
            while not self.stopping:
                now = time.monotonic()
                if now - peer.last_seen >= self.timeout:
                    if peer.joined:
                        LOG.info("- %s (#%d) timed out", peer.name, peer.identifier)
                    return
                if not peer.joined and now - peer.last_ping >= 10:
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
                    await self.send(peer, {"type": "error", "reason": str(error)})
                    return
        except (ConnectionError, OSError) as error:
            LOG.debug("connection %s: %s", remote, error)
        finally:
            self.peers.pop(peer.identifier, None)
            if peer.joined:
                await self.broadcast(peer.room, {"type": "left", "id": peer.identifier, "name": peer.name})
                LOG.info("- %s (#%d) room=%s", peer.name, peer.identifier, peer.room)
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def start(self) -> None:
        self.server = await asyncio.start_server(self.handle, self.host, self.port, limit=MAX_LINE)
        self.port = self.server.sockets[0].getsockname()[1]
        LOG.info("Reave Community server v%s listening on %s:%d (TCP); max=%d; token=%s",
                 VERSION, self.host, self.port, self.max_players, "required" if self.token else "disabled")

    async def close(self) -> None:
        self.stopping = True
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        for peer in list(self.peers.values()):
            peer.writer.close()
        self.peers.clear()


def arguments(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Headless Reave Community relay (TCP, no game assets required).")
    parser.add_argument("--host", default="0.0.0.0", help="bind address (default: 0.0.0.0, all IPv4 interfaces)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="TCP port (default: 7777)")
    parser.add_argument("--max-players", type=int, default=16, help="global limit, 1-64 (default: 16)")
    parser.add_argument("--token", default=os.environ.get("REAVE_TOKEN", ""), help="shared token; prefer REAVE_TOKEN environment variable")
    parser.add_argument("--timeout", type=int, default=30, help="disconnect after seconds without traffic (minimum 10; default 30)")
    parser.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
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
    return args


async def main_async(args: argparse.Namespace) -> None:
    server = CommunityServer(args.host, args.port, args.max_players, args.token, args.timeout)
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
        await server.close()
        LOG.info("server stopped")


def main(argv: Optional[list[str]] = None) -> int:
    args = arguments(argv)
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        pass
    except OSError as error:
        LOG.error("cannot start server: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
