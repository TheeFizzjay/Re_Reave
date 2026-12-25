"""Persistent Discord levels, moderation, automod, and command tests."""

import importlib.util
import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from discord_bot.community import CommunityStore, SpamGuard, level_for_xp, progress, xp_for_level


class FixedRandom:
    def __init__(self, value):
        self.value = value

    def randint(self, minimum, maximum):
        return self.value


class CommunityStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = CommunityStore(":memory:")

    def tearDown(self):
        self.store.close()

    def test_level_formula_boundaries(self):
        self.assertEqual(xp_for_level(1), 0)
        self.assertEqual(xp_for_level(2), 100)
        self.assertEqual(xp_for_level(3), 300)
        self.assertEqual(level_for_xp(99), 1)
        self.assertEqual(level_for_xp(100), 2)
        self.assertEqual(level_for_xp(299), 2)
        self.assertEqual(level_for_xp(300), 3)
        self.assertEqual(progress(150), {"level": 2, "xp": 150, "current": 50, "needed": 200, "remaining": 150, "percent": 25})

    def test_xp_cooldown_guild_isolation_and_leaderboard(self):
        self.store.update_settings(1, xp_min=20, xp_max=20)
        first = self.store.award_xp(1, 10, "A", now=100, rng=FixedRandom(20))
        self.assertEqual((first["xp"], first["level"], first["leveled"]), (20, 1, False))
        self.assertIsNone(self.store.award_xp(1, 10, "A", now=159, rng=FixedRandom(20)))
        self.assertEqual(self.store.award_xp(1, 10, "A", now=160, rng=FixedRandom(20))["xp"], 40)
        self.assertEqual(self.store.award_xp(2, 10, "A", now=100, rng=FixedRandom(20))["xp"], 20)
        self.store.award_xp(1, 11, "B", now=100, rng=FixedRandom(20))
        self.assertEqual([row["user_id"] for row in self.store.leaderboard(1)], ["10", "11"])
        self.assertEqual(self.store.rank(1, 10)["rank"], 1)
        self.assertIsNone(self.store.rank(1, 12)["rank"])

    def test_persistence_and_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data" / "community.sqlite3"
            first = CommunityStore(path)
            first.update_settings(1, xp_min=100, xp_max=100, xp_cooldown=0)
            first.award_xp(1, 10, "A", now=100, rng=FixedRandom(100))
            first.close()
            second = CommunityStore(path)
            self.assertEqual(second.rank(1, 10)["level"], 2)
            self.assertEqual(second.settings(1)["xp_min"], 100)
            second.reset_xp(1, 10)
            self.assertEqual(second.rank(1, 10)["xp"], 0)
            second.close()

    def test_settings_validate_ranges_and_channel_ids(self):
        config = self.store.update_settings(1, levels_enabled=False, modlog_channel=123456789012345678)
        self.assertFalse(config["levels_enabled"])
        self.assertEqual(config["modlog_channel"], "123456789012345678")
        self.assertIsNone(self.store.award_xp(1, 10, "A", now=100))
        with self.assertRaisesRegex(ValueError, "Minimum XP"):
            self.store.update_settings(1, xp_min=50, xp_max=20)
        with self.assertRaises(ValueError):
            self.store.update_settings(1, spam_limit=21)
        with self.assertRaises(ValueError):
            self.store.update_settings(1, unknown=True)

    def test_level_roles_are_per_guild_and_replace_by_level(self):
        self.store.set_level_role(1, 5, 100)
        self.store.set_level_role(1, 5, 101)
        self.store.set_level_role(2, 5, 102)
        self.assertEqual(self.store.level_roles(1), [(5, "101")])
        self.assertEqual(self.store.level_roles(2), [(5, "102")])
        self.assertTrue(self.store.remove_level_role(1, 5))
        self.assertFalse(self.store.remove_level_role(1, 5))

    def test_preset_role_tracking_survives_reopen_and_manual_override(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "community.sqlite3"
            first = CommunityStore(path)
            first.set_level_role(1, 1, 100, preset=True)
            first.set_level_role(1, 2, 101)
            first.set_level_role(2, 1, 102, preset=True)
            first.close()
            second = CommunityStore(path)
            self.assertEqual(second.preset_level_roles(1), [(1, "100")])
            self.assertEqual(second.preset_level_roles(2), [(1, "102")])
            second.set_level_role(1, 1, 103)
            self.assertEqual(second.preset_level_roles(1), [])
            second.set_level_role(1, 2, 104, preset=True)
            self.assertTrue(second.remove_level_role(1, 2))
            self.assertEqual(second.preset_level_roles(1), [])
            second.close()

    def test_level_members_includes_saved_xp_only_for_requested_guild(self):
        self.store.update_settings(1, xp_min=100, xp_max=100, xp_cooldown=0)
        self.store.award_xp(1, 10, now=100, rng=FixedRandom(100))
        self.store.award_xp(1, 11, now=100, rng=FixedRandom(100))
        self.store.award_xp(1, 11, now=101, rng=FixedRandom(100))
        self.store.award_xp(2, 12, now=100, rng=FixedRandom(100))
        self.assertEqual(self.store.level_members(1), ["11", "10"])
        self.assertEqual(self.store.level_members(2), ["12"])

    def test_clear_legacy_level_roles_only_removes_mappings(self):
        self.store.set_level_role(1, 1, 100, preset=True)
        self.store.set_level_role(1, 2, 101)
        self.store.set_level_role(2, 1, 102, preset=True)
        self.assertEqual(self.store.clear_level_roles(1), 2)
        self.assertEqual(self.store.level_roles(1), [])
        self.assertEqual(self.store.preset_level_roles(1), [])
        self.assertEqual(self.store.level_roles(2), [(1, "102")])

    def test_warnings_and_case_history_are_persistent_and_clearable(self):
        first = self.store.add_case(1, 10, 20, "warn", "spam", target_name="Target", moderator_name="Staff")
        second = self.store.add_case(1, 10, 20, "warn", "repeat")
        self.assertEqual((first, second), (1, 2))
        self.assertEqual(len(self.store.warnings(1, 10)), 2)
        self.assertEqual(self.store.clear_warnings(1, 10), 2)
        self.assertEqual(self.store.warnings(1, 10), [])
        self.assertEqual(len(self.store.warnings(1, 10, include_cleared=True)), 2)
        self.assertEqual(self.store.add_case(1, 10, 20, "clearwarnings", "reviewed"), 3)
        self.assertEqual(len(self.store.history(1, 10)), 3)
        self.assertEqual(self.store.add_case(2, 10, 20, "warn", "other server"), 1)

    def test_automod_detects_spam_invites_mentions_and_throttles_audit(self):
        guard = SpamGuard()
        config = {"automod_enabled": True, "spam_limit": 3, "spam_seconds": 8, "mention_limit": 5, "block_invites": True}
        self.assertIsNone(guard.evaluate(1, 10, "a", now=100, config=config))
        self.assertIsNone(guard.evaluate(1, 10, "b", now=101, config=config))
        self.assertEqual(guard.evaluate(1, 10, "c", now=102, config=config), "Message spam detected.")
        self.assertTrue(guard.should_act(1, 10, now=102))
        self.assertFalse(guard.should_act(1, 10, now=103))
        self.assertEqual(guard.evaluate(1, 11, "https://discord.gg/example", now=103, config=config), "Discord invite links are disabled.")
        self.assertEqual(guard.evaluate(1, 12, "hello", mentions=5, now=103, config=config), "Too many mentions in one message.")
        self.assertIsNone(guard.evaluate(1, 13, "https://example.com", now=103, config=config))


if importlib.util.find_spec("discord"):
    import discord
    from discord_bot.bot import Bot
    from discord_bot.features import MODERATOR_FLAGS, MODERATOR_ROLE_NAME, handle_message, target_error

    class Role:
        def __init__(self, position=1, name="Role", managed=False, dangerous=False, identifier=None, colour=None, permissions=None, hoist=False, mentionable=False):
            self.id = identifier
            self.position, self.name, self.managed = position, name, managed
            self.colour = colour
            self.hoist, self.mentionable = hoist, mentionable
            self.permissions = permissions if permissions is not None else SimpleNamespace(**{key: dangerous for key in ("administrator", "manage_guild", "manage_roles", "manage_channels", "kick_members", "ban_members", "moderate_members", "manage_messages", "manage_webhooks", "mention_everyone", "manage_threads")})
            self.edit = AsyncMock(side_effect=self._edit)

        async def _edit(self, **kwargs):
            for key in ("colour", "permissions", "hoist", "mentionable", "position"):
                if key in kwargs:
                    setattr(self, key, kwargs[key])

    class Member:
        def __init__(self, identifier, *, administrator=False, moderate=False, kick=False, ban=False, manage_messages=False, manage_channels=False, manage_guild=False, manage_roles=False, position=1, bot=False):
            self.id = identifier
            self.display_name = f"Member{identifier}"
            self.name = self.display_name
            self.bot = bot
            self.guild_permissions = SimpleNamespace(administrator=administrator, moderate_members=moderate, kick_members=kick, ban_members=ban,
                                                      manage_messages=manage_messages, manage_channels=manage_channels, manage_guild=manage_guild, manage_roles=manage_roles)
            self.top_role = Role(position)
            self.roles = []
            self.send = AsyncMock()
            self.timeout = AsyncMock()
            self.kick = AsyncMock()
            self.ban = AsyncMock()
            self.add_roles = AsyncMock(side_effect=self._add_roles)
            self.remove_roles = AsyncMock(side_effect=self._remove_roles)
            self.display_avatar = None

        async def _add_roles(self, *roles, **kwargs):
            for role in roles:
                if role not in self.roles:
                    self.roles.append(role)

        async def _remove_roles(self, *roles, **kwargs):
            for role in roles:
                if role in self.roles:
                    self.roles.remove(role)

    class Channel:
        def __init__(self, identifier, name):
            self.id, self.name = identifier, name
            self.send = AsyncMock()
            self.purge = AsyncMock(return_value=[object(), object()])
            self.edit = AsyncMock()
            self.fetch_message = AsyncMock()

        def permissions_for(self, member):
            return SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)

    class Guild:
        def __init__(self):
            self.id = 123456789012345678
            self.owner_id = 111111111111111111
            self.name = "Reave"
            self.me = Member(999999999999999999, position=100, bot=True, manage_roles=True)
            self.default_role = Role(0, "@everyone", identifier=self.id)
            self.modlog = Channel(222222222222222222, "📋・mod-log")
            self.reports = Channel(333333333333333333, "🚨・reports")
            self.text_channels = [self.modlog, self.reports]
            self.channels = self.text_channels
            self.reward = Role(10, "Reward", identifier=444444444444444444)
            self.roles = [self.default_role, self.reward]
            self.members = []
            self.member_count = 10
            self.created_at = None
            self.icon = None
            self.next_role_id = 500000000000000000
            self.create_role = AsyncMock(side_effect=self._create_role)
            self.fetch_member = AsyncMock(side_effect=self._fetch_member)

        def get_channel(self, identifier):
            return next((channel for channel in self.text_channels if channel.id == identifier), None)

        def get_role(self, identifier):
            return next((role for role in self.roles if role.id == identifier), None)

        def get_member(self, identifier):
            return next((member for member in self.members if member.id == identifier), None)

        async def _fetch_member(self, identifier):
            member = self.get_member(identifier)
            if member is None:
                raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown member")
            return member

        async def _create_role(self, **kwargs):
            self.next_role_id += 1
            role = Role(20, kwargs["name"], identifier=self.next_role_id, colour=kwargs.get("colour"),
                        permissions=kwargs.get("permissions"), hoist=kwargs.get("hoist", False), mentionable=kwargs.get("mentionable", False))
            self.roles.append(role)
            return role

    class Response:
        def __init__(self):
            self.done = False
            self.sent = []
            self.deferred = 0

        def is_done(self):
            return self.done

        async def send_message(self, **kwargs):
            self.done = True
            self.sent.append(kwargs)

        async def defer(self, **kwargs):
            self.done = True
            self.deferred += 1

    class Interaction:
        def __init__(self, guild, user, channel=None):
            self.guild, self.user, self.channel = guild, user, channel or guild.modlog
            self.message = None
            self.message_reference = None
            self.response = Response()
            self.followup = SimpleNamespace(send=AsyncMock())

        def content(self):
            if self.followup.send.await_count:
                return self.followup.send.await_args.kwargs.get("content", "")
            return self.response.sent[-1].get("content", "") if self.response.sent else ""

    class DiscordCommunityTests(unittest.IsolatedAsyncioTestCase):
        async def asyncSetUp(self):
            self.bot = Bot()
            self.bot._community = CommunityStore(":memory:")
            self.guild = Guild()
            self.moderator = Member(100000000000000001, moderate=True, kick=True, ban=True, manage_messages=True, manage_channels=True, manage_guild=True, position=50)
            self.admin = Member(100000000000000003, administrator=True, manage_roles=True, position=80)
            self.target = Member(100000000000000002, position=10)

        async def asyncTearDown(self):
            await self.bot.close()

        def command(self, name):
            return self.bot.tree.get_command(name).callback

        def message(self, content, author=None, channel=None):
            return SimpleNamespace(guild=self.guild, author=author or self.target, content=content, channel=channel or self.guild.modlog,
                                   mentions=[], raw_mentions=[], raw_role_mentions=[], mention_everyone=False, delete=AsyncMock())

        def deletable(self, author=None, channel=None, identifier=300000000000000001):
            return SimpleNamespace(guild=self.guild, author=author or self.target, channel=channel or self.guild.modlog,
                                   id=identifier, content="message", delete=AsyncMock())

        async def test_commands_register_with_valid_options_and_member_intent(self):
            expected = {"help", "ping", "rank", "leaderboard", "levelconfig", "resetxp", "mod", "delete", "warn", "warnings", "clearwarnings", "modhistory", "timeout", "untimeout", "kick", "ban", "unban", "purge", "slowmode", "modlog", "automod", "automodcase", "report", "announce", "serverinfo", "userinfo", "avatar"}
            self.assertTrue(expected <= {command.name for command in self.bot.tree.get_commands()})
            self.assertIsNotNone(self.bot.tree.get_command("Delete message", type=discord.AppCommandType.message))
            self.assertIsNone(self.bot.tree.get_command("levelrole"))
            self.assertIsNone(self.bot.tree.get_command("levelroles"))
            self.assertTrue(self.bot.intents.message_content)
            self.assertTrue(self.bot.intents.members)
            for name in expected:
                command = self.bot.tree.get_command(name)
                data = command.to_dict(self.bot.tree)
                for option in data.get("options", []):
                    self.assertTrue(option["description"])
                    self.assertNotEqual(option["description"], "…")
                    self.assertLessEqual(len(option["description"]), 100)

        async def test_mod_creates_red_role_with_permissions_and_dms_guidance(self):
            interaction = Interaction(self.guild, self.admin)
            await self.command("mod")(interaction, self.target)
            role = self.guild.roles[-1]
            self.assertEqual(role.name, MODERATOR_ROLE_NAME)
            self.assertEqual(role.colour.value, discord.Colour.red().value)
            self.assertTrue(all(getattr(role.permissions, flag) for flag in MODERATOR_FLAGS))
            self.assertFalse(role.permissions.administrator)
            self.assertFalse(role.permissions.manage_roles)
            self.target.add_roles.assert_awaited_once_with(role, reason=f"Moderator role granted by {self.admin.display_name}")
            self.target.send.assert_awaited_once()
            guidance = self.target.send.await_args.args[0]
            for text in ("/kick", "/timeout", "/ban", "/delete", "rules", "respectful", "automod"):
                self.assertIn(text, guidance)
            self.assertIn("sent by DM", interaction.content())
            self.assertEqual(self.bot.community_store().history(self.guild.id)[0]["action"], "mod")

        async def test_mod_reuses_and_repairs_existing_role_without_duplicate_assignment(self):
            role = Role(20, "Moderator", identifier=600000000000000001, colour=discord.Colour.blue(),
                        permissions=discord.Permissions(view_audit_log=True))
            self.guild.roles.append(role)
            first = Interaction(self.guild, self.admin)
            await self.command("mod")(first, self.target)
            second = Interaction(self.guild, self.admin)
            await self.command("mod")(second, self.target)
            self.guild.create_role.assert_not_awaited()
            role.edit.assert_awaited_once()
            self.assertEqual(role.colour.value, discord.Colour.red().value)
            self.assertTrue(all(getattr(role.permissions, flag) for flag in MODERATOR_FLAGS))
            self.assertTrue(role.permissions.view_audit_log)
            self.target.add_roles.assert_awaited_once()
            self.assertEqual(self.target.send.await_count, 2)
            self.assertIn("already has", second.content())

        async def test_mod_requires_admin_and_refuses_unsafe_roles(self):
            denied = Interaction(self.guild, self.moderator)
            await self.command("mod")(denied, self.target)
            self.assertIn("Administrator", denied.content())
            self.guild.create_role.assert_not_awaited()
            role = Role(20, "Moderator", identifier=600000000000000001, permissions=discord.Permissions(administrator=True))
            self.guild.roles.append(role)
            unsafe = Interaction(self.guild, self.admin)
            await self.command("mod")(unsafe, self.target)
            self.assertIn("broader", unsafe.content())
            self.target.add_roles.assert_not_awaited()

        async def test_granted_moderator_can_use_kick_timeout_ban_and_delete(self):
            await self.command("mod")(Interaction(self.guild, self.admin), self.target)
            victim = Member(100000000000000004, position=1)
            await self.command("kick")(Interaction(self.guild, self.target), victim, "Rule violation")
            await self.command("timeout")(Interaction(self.guild, self.target), victim, 5, "Cooldown")
            await self.command("ban")(Interaction(self.guild, self.target), victim, 0, "Repeated abuse")
            message = self.deletable(author=victim)
            await self.command("delete")(Interaction(self.guild, self.target), message, None)
            victim.kick.assert_awaited_once()
            victim.timeout.assert_awaited_once()
            victim.ban.assert_awaited_once()
            message.delete.assert_awaited_once()

        async def test_mod_dm_failure_still_assigns_and_returns_guidance(self):
            self.target.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "DM disabled")
            interaction = Interaction(self.guild, self.admin)
            await self.command("mod")(interaction, self.target)
            self.target.add_roles.assert_awaited_once()
            self.assertIn("DMs are closed", interaction.content())
            self.assertIn("/kick", interaction.content())
            self.assertEqual(self.bot.community_store().history(self.guild.id)[0]["action"], "mod")

        async def test_delete_slash_accepts_message_id_and_server_link(self):
            first = self.deletable()
            second = self.deletable(identifier=300000000000000002)
            self.guild.modlog.fetch_message.side_effect = [first, second]
            by_id = Interaction(self.guild, self.moderator)
            await self.command("delete")(by_id, str(first.id), "Spam")
            by_link = Interaction(self.guild, self.moderator)
            link = f"https://discord.com/channels/{self.guild.id}/{self.guild.modlog.id}/{second.id}"
            await self.command("delete")(by_link, link, None)
            first.delete.assert_awaited_once()
            second.delete.assert_awaited_once()
            self.assertEqual(self.guild.modlog.fetch_message.await_count, 2)
            self.assertIn("Case #1", by_id.content())
            self.assertIn("Case #2", by_link.content())
            self.assertEqual(self.bot.community_store().history(self.guild.id)[0]["action"], "delete")

        async def test_delete_context_menu_and_interaction_reply_target(self):
            context_target = self.deletable()
            context = Interaction(self.guild, self.moderator)
            command = self.bot.tree.get_command("Delete message", type=discord.AppCommandType.message)
            await command.callback(context, context_target)
            context_target.delete.assert_awaited_once()
            slash_target = self.deletable(identifier=300000000000000002)
            slash = Interaction(self.guild, self.moderator)
            slash.message = slash_target
            await self.command("delete")(slash, None, None)
            slash_target.delete.assert_awaited_once()

        async def test_literal_delete_reply_fetches_target_and_removes_command(self):
            target = self.deletable()
            command = self.message("/delete spam", author=self.moderator)
            command.id = 300000000000000003
            command.reference = SimpleNamespace(message_id=target.id, resolved=None, channel_id=self.guild.modlog.id, guild_id=self.guild.id)
            self.guild.modlog.fetch_message.return_value = target
            await handle_message(self.bot, command)
            target.delete.assert_awaited_once()
            command.delete.assert_awaited_once()
            self.moderator.send.assert_awaited_once()
            self.assertIn("Deleted message", self.moderator.send.await_args.args[0])
            self.assertEqual(self.bot.community_store().rank(self.guild.id, self.moderator.id)["xp"], 0)

        async def test_delete_requires_permission_and_never_guesses_a_message(self):
            target = self.deletable()
            unauthorized = self.message("/delete", author=self.target)
            unauthorized.reference = SimpleNamespace(message_id=target.id, resolved=target, channel_id=self.guild.modlog.id, guild_id=self.guild.id)
            await handle_message(self.bot, unauthorized)
            target.delete.assert_not_awaited()
            self.assertIn("Manage Messages", self.guild.modlog.send.await_args.args[0])
            missing = self.message("/delete", author=self.moderator)
            await handle_message(self.bot, missing)
            self.assertIn("Reply to a message", self.guild.modlog.send.await_args.args[0])
            slash = Interaction(self.guild, self.moderator)
            await self.command("delete")(slash, None, None)
            self.assertIn("message link or ID", slash.content())
            target.delete.assert_not_awaited()

        async def test_delete_rejects_other_server_links(self):
            interaction = Interaction(self.guild, self.moderator)
            await self.command("delete")(interaction, f"https://discord.com/channels/999/{self.guild.modlog.id}/300000000000000001", None)
            self.assertIn("this server", interaction.content())
            self.guild.modlog.fetch_message.assert_not_awaited()

        async def test_warn_is_private_persistent_and_logged(self):
            interaction = Interaction(self.guild, self.moderator)
            await self.command("warn")(interaction, self.target, "Spam")
            self.assertIn("Case #1", interaction.content())
            self.assertEqual(self.bot.community_store().warnings(self.guild.id, self.target.id)[0]["reason"], "Spam")
            self.target.send.assert_awaited_once()
            self.guild.modlog.send.assert_awaited_once()
            self.assertEqual(self.guild.modlog.send.await_args.kwargs["embed"].title, "Moderation case #1: warn")

        async def test_non_moderator_cannot_warn(self):
            interaction = Interaction(self.guild, Member(100000000000000003))
            await self.command("warn")(interaction, self.target, "Spam")
            self.assertEqual(interaction.content(), "Moderators only.")
            self.assertEqual(self.bot.community_store().warnings(self.guild.id, self.target.id), [])

        async def test_timeout_and_purge_record_cases(self):
            interaction = Interaction(self.guild, self.moderator)
            await self.command("timeout")(interaction, self.target, 10, "Cooldown")
            self.target.timeout.assert_awaited_once_with(timedelta(minutes=10), reason="Cooldown")
            self.assertIn("Case #1", interaction.content())
            purge = Interaction(self.guild, self.moderator)
            await self.command("purge")(purge, 2, None)
            self.guild.modlog.purge.assert_awaited_once_with(limit=2)
            self.assertIn("Case #2", purge.content())

        async def test_automod_deletes_repeated_messages_without_duplicate_cases(self):
            self.bot.community_store().update_settings(self.guild.id, automod_enabled=True, block_invites=True, spam_limit=0, mention_limit=0)
            first = self.message("https://discord.gg/example")
            second = self.message("https://discord.gg/example")
            await handle_message(self.bot, first)
            await handle_message(self.bot, second)
            first.delete.assert_awaited_once()
            second.delete.assert_awaited_once()
            self.assertEqual(len(self.bot.community_store().history(self.guild.id)), 1)
            self.assertEqual(self.bot.community_store().rank(self.guild.id, self.target.id)["xp"], 0)

        async def test_level_up_announces_without_assigning_legacy_roles(self):
            self.bot.community_store().update_settings(self.guild.id, xp_min=100, xp_max=100, xp_cooldown=0)
            self.bot.community_store().set_level_role(self.guild.id, 2, self.guild.reward.id)
            message = self.message("Hello Reave")
            await handle_message(self.bot, message)
            self.assertEqual(self.bot.community_store().rank(self.guild.id, self.target.id)["level"], 2)
            self.target.add_roles.assert_not_awaited()
            self.target.remove_roles.assert_not_awaited()
            self.guild.modlog.send.assert_awaited_once()
            self.assertEqual(self.guild.modlog.send.await_args.kwargs["embed"].title, "Level up!")

        async def test_reset_xp_does_not_change_roles(self):
            self.bot.community_store().update_settings(self.guild.id, xp_min=100, xp_max=100, xp_cooldown=0)
            self.bot.community_store().award_xp(self.guild.id, self.target.id, now=100, rng=FixedRandom(100))
            self.target.roles = [self.guild.reward]
            interaction = Interaction(self.guild, self.moderator)
            await self.command("resetxp")(interaction, self.target, True)
            self.assertEqual(self.bot.community_store().rank(self.guild.id, self.target.id)["xp"], 0)
            self.assertEqual(self.target.roles, [self.guild.reward])
            self.target.add_roles.assert_not_awaited()
            self.target.remove_roles.assert_not_awaited()

        async def test_prefix_rank_and_help_do_not_award_xp(self):
            for content in ("!help", "!rank", "!leaderboard"):
                message = self.message(content)
                await handle_message(self.bot, message)
            self.assertEqual(self.guild.modlog.send.await_count, 3)
            self.assertEqual(self.bot.community_store().rank(self.guild.id, self.target.id)["xp"], 0)

        async def test_recognized_and_public_link_prefixes_cannot_bypass_conduct(self):
            first = self.message("!help 736237362827", author=self.moderator)
            await handle_message(self.bot, first)
            first.delete.assert_awaited_once()
            self.moderator.timeout.assert_awaited_once_with(timedelta(minutes=5), reason="Reave automod case #1: test")
            self.assertEqual(self.bot.community_store().automod_case(self.guild.id, 1)["rule"], "test")
            self.assertEqual(self.bot.community_store().rank(self.guild.id, self.moderator.id)["xp"], 0)
            second = self.message("!link 736237362827")
            await self.bot.on_message(second)
            second.delete.assert_awaited_once()
            self.target.timeout.assert_awaited_once_with(timedelta(minutes=5), reason="Reave automod case #2: test")
            self.assertEqual(self.bot.community_store().automod_case(self.guild.id, 2)["rule"], "test")

        async def test_uncached_edits_are_checked_without_duplicate_cached_scans(self):
            after = self.message("Evan you suck")
            after.id = 300000000000000001
            self.guild.modlog.fetch_message = AsyncMock(return_value=after)
            self.bot.get_guild = lambda identifier: self.guild if identifier == self.guild.id else None
            payload = SimpleNamespace(cached_message=None, guild_id=self.guild.id, channel_id=self.guild.modlog.id,
                                      message_id=after.id, data={"content": after.content})
            await self.bot.on_raw_message_edit(payload)
            self.guild.modlog.fetch_message.assert_awaited_once_with(after.id)
            self.target.timeout.assert_awaited_once()
            payload.cached_message = after
            await self.bot.on_raw_message_edit(payload)
            self.guild.modlog.fetch_message.assert_awaited_once()

        async def test_prefix_moderation_replies_to_staff_privately(self):
            message = self.message("!warn <@100000000000000002> Spam", author=self.moderator)
            message.mentions = [self.target]
            await handle_message(self.bot, message)
            message.delete.assert_awaited_once()
            self.moderator.send.assert_awaited_once()
            self.assertIn("Case #1", self.moderator.send.await_args.args[0])
            self.assertEqual(self.bot.community_store().warnings(self.guild.id, self.target.id)[0]["reason"], "Spam")

        async def test_report_goes_to_staff_channel_privately(self):
            interaction = Interaction(self.guild, self.target)
            await self.command("report")(interaction, "Please investigate", None)
            self.assertIn("privately", interaction.content())
            self.guild.reports.send.assert_awaited_once()
            self.assertEqual(self.guild.reports.send.await_args.kwargs["embed"].title, "Member report")

        async def test_hierarchy_safety(self):
            self.assertIn("higher role", target_error(self.guild, self.target, self.moderator))
            self.assertIn("server owner", target_error(self.guild, self.moderator, Member(self.guild.owner_id, position=1)))


if __name__ == "__main__":
    unittest.main()
