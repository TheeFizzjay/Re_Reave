"""Private Discord log routing and setup tests; no Discord connection is made."""

import asyncio
import importlib.util
import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from discord_bot.events import CHANNEL_NAMES, LOG_CATEGORY, LOG_CHANNELS, channel_slug, event_channels, event_display, sanitize, validate_event


class EventTests(unittest.TestCase):
    def test_direct_bot_start_explains_missing_discord_dependency(self):
        environment = os.environ.copy()
        environment.pop("PYTHONPATH", None)
        environment["PYTHONNOUSERSITE"] = "1"
        result = subprocess.run([sys.executable, "-S", str(ROOT / "discord_bot" / "bot.py")],
                                cwd=ROOT, env=environment, capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing Discord bot dependency", result.stderr)
        self.assertIn("pip install", result.stderr)
        self.assertIn("requirements.txt", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        with tempfile.TemporaryDirectory() as directory:
            copied = Path(directory) / "bot.py"
            copied.write_bytes((ROOT / "discord_bot" / "bot.py").read_bytes())
            result = subprocess.run([sys.executable, "-S", str(copied)], cwd=directory,
                                    env=environment, capture_output=True, text=True, timeout=5)
        self.assertIn("discord.py>=2.4,<3", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_windows_launcher_installs_for_the_selected_python(self):
        script = (ROOT / "discord_bot" / "start-bot.bat").read_text(encoding="utf-8")
        self.assertIn('set "PYTHON=py -3"', script)
        self.assertIn('set "PYTHON=python"', script)
        self.assertIn('%PYTHON% -m pip install --disable-pip-version-check -r "%SCRIPT_DIR%requirements.txt"', script)
        self.assertIn('%PYTHON% -m pip install --disable-pip-version-check "discord.py>=2.4,<3"', script)
        self.assertIn('%PYTHON% "%SCRIPT_DIR%bot.py"', script)

    def test_channel_names_and_routing(self):
        self.assertEqual(channel_slug("📥・game-logs"), "game-logs")
        self.assertEqual(channel_slug("🧾 LOGS"), "logs")
        self.assertEqual(len(LOG_CHANNELS), 7)
        self.assertEqual(event_channels({"type": "join"}), ("joins-leaves",))
        self.assertEqual(event_channels({"type": "online"}), ("online-status",))
        self.assertEqual(event_channels({"type": "game_log", "level": "error"}), ("game-logs", "errors"))
        self.assertEqual(event_channels({"type": "game_log", "level": "warning"}), ("game-logs",))
        self.assertEqual(event_channels({"type": "outbound"}), ("outbound",))
        self.assertEqual(event_channels({"type": "bot_log"}), ("bot-logs",))
        self.assertIn("errors", CHANNEL_NAMES)

    def test_game_warning_is_not_displayed_as_an_error(self):
        warning = {"type": "game_log", "level": "warning", "message": "curl: (7) Failed to connect to www.facebook.com port 443"}
        self.assertEqual(event_display(warning)[0], "Game warning")
        self.assertEqual(event_channels(warning), ("game-logs",))
        self.assertEqual(event_display({"type": "game_log", "level": "info", "message": "ready"})[0], "Game log")
        self.assertEqual(event_display({"type": "game_log", "level": "error", "message": "Trace ID: -826143806_639385065486252530_0"})[0], "Game error")

    def test_redaction_preserves_trace_and_timestamps(self):
        text = "[17:56:12.248] C:\\Users\\Jay\\Reave\\GameAssembly.dll token=supersecret https://example.test/private?key=hidden 203.0.113.9 @everyone TRACE ID: -1050598968_639335013722179822_0"
        result = sanitize(text)
        self.assertIn("[17:56:12.248]", result)
        self.assertIn("C:\\Users\\<user>\\Reave\\GameAssembly.dll", result)
        self.assertIn("token=[REDACTED]", result)
        self.assertNotIn("supersecret", result)
        self.assertNotIn("hidden", result)
        self.assertIn("https://example.test/[path-redacted]", result)
        self.assertIn("[IP]", result)
        self.assertIn("@ everyone", result)
        self.assertIn("-1050598968_639335013722179822_0", result)
        self.assertIn("127.0.0.1", sanitize("relay 127.0.0.1:7777"))
        self.assertIn("::1", sanitize("loopback ::1"))
        self.assertIn("[IPv6]", sanitize("remote 2001:db8::1"))
        self.assertNotIn("hidden", sanitize('REAVE_EVENTS_TOKEN=hidden {"token":"hidden"}'))
        self.assertNotIn("account-secret", sanitize('session=account-secret link_code=ABCDE-FGHIJ'))

    def test_validation_is_whitelisted(self):
        event = validate_event({"type": "online", "source": "relay", "online": 2, "max_players": 16,
                                "rooms": {"lobby": 2}, "players": [{"id": 3, "name": "Jay", "room": "lobby"}],
                                "token": "do-not-forward"})
        self.assertEqual(event["online"], 2)
        self.assertEqual(event["rooms"], {"lobby": 2})
        self.assertNotIn("token", event)
        self.assertIn("received_at", event)
        self.assertIn("2 / 16", event_display(event)[1])
        with self.assertRaises(ValueError):
            validate_event({"type": "unknown"})
        with self.assertRaises(ValueError):
            validate_event([])


if importlib.util.find_spec("discord"):
    import discord
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from discord_bot.bot import EventHTTP, LEAD, MOD, TEAM, bot, ensure_log_channels, log_overwrites

    class FakeRole:
        def __init__(self, name):
            self.name = name

    class FakeUser:
        def __init__(self, administrator=True, is_bot=False):
            self.guild_permissions = SimpleNamespace(administrator=administrator)
            self.bot = is_bot
            self.display_name = "Admin"
            self.add_roles = AsyncMock()

    class FakeChannel:
        def __init__(self, name, topic=None):
            self.name, self.topic = name, topic
            self.edits = []
            self.sent = []

        async def send(self, **kwargs):
            self.sent.append(kwargs)
            return object()

        async def edit(self, **kwargs):
            self.edits.append(kwargs)
            if "topic" in kwargs:
                self.topic = kwargs["topic"]

        async def history(self, limit=20):
            if False:
                yield None

    class FakeCategory:
        def __init__(self, name):
            self.name = name
            self.text_channels = []
            self.edits = []

        async def edit(self, **kwargs):
            self.edits.append(kwargs)

        async def create_text_channel(self, name, **kwargs):
            channel = FakeChannel(name, kwargs.get("topic"))
            channel.edits.append(kwargs)
            self.text_channels.append(channel)
            return channel

    class FakeGuild:
        def __init__(self):
            self.id = 123
            self.default_role = FakeRole("@everyone")
            self.me = FakeRole("bot")
            self.roles = [self.default_role, FakeRole(MOD)]
            self.categories = []

        async def create_role(self, name, **kwargs):
            role = FakeRole(name)
            self.roles.append(role)
            return role

        async def create_category(self, name, **kwargs):
            category = FakeCategory(name)
            category.edits.append(kwargs)
            self.categories.append(category)
            return category

    class DiscordSetupTests(unittest.IsolatedAsyncioTestCase):
        async def test_client_startup_keeps_discord_http(self):
            from discord_bot.bot import Bot
            instance = Bot()
            discord_http = instance.http
            self.assertIsInstance(discord_http, discord.http.HTTPClient)
            async with instance:
                self.assertIs(instance.http, discord_http)
                self.assertIs(discord_http.loop, asyncio.get_running_loop())
                self.assertIsNone(instance.event_http)

        async def test_event_receiver_lifecycle_is_separate(self):
            from discord_bot.bot import Bot
            instance = Bot()
            discord_http = instance.http
            with patch.dict("os.environ", {"REAVE_EVENTS_TOKEN": "test-token", "REAVE_EVENTS_PORT": "8787"}), \
                    patch("discord_bot.bot.EventHTTP") as receiver_type, \
                    patch.object(instance.tree, "sync", new_callable=AsyncMock) as sync:
                receiver = receiver_type.return_value
                receiver.start = AsyncMock()
                receiver.close = AsyncMock()
                async with instance:
                    await instance.setup_hook()
                    self.assertIs(instance.http, discord_http)
                    self.assertIs(instance.event_http, receiver)
                    receiver.start.assert_awaited_once()
                    await instance.command_sync_task
                    sync.assert_awaited_once()
                receiver.close.assert_awaited_once()
                self.assertIs(instance.http, discord_http)

        async def test_invalid_receiver_port_leaves_discord_http_intact(self):
            from discord_bot.bot import Bot
            instance = Bot()
            discord_http = instance.http
            with patch.dict("os.environ", {"REAVE_EVENTS_TOKEN": "test-token", "REAVE_EVENTS_PORT": "invalid"}), \
                    patch.object(instance.tree, "sync", new_callable=AsyncMock), self.assertLogs(level="WARNING"):
                async with instance:
                    await instance.setup_hook()
                    self.assertIs(instance.http, discord_http)
                    self.assertIsNone(instance.event_http)
                    await instance.command_sync_task

        async def test_prefix_setupupdate_is_admin_only(self):
            from discord_bot.bot import Bot
            instance = Bot()
            guild = FakeGuild()
            channel = FakeChannel("general")
            user = FakeUser(administrator=False)
            message = SimpleNamespace(guild=guild, author=user, content="!setupupdate", channel=channel)
            await instance.on_message(message)
            self.assertEqual(guild.categories, [])
            self.assertEqual(channel.sent[0]["content"], "Admins only.")
            user.add_roles.assert_not_awaited()

        async def test_prefix_setupupdate_ignores_dms_bots_and_other_messages(self):
            from discord_bot.bot import Bot
            instance = Bot()
            guild = FakeGuild()
            channel = FakeChannel("general")
            for target, user, content in ((None, FakeUser(), "!setupupdate"),
                                          (guild, FakeUser(is_bot=True), "!setupupdate"),
                                          (guild, FakeUser(), "hello !setupupdate"),
                                          (guild, FakeUser(), "!setupupdate extra")):
                await instance.on_message(SimpleNamespace(guild=target, author=user, content=content, channel=channel))
            self.assertEqual(guild.categories, [])
            self.assertEqual(channel.sent, [])

        async def test_prefix_and_slash_setupupdate_share_idempotent_setup(self):
            from discord_bot.bot import Bot
            instance = Bot()
            guild = FakeGuild()
            channel = FakeChannel("general")
            user = FakeUser()
            message = SimpleNamespace(guild=guild, author=user, content="  !SeTuPuPdAtE  ", channel=channel)
            await instance.on_message(message)
            self.assertIn("Created:", channel.sent[0]["content"])
            self.assertEqual(len(guild.categories), 1)
            self.assertEqual(len(guild.categories[0].text_channels), 7)
            user.add_roles.assert_awaited_once()
            interaction = SimpleNamespace(guild=guild, user=user,
                response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                followup=SimpleNamespace(send=AsyncMock()))
            with patch("discord_bot.bot.bot", instance):
                await bot.tree.get_command("setupupdate").callback(interaction)
            interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
            interaction.followup.send.assert_awaited_once()
            self.assertIn("nothing was duplicated", interaction.followup.send.await_args.args[0])
            self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])
            self.assertEqual(len(guild.categories), 1)
            self.assertEqual(len(guild.categories[0].text_channels), 7)
            user.add_roles.assert_awaited_once()

        def test_gateway_diagnostics_can_be_enabled_without_changing_the_token(self):
            from discord_bot.bot import main
            with patch.dict("os.environ", {"DISCORD_TOKEN": "test-token", "REAVE_BOT_GATEWAY_DIAGNOSTICS": "1"}), \
                    patch("discord_bot.bot.configure_gateway_logging") as configure, \
                    patch("discord_bot.bot.bot.run") as run:
                main()
            configure.assert_called_once_with(True)
            run.assert_called_once_with("test-token")

        async def test_real_gateway_events_are_filtered_without_exposing_secrets(self):
            from discord.gateway import DiscordWebSocket, ReconnectWebSocket
            from discord_bot.gateway_diagnostics import GatewayDiagnostics, configure_gateway_logging
            logger = logging.getLogger("discord.gateway")
            previous_level, previous_filters = logger.level, list(logger.filters)
            try:
                configure_gateway_logging(True)
                socket = SimpleNamespace(close=AsyncMock())
                websocket = DiscordWebSocket(socket, loop=asyncio.get_running_loop())
                websocket.shard_id = None
                websocket.shard_count = None
                websocket.token = "private-token"
                websocket._connection = SimpleNamespace(_activity=None, _status=None, _intents=discord.Intents.default())
                websocket._initial_identify = True
                websocket.call_hooks = AsyncMock()
                websocket.send_as_json = AsyncMock()
                websocket._discord_parsers = {"READY": lambda data: None}
                with self.assertLogs("discord", level="DEBUG") as captured:
                    await websocket.identify()
                    websocket.sequence = 1
                    websocket.session_id = "private-session"
                    await websocket.resume()
                    with self.assertRaises(ReconnectWebSocket) as invalidation:
                        await websocket.received_message(json.dumps({"op": 9, "d": False}))
                    self.assertFalse(invalidation.exception.resume)
                    await websocket.received_message(json.dumps({"op": 0, "t": "READY", "s": 1,
                        "d": {"session_id": "private-session", "resume_gateway_url": "wss://gateway.example/"}}))
                output = "\n".join(captured.output)
                self.assertIn("IDENTIFY", output)
                self.assertIn("RESUME", output)
                self.assertIn("session has been invalidated", output)
                self.assertIn("has connected to Gateway", output)
                self.assertNotIn("private-token", output)
                self.assertNotIn("private-session", output)
                self.assertNotIn("WebSocket Event", output)
                identify, resume = [call.args[0] for call in websocket.send_as_json.await_args_list]
                self.assertEqual(identify["op"], 2)
                self.assertEqual(identify["d"]["token"], "private-token")
                self.assertEqual(resume["op"], 6)
                self.assertEqual(resume["d"]["session_id"], "private-session")
            finally:
                for current in list(logger.filters):
                    if isinstance(current, GatewayDiagnostics):
                        logger.removeFilter(current)
                for original in previous_filters:
                    if original not in logger.filters:
                        logger.addFilter(original)
                logger.setLevel(previous_level)

        def test_missing_message_content_intent_has_actionable_error(self):
            from discord_bot.bot import main
            with patch.dict("os.environ", {"DISCORD_TOKEN": "test-token"}), \
                    patch("discord_bot.bot.bot.run", side_effect=discord.PrivilegedIntentsRequired(None)):
                with self.assertRaisesRegex(SystemExit, "Enable Message Content Intent"):
                    main()

        def test_rejected_token_has_actionable_error_without_echoing_it(self):
            from discord_bot.bot import main
            with patch.dict("os.environ", {"DISCORD_TOKEN": "private-invalid-token"}), \
                    patch("discord_bot.bot.bot.run", side_effect=discord.LoginFailure("invalid")):
                with self.assertRaises(SystemExit) as error:
                    main()
            message = str(error.exception)
            self.assertIn("401", message)
            self.assertIn(".env", message)
            self.assertIn("Bot Token", message)
            self.assertNotIn("private-invalid-token", message)

        async def test_prefix_works_while_slash_sync_is_pending(self):
            from discord_bot.bot import Bot
            instance = Bot()
            self.assertTrue(instance.intents.message_content)
            self.assertTrue(instance.intents.guild_messages)
            started, release = asyncio.Event(), asyncio.Event()

            async def slow_sync():
                started.set()
                await release.wait()

            guild = FakeGuild()
            channel = FakeChannel("general")
            message = SimpleNamespace(guild=guild, author=FakeUser(), content="!setupupdate", channel=channel)
            with patch.dict("os.environ", {"REAVE_EVENTS_TOKEN": ""}), patch.object(instance.tree, "sync", side_effect=slow_sync):
                async with instance:
                    await instance.setup_hook()
                    await started.wait()
                    self.assertFalse(instance.command_sync_task.done())
                    await instance.on_message(message)
                    self.assertEqual(len(guild.categories), 1)
                    self.assertIn("Created:", channel.sent[0]["content"])
                    release.set()
                    await instance.command_sync_task

        async def test_setupupdate_is_idempotent_and_private(self):
            guild = FakeGuild()
            category, created = await ensure_log_channels(guild)
            self.assertEqual(category.name, LOG_CATEGORY)
            self.assertEqual(len(category.text_channels), 7)
            self.assertEqual(len(created), 8)
            roles = {role.name: role for role in guild.roles}
            permissions = log_overwrites(guild, roles)
            self.assertFalse(permissions[guild.default_role].view_channel)
            self.assertTrue(permissions[roles[LEAD]].view_channel)
            self.assertFalse(permissions[roles[LEAD]].send_messages)
            self.assertTrue(permissions[roles[TEAM]].view_channel)
            self.assertTrue(permissions[guild.me].send_messages)
            self.assertNotIn(roles[MOD], permissions)
            _, second = await ensure_log_channels(guild)
            self.assertEqual(second, [])
            self.assertEqual(len(category.text_channels), 7)
            self.assertTrue(all(channel.edits for channel in category.text_channels))

        def test_commands_are_registered(self):
            command = bot.tree.get_command("setupupdate")
            self.assertIsNotNone(command)
            self.assertTrue(command.default_permissions.administrator)
            self.assertIsNotNone(bot.tree.get_command("online"))
            self.assertIsNotNone(bot.tree.get_command("make"))
            self.assertIsNotNone(bot.tree.get_command("link"))

        async def test_link_code_is_private_in_dm_and_guild(self):
            from discord_bot.bot import Bot, LinkAccount
            instance = Bot(); channel = FakeChannel("general"); user = FakeUser()
            with patch("discord_bot.bot.link_reply", new_callable=AsyncMock, return_value="linked") as reply:
                await instance.on_message(SimpleNamespace(guild=None, author=user, content="!link ABCDE-FGHIJ", channel=channel))
                reply.assert_awaited_once_with(user, "ABCDE-FGHIJ")
                self.assertEqual(channel.sent[-1]["content"], "linked")
            delete = AsyncMock()
            await instance.on_message(SimpleNamespace(guild=FakeGuild(), author=user, content="!link ABCDE-FGHIJ", channel=channel, delete=delete))
            delete.assert_awaited_once()
            self.assertIn("DM me", channel.sent[-1]["content"])
            self.assertNotIn("ABCDE-FGHIJ", channel.sent[-1]["content"])
            interaction = SimpleNamespace(response=SimpleNamespace(send_modal=AsyncMock()))
            await bot.tree.get_command("link").callback(interaction)
            self.assertIsInstance(interaction.response.send_modal.await_args.args[0], LinkAccount)

        async def test_events_go_only_to_their_private_channels(self):
            from discord_bot.bot import Bot
            guild = FakeGuild()
            category, _ = await ensure_log_channels(guild)
            instance = Bot()
            await instance.publish(guild, validate_event({"type": "join", "source": "relay", "name": "Jay", "room": "lobby"}))
            joins = next(channel for channel in category.text_channels if channel_slug(channel.name) == "joins-leaves")
            game = next(channel for channel in category.text_channels if channel_slug(channel.name) == "game-logs")
            self.assertEqual(len(joins.sent), 1)
            self.assertEqual(len(game.sent), 0)
            await instance.publish(guild, validate_event({"type": "game_log", "source": "game", "level": "error", "message": "failed"}))
            errors = next(channel for channel in category.text_channels if channel_slug(channel.name) == "errors")
            self.assertEqual(len(game.sent), 1)
            self.assertEqual(len(errors.sent), 1)

        async def test_missing_channels_are_reported_and_flushed_after_setup(self):
            from discord_bot.bot import Bot
            instance = Bot()
            guild = FakeGuild()
            self.assertEqual(len(instance.channel_status(guild)), 7)
            event = validate_event({"type": "game_log", "source": "game", "message": "Trace ID: -826143806_639385065486252530_0"})
            await instance.publish(guild, event)
            await instance.publish(guild, validate_event({"type": "online", "source": "relay", "online": 2}))
            self.assertEqual(len(instance.pending_events[guild.id]), 1)
            await instance.update_setup(guild, FakeUser())
            category = guild.categories[0]
            game = next(channel for channel in category.text_channels if channel_slug(channel.name) == "game-logs")
            online = next(channel for channel in category.text_channels if channel_slug(channel.name) == "online-status")
            self.assertEqual(len(game.sent), 1)
            self.assertIn("-826143806_639385065486252530_0", game.sent[0]["embed"].description)
            self.assertEqual(len(online.sent), 1)
            self.assertEqual(instance.channel_status(guild), [])
            self.assertEqual(instance.pending_events.get(guild.id, []), [])

        async def test_loopback_receiver_needs_no_token_and_reports_missing_channels(self):
            class FakeBot:
                def __init__(self):
                    self.events = []
                def is_ready(self):
                    return True
                def target_guild(self):
                    return SimpleNamespace(id=123)
                def channel_status(self, guild, keys=None):
                    return ["game-logs"] if keys is not None else ["game-logs", "errors"]
                def enqueue(self, event):
                    self.events.append(event); return True
            receiver = EventHTTP(FakeBot(), "")
            app = web.Application(); app.router.add_post("/events", receiver.events); app.router.add_get("/health", receiver.health)
            async with TestClient(TestServer(app)) as client:
                response = await client.post("/events", json={"type": "game_log", "message": "test"})
                self.assertEqual(response.status, 202)
                self.assertEqual((await response.json())["missing_channels"], ["game-logs"])
                response = await client.get("/health")
                self.assertEqual(response.status, 200)
                self.assertFalse((await response.json())["private_channels_ready"])
            with self.assertRaisesRegex(ValueError, "REAVE_EVENTS_TOKEN"):
                await EventHTTP(FakeBot(), "", "0.0.0.0").start()

        async def test_http_receiver_authenticates_and_validates(self):
            class FakeBot:
                def __init__(self):
                    self.events = []
                def is_ready(self):
                    return True
                def target_guild(self):
                    return object()
                def enqueue(self, event):
                    self.events.append(event)
                    return True
            fake = FakeBot()
            receiver = EventHTTP(fake, "secret")
            app = web.Application()
            app.router.add_post("/events", receiver.events)
            async with TestClient(TestServer(app)) as client:
                response = await client.post("/events", json={"type": "join"})
                self.assertEqual(response.status, 401)
                response = await client.post("/events", headers={"Authorization": "Bearer secret"}, json={"type": "bogus"})
                self.assertEqual(response.status, 400)
                response = await client.post("/events", headers={"Authorization": "Bearer secret"}, json={"type": "join", "name": "Jay"})
                self.assertEqual(response.status, 202)
            self.assertEqual(fake.events[0]["type"], "join")
            self.assertNotIn("secret", str(fake.events))


if __name__ == "__main__":
    unittest.main()
