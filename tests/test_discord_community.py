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
    from discord_bot.features import handle_message, safe_reward_role, target_error

    class Role:
        def __init__(self, position=1, name="Role", managed=False, dangerous=False):
            self.position, self.name, self.managed = position, name, managed
            self.permissions = SimpleNamespace(**{key: dangerous for key in ("administrator", "manage_guild", "manage_roles", "manage_channels", "kick_members", "ban_members", "moderate_members", "manage_messages", "manage_webhooks", "mention_everyone", "manage_threads")})

    class Member:
        def __init__(self, identifier, *, administrator=False, moderate=False, kick=False, ban=False, manage_messages=False, manage_channels=False, manage_guild=False, position=1, bot=False):
            self.id = identifier
            self.display_name = f"Member{identifier}"
            self.name = self.display_name
            self.bot = bot
            self.guild_permissions = SimpleNamespace(administrator=administrator, moderate_members=moderate, kick_members=kick, ban_members=ban,
                                                      manage_messages=manage_messages, manage_channels=manage_channels, manage_guild=manage_guild)
            self.top_role = Role(position)
            self.roles = []
            self.send = AsyncMock()
            self.timeout = AsyncMock()
            self.kick = AsyncMock()
            self.ban = AsyncMock()
            self.add_roles = AsyncMock()
            self.display_avatar = None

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
            self.me = Member(999999999999999999, position=100, bot=True)
            self.default_role = Role(0, "@everyone")
            self.modlog = Channel(222222222222222222, "📋・mod-log")
            self.reports = Channel(333333333333333333, "🚨・reports")
            self.text_channels = [self.modlog, self.reports]
            self.channels = self.text_channels
            self.roles = [self.default_role]
            self.member_count = 10
            self.created_at = None
            self.icon = None
            self.reward = Role(10, "Reward")
            self.reward.id = 444444444444444444

        def get_channel(self, identifier):
            return next((channel for channel in self.text_channels if channel.id == identifier), None)

        def get_role(self, identifier):
            return self.reward if self.reward.id == identifier else None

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
            expected = {"help", "ping", "rank", "leaderboard", "levelconfig", "levelrole", "resetxp", "warn", "warnings", "clearwarnings", "modhistory", "timeout", "untimeout", "kick", "ban", "unban", "purge", "slowmode", "modlog", "automod", "report", "announce", "serverinfo", "userinfo", "avatar"}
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
