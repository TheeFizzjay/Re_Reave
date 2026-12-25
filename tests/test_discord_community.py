"""Persistent Discord levels, moderation, automod, and command tests."""

import asyncio
import importlib.util
import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from discord_bot.community import CommunityStore, SpamGuard, level_for_xp, progress, xp_for_level
from discord_bot.level_roles import LEVEL_ROLES, ROLE_PAGES, role_page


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

    def test_catalog_has_fifty_unique_roles_and_five_pages(self):
        self.assertEqual([role.level for role in LEVEL_ROLES], list(range(1, 51)))
        self.assertEqual([role.name for role in LEVEL_ROLES[:5]], ["1", "2", "3", "4", "5"])
        self.assertEqual(len({role.name for role in LEVEL_ROLES}), 50)
        self.assertTrue(all(1 <= len(role.name) <= 100 and 0 <= role.color <= 0xFFFFFF for role in LEVEL_ROLES))
        self.assertEqual(ROLE_PAGES, 5)
        self.assertEqual([role.level for page in range(1, 6) for role in role_page(page)], list(range(1, 51)))
        for page in (0, 6, True, "1"):
            with self.assertRaises(ValueError):
                role_page(page)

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
    from discord_bot.features import handle_message, matching_role_name, safe_reward_role, setup_level_roles, sync_known_members, target_error

    class Role:
        def __init__(self, position=1, name="Role", managed=False, dangerous=False, identifier=None, colour=None):
            self.id = identifier
            self.position, self.name, self.managed = position, name, managed
            self.colour = colour
            self.permissions = SimpleNamespace(**{key: dangerous for key in ("administrator", "manage_guild", "manage_roles", "manage_channels", "kick_members", "ban_members", "moderate_members", "manage_messages", "manage_webhooks", "mention_everyone", "manage_threads")})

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
            role = Role(20, kwargs["name"], identifier=self.next_role_id, colour=kwargs.get("colour"))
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
            self.target = Member(100000000000000002, position=10)

        async def asyncTearDown(self):
            await self.bot.close()

        def command(self, name):
            return self.bot.tree.get_command(name).callback

        def message(self, content, author=None, channel=None):
            return SimpleNamespace(guild=self.guild, author=author or self.target, content=content, channel=channel or self.guild.modlog,
                                   mentions=[], raw_mentions=[], raw_role_mentions=[], mention_everyone=False, delete=AsyncMock())

        async def test_commands_register_with_valid_options_and_no_extra_intent(self):
            expected = {"help", "ping", "rank", "leaderboard", "levelconfig", "levelrole", "levelroles", "resetxp", "warn", "warnings", "clearwarnings", "modhistory", "timeout", "untimeout", "kick", "ban", "unban", "purge", "slowmode", "modlog", "automod", "report", "announce", "serverinfo", "userinfo", "avatar"}
            self.assertTrue(expected <= {command.name for command in self.bot.tree.get_commands()})
            self.assertTrue(self.bot.intents.message_content)
            self.assertFalse(self.bot.intents.members)
            for name in expected:
                command = self.bot.tree.get_command(name)
                data = command.to_dict(self.bot.tree)
                for option in data.get("options", []):
                    self.assertTrue(option["description"])
                    self.assertNotEqual(option["description"], "…")
                    self.assertLessEqual(len(option["description"]), 100)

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

        async def test_level_up_announces_and_assigns_safe_reward(self):
            self.bot.community_store().update_settings(self.guild.id, xp_min=100, xp_max=100, xp_cooldown=0)
            self.bot.community_store().set_level_role(self.guild.id, 2, self.guild.reward.id)
            message = self.message("Hello Reave")
            await handle_message(self.bot, message)
            self.assertEqual(self.bot.community_store().rank(self.guild.id, self.target.id)["level"], 2)
            self.target.add_roles.assert_awaited_once_with(self.guild.reward, reason="Reave level 2 reward")
            self.guild.modlog.send.assert_awaited_once()
            self.assertEqual(self.guild.modlog.send.await_args.kwargs["embed"].title, "Level up!")

        async def test_setup_creates_fifty_and_reuses_matching_roles_without_duplicates(self):
            numeric = Role(10, "Level 1", identifier=600000000000000001)
            themed = Role(11, "Ember Scout", identifier=600000000000000006)
            self.guild.roles.extend([numeric, themed])
            interaction = Interaction(self.guild, self.moderator)
            await self.command("levelroles")(interaction)
            self.assertIn("48 created, 2 reused, 0 custom", interaction.content())
            self.assertEqual(interaction.response.deferred, 1)
            self.assertEqual(len(self.bot.community_store().level_roles(self.guild.id)), 50)
            self.assertEqual(self.guild.create_role.await_count, 48)
            self.assertEqual(dict(self.bot.community_store().level_roles(self.guild.id))[1], str(numeric.id))
            self.assertEqual(dict(self.bot.community_store().level_roles(self.guild.id))[6], str(themed.id))
            first_call = self.guild.create_role.await_args_list[0].kwargs
            self.assertEqual(first_call["name"], "2")
            self.assertEqual(first_call["permissions"].value, 0)
            self.assertFalse(first_call["hoist"])
            self.assertFalse(first_call["mentionable"])
            self.assertEqual(first_call["colour"].value, LEVEL_ROLES[1].color)
            again = Interaction(self.guild, self.moderator)
            await self.command("levelroles")(again)
            self.assertIn("0 created, 50 reused, 0 custom", again.content())
            self.assertEqual(self.guild.create_role.await_count, 48)
            self.assertEqual(len(self.bot.community_store().preset_level_roles(self.guild.id)), 50)

        async def test_concurrent_setup_is_idempotent(self):
            original = self.guild._create_role

            async def delayed(**kwargs):
                await asyncio.sleep(0)
                return await original(**kwargs)

            self.guild.create_role.side_effect = delayed
            first, second = await asyncio.gather(setup_level_roles(self.bot, self.guild), setup_level_roles(self.bot, self.guild))
            self.assertEqual((first["created"], second["created"]), (50, 0))
            self.assertEqual(second["reused"], 50)
            self.assertEqual(self.guild.create_role.await_count, 50)
            self.assertEqual(len(self.bot.community_store().level_roles(self.guild.id)), 50)

        async def test_setup_preserves_manual_rewards_and_recreates_missing_presets(self):
            self.bot.community_store().set_level_role(self.guild.id, 6, self.guild.reward.id)
            first = await setup_level_roles(self.bot, self.guild)
            self.assertEqual((first["created"], first["custom"]), (49, 1))
            self.assertEqual(dict(self.bot.community_store().level_roles(self.guild.id))[6], str(self.guild.reward.id))
            self.assertNotIn("🔥 Ember Scout", [role.name for role in self.guild.roles])
            target_id = dict(self.bot.community_store().level_roles(self.guild.id))[10]
            target_role = self.guild.get_role(int(target_id))
            self.guild.roles.remove(target_role)
            second = await setup_level_roles(self.bot, self.guild)
            self.assertEqual((second["created"], second["reused"], second["custom"]), (1, 48, 1))
            replacement = dict(self.bot.community_store().level_roles(self.guild.id))[10]
            self.assertNotEqual(replacement, target_id)
            self.assertEqual(sum(role.name == target_role.name for role in self.guild.roles), 1)

        async def test_setup_skips_unsafe_matching_roles_without_duplicating(self):
            unsafe = Role(101, "2", identifier=600000000000000002)
            dangerous = Role(10, "Ember Scout", dangerous=True, identifier=600000000000000006)
            self.guild.roles.extend([unsafe, dangerous])
            result = await setup_level_roles(self.bot, self.guild)
            self.assertEqual(result["created"], 48)
            self.assertEqual([level for level, _ in result["skipped"]], [2, 6])
            self.assertIn("above the bot", result["skipped"][0][1])
            self.assertIn("moderation/admin", result["skipped"][1][1])
            self.assertEqual(sum(role.name == "2" for role in self.guild.roles), 1)
            self.assertEqual(sum(role.name == "Ember Scout" for role in self.guild.roles), 1)
            self.assertNotIn(2, dict(self.bot.community_store().level_roles(self.guild.id)))

        async def test_levelroles_lists_pages_and_rejects_nonadmins(self):
            interaction = Interaction(self.guild, self.moderator)
            await self.command("levelroles")(interaction, "list", 5, None)
            self.assertIn("41–50", interaction.content())
            self.assertIn("🏆 Reave Legend", interaction.content())
            self.assertNotIn("🔥 Ember Scout", interaction.content())
            invalid = Interaction(self.guild, self.moderator)
            await self.command("levelroles")(invalid, "list", 6, None)
            self.assertIn("Page must be 1–5", invalid.content())
            denied = Interaction(self.guild, self.target)
            await self.command("levelroles")(denied)
            self.assertIn("Admins", denied.content())
            self.guild.create_role.assert_not_awaited()
            self.assertTrue(matching_role_name("Level 1", LEVEL_ROLES[0]))
            self.assertTrue(matching_role_name("Level 6: Ember Scout", LEVEL_ROLES[5]))

        async def test_prefix_setup_alias_replies_privately(self):
            message = self.message("!levelroles", author=self.moderator)
            await handle_message(self.bot, message)
            self.assertEqual(self.guild.create_role.await_count, 50)
            message.delete.assert_awaited_once()
            self.moderator.send.assert_awaited_once()
            self.assertIn("50 created", self.moderator.send.await_args.args[0])
            self.assertEqual(self.bot.community_store().rank(self.guild.id, self.moderator.id)["xp"], 0)

        async def test_prefix_list_falls_back_to_channel_when_dms_are_disabled(self):
            self.moderator.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "DM disabled")
            message = self.message("!levelroles list 2", author=self.moderator)
            await handle_message(self.bot, message)
            message.delete.assert_awaited_once()
            self.guild.modlog.send.assert_awaited_once()
            self.assertIn("11–20", self.guild.modlog.send.await_args.args[0])
            self.assertIn("🧿 Relic Keeper", self.guild.modlog.send.await_args.args[0])

        async def test_setup_requires_bot_manage_roles_and_reuses_fetched_roles(self):
            self.guild.me.guild_permissions.manage_roles = False
            denied = await setup_level_roles(self.bot, self.guild)
            self.assertIn("Manage Roles", denied["error"])
            self.guild.create_role.assert_not_awaited()
            self.guild.me.guild_permissions.manage_roles = True
            remote = Role(10, "1", identifier=600000000000000001)
            self.guild.fetch_roles = AsyncMock(return_value=[self.guild.default_role, remote])
            result = await setup_level_roles(self.bot, self.guild)
            self.assertEqual((result["created"], result["reused"]), (49, 1))
            self.assertEqual(dict(self.bot.community_store().level_roles(self.guild.id))[1], str(remote.id))
            self.guild.fetch_roles.assert_awaited_once()

        async def test_targeted_sync_and_duplicate_role_ids_keep_the_highest(self):
            store = self.bot.community_store()
            store.set_level_role(self.guild.id, 1, self.guild.reward.id)
            store.set_level_role(self.guild.id, 2, self.guild.reward.id)
            store.update_settings(self.guild.id, xp_min=100, xp_max=100, xp_cooldown=0)
            store.award_xp(self.guild.id, self.target.id, now=100, rng=FixedRandom(100))
            interaction = Interaction(self.guild, self.moderator)
            await self.command("levelroles")(interaction, "sync", None, self.target)
            self.assertIn("updated", interaction.content())
            self.target.add_roles.assert_awaited_once_with(self.guild.reward, reason="Reave level 2 reward")
            self.target.remove_roles.assert_not_awaited()
            again = Interaction(self.guild, self.moderator)
            await self.command("levelroles")(again, "sync", None, self.target)
            self.assertIn("already up to date", again.content())
            self.assertEqual(self.target.add_roles.await_count, 1)

        async def test_highest_reward_replaces_older_roles_and_keeps_unrelated_roles(self):
            store = self.bot.community_store()
            store.update_settings(self.guild.id, xp_min=100, xp_max=100, xp_cooldown=0, level_announcements=False)
            roles = {}
            for level in (1, 2, 3):
                role = Role(level, f"Reward {level}", identifier=600000000000000000 + level)
                self.guild.roles.append(role)
                roles[level] = role
                store.set_level_role(self.guild.id, level, role.id)
            self.target.roles = [roles[1], self.guild.reward]
            await handle_message(self.bot, self.message("hello"))
            self.target.add_roles.assert_awaited_once_with(roles[2], reason="Reave level 2 reward")
            self.target.remove_roles.assert_awaited_once_with(roles[1], reason="Reave highest level role only")
            self.assertEqual(self.target.roles, [self.guild.reward, roles[2]])
            await handle_message(self.bot, self.message("again"))
            self.assertEqual(self.target.add_roles.await_count, 1)
            await handle_message(self.bot, self.message("third"))
            self.target.add_roles.assert_awaited_with(roles[3], reason="Reave level 3 reward")
            self.target.remove_roles.assert_awaited_with(roles[2], reason="Reave highest level role only")
            self.assertEqual(self.target.roles, [self.guild.reward, roles[3]])

        async def test_first_message_and_cooldown_reconcile_roles(self):
            store = self.bot.community_store()
            low = Role(10, "Low", identifier=600000000000000001)
            high = Role(11, "High", identifier=600000000000000002)
            self.guild.roles.extend([low, high])
            store.set_level_role(self.guild.id, 1, low.id)
            store.set_level_role(self.guild.id, 2, high.id)
            await handle_message(self.bot, self.message("hello"))
            self.target.add_roles.assert_awaited_once_with(low, reason="Reave level 1 reward")
            self.target.roles = [high]
            await handle_message(self.bot, self.message("cooldown"))
            self.assertEqual(self.target.add_roles.await_count, 2)
            self.target.remove_roles.assert_awaited_once_with(high, reason="Reave highest level role only")
            self.assertEqual(self.target.roles, [low])

        async def test_failed_replacement_keeps_previous_role(self):
            store = self.bot.community_store()
            low = Role(10, "Low", identifier=600000000000000001)
            high = Role(11, "High", identifier=600000000000000002)
            self.guild.roles.extend([low, high])
            store.set_level_role(self.guild.id, 1, low.id)
            store.set_level_role(self.guild.id, 2, high.id)
            store.update_settings(self.guild.id, xp_min=100, xp_max=100, xp_cooldown=0)
            store.award_xp(self.guild.id, self.target.id, now=100, rng=FixedRandom(100))
            self.target.roles = [low]
            self.target.add_roles.side_effect = discord.HTTPException(SimpleNamespace(status=500, reason="Failure"), "failure")
            with self.assertLogs(level="WARNING"):
                await handle_message(self.bot, self.message("hello"))
            self.target.remove_roles.assert_not_awaited()
            self.assertEqual(self.target.roles, [low])

        async def test_reset_xp_reconciles_to_level_one(self):
            low = Role(10, "Low", identifier=600000000000000001)
            high = Role(11, "High", identifier=600000000000000002)
            self.guild.roles.extend([low, high])
            store = self.bot.community_store()
            store.set_level_role(self.guild.id, 1, low.id)
            store.set_level_role(self.guild.id, 2, high.id)
            store.update_settings(self.guild.id, xp_min=100, xp_max=100, xp_cooldown=0)
            store.award_xp(self.guild.id, self.target.id, now=100, rng=FixedRandom(100))
            self.target.roles = [high]
            interaction = Interaction(self.guild, self.moderator)
            await self.command("resetxp")(interaction, self.target, True)
            self.assertEqual(store.rank(self.guild.id, self.target.id)["xp"], 0)
            self.assertEqual(self.target.roles, [low])
            self.target.remove_roles.assert_awaited_once_with(high, reason="Reave highest level role only")

        async def test_setup_backfills_saved_xp_and_cached_members_without_member_intent(self):
            store = self.bot.community_store()
            store.update_settings(self.guild.id, xp_min=100, xp_max=100, xp_cooldown=0)
            for timestamp in (100, 101, 102):
                store.award_xp(self.guild.id, self.target.id, now=timestamp, rng=FixedRandom(100))
            offline = 100000000000000003
            store.award_xp(self.guild.id, offline, now=100, rng=FixedRandom(100))
            cached = Member(100000000000000004)
            self.guild.members = [self.target, cached, self.guild.me]
            result = await setup_level_roles(self.bot, self.guild)
            self.assertEqual(result["created"], 50)
            self.assertEqual(result["members"], {"checked": 2, "updated": 2, "unavailable": 1, "errors": 0})
            self.assertEqual([role.name for role in self.target.roles], ["3"])
            self.assertEqual([role.name for role in cached.roles], ["1"])
            self.guild.fetch_member.assert_awaited_once_with(offline)
            self.assertFalse(self.bot.intents.members)
            again = await sync_known_members(self.bot, self.guild)
            self.assertEqual(again, {"checked": 2, "updated": 0, "unavailable": 1, "errors": 0})

        async def test_prefix_rank_and_help_do_not_award_xp(self):
            for content in ("!help", "!rank", "!leaderboard"):
                message = self.message(content)
                await handle_message(self.bot, message)
            self.assertEqual(self.guild.modlog.send.await_count, 3)
            self.assertEqual(self.bot.community_store().rank(self.guild.id, self.target.id)["xp"], 0)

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

        async def test_hierarchy_and_reward_safety(self):
            self.assertIn("higher role", target_error(self.guild, self.target, self.moderator))
            self.assertIn("server owner", target_error(self.guild, self.moderator, Member(self.guild.owner_id, position=1)))
            self.assertTrue(safe_reward_role(self.guild, self.guild.reward))
            self.assertFalse(safe_reward_role(self.guild, Role(10, dangerous=True)))
            self.assertFalse(safe_reward_role(self.guild, Role(101)))


if __name__ == "__main__":
    unittest.main()
