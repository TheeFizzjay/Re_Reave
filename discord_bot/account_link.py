"""Private bot-to-relay Discord account linking; no Discord token reaches players."""

import asyncio
import hashlib
import hmac
import json
import os
import re


class LinkError(Exception):
    pass


def normalize(value):
    if not isinstance(value, str):
        raise LinkError("Enter the 10-character code shown in the game.")
    value = value.replace("-", "").replace(" ", "").upper()
    if len(value) != 10 or any(c not in "ABCDEFGHJKLMNPQRSTUVWXYZ23456789" for c in value):
        raise LinkError("Enter the 10-character code shown in the game.")
    return value[:5] + "-" + value[5:]


async def link(code, discord_id, discord_name="", host=None, port=None, token=None):
    code = normalize(code)
    if not isinstance(discord_id, str) or not re.fullmatch(r"[0-9]{17,20}", discord_id):
        raise LinkError("Discord did not provide a valid account ID.")
    host = host if host is not None else os.environ.get("REAVE_RELAY_HOST", "127.0.0.1")
    if port is None:
        try:
            port = int(os.environ.get("REAVE_RELAY_PORT", "7777"))
        except ValueError:
            raise LinkError("REAVE_RELAY_PORT must be a number.") from None
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise LinkError("REAVE_RELAY_PORT must be between 1 and 65535.")
    token = token if token is not None else os.environ.get("REAVE_LINK_TOKEN", "")
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=5)
    except (OSError, asyncio.TimeoutError, ValueError):
        raise LinkError("The community relay is offline or unreachable. Ask a developer to start it.") from None
    try:
        hello = json.loads((await asyncio.wait_for(reader.readline(), timeout=5)).decode("utf-8"))
        if not isinstance(hello, dict) or hello.get("type") != "hello" or not isinstance(hello.get("nonce"), str):
            raise LinkError("The community relay did not send a valid greeting.")
        message = {"type": "discord_link", "code": code, "discord_id": discord_id, "discord_name": str(discord_name)[:64]}
        if token:
            message["proof"] = hmac.new(token.encode("utf-8"), ("reave-community-v1:" + hello["nonce"]).encode("ascii"), hashlib.sha256).hexdigest()
        writer.write((json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8"))
        await writer.drain()
        result = json.loads((await asyncio.wait_for(reader.readline(), timeout=5)).decode("utf-8"))
        if not isinstance(result, dict) or result.get("type") != "discord_link":
            raise LinkError("The relay did not return a Discord link result.")
        if not result.get("ok"):
            raise LinkError(str(result.get("message", "That link code is invalid or expired."))[:200])
        return str(result.get("username", "your account"))
    except (asyncio.TimeoutError, OSError, UnicodeDecodeError, ValueError):
        raise LinkError("The community relay did not respond. Please try again.") from None
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (OSError, asyncio.TimeoutError):
            pass
