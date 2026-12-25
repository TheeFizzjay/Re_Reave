"""Conduct automod, administrator review, and timeout renewal tests."""

import importlib.util
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from discord_bot.community import CommunityStore


if importlib.util.find_spec("discord"):
    import discord
    from discord_bot.automod import (AutomodReviewView, DISCORD_TIMEOUT_MINUTES, MILD_TIMEOUT_MINUTES,
                                     SEVERE_TIMEOUT_MINUTES, TEST_TRIGGER, admin_members, classify_conduct,
                                     handle_conduct_message, register_review_views, renew_due_timeouts, renew_member_cases, review_case)

    class Member:
        def __init__(self, identifier, *, admin=False, bot=False, guild=None):
            self.id = identifier
            self.display_name = f"Member{identifier}"
            self.name = self.display_name
            self.bot = bot
            self.guild = guild
            self.guild_permissions = SimpleNamespace(administrator=admin)
            self.send = AsyncMock()
            self.timeout = AsyncMock()
            self.ban = AsyncMock()

    class Channel:
        def __init__(self, identifier, name="📋・mod-log"):
            self.id, self.name = identifier, name
            self.send = AsyncMock()

        def permissions_for(self, member):
            return SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)

    class Guild:
        def __init__(self):
            self.id = 123456789012345678
            self.owner_id = 111111111111111111
            self.name = "Reave"
            self.me = Member(999999999999999999, bot=True, guild=self)
            self.owner = Member(self.owner_id, admin=True, guild=self)
            self.admin = Member(100000000000000001, admin=True, guild=self)
            self.target = Member(100000000000000002, guild=self)
            self.members = [self.owner, self.admin, self.target, self.me]
            self.member_count = len(self.members)
            self.chunked = True
            self.roles = []
            self.modlog = Channel(222222222222222222)
            self.text_channels = [self.modlog]
            self.channels = self.text_channels
            self.fetch_member = AsyncMock(side_effect=self._fetch_member)
            self.ban = AsyncMock()

        def get_member(self, identifier):
            return next((member for member in self.members if member.id == identifier), None)

        def get_channel(self, identifier):
            return next((channel for channel in self.text_channels if channel.id == identifier), None)

        async def _fetch_member(self, identifier):
            member = self.get_member(identifier)
            if member is None:
                raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown member")
            return member

    class FakeBot:
        def __init__(self, store, guild):
            self.store, self.guild = store, guild
            self.user = guild.me
            self.add_view = Mock()

        def community_store(self):
            return self.store

        def get_guild(self, identifier):
            return self.guild if identifier == self.guild.id else None

    def message(guild, author, content, identifier=300000000000000001, channel=None):
        return SimpleNamespace(guild=guild, author=author, content=content, id=identifier,
                               channel=channel or guild.modlog, created_at=datetime.now(timezone.utc),
                               raw_mentions=[], raw_role_mentions=[], delete=AsyncMock())

    class ConductClassifierTests(unittest.TestCase):
        def test_mild_profanity_bullying_and_test_trigger(self):
            for text in ("Evan you suck", "Evan you are stupid", "Evan is stupid", "Evan sucks", "you're stupid", "fuck you", "you s.u.c.k"):
                with self.subTest(text=text):
                    self.assertEqual(classify_conduct(text).severity, "mild")
                    self.assertEqual(classify_conduct(text).rule, "bullying")
            for text in ("f.u.c.k", "f!ck", "fck", "a$$hole", "what the hell", "ass"):
                with self.subTest(text=text):
                    self.assertEqual(classify_conduct(text).rule, "profanity")
            self.assertEqual(classify_conduct(TEST_TRIGGER).rule, "test")
            self.assertEqual(classify_conduct(TEST_TRIGGER).minutes, MILD_TIMEOUT_MINUTES)

        def test_severe_threats_hate_and_repeated_bullying(self):
            for text in ("I will kill you", "kill yourself", "kys", "go back to your country", "you suck, you suck", "you are a piece of shit"):
                with self.subTest(text=text):
                    violation = classify_conduct(text)
                    self.assertEqual(violation.severity, "severe")
                    self.assertEqual(violation.minutes, SEVERE_TIMEOUT_MINUTES)

        def test_benign_text_and_config_switches(self):
            for text in ("hello", "class assignment", "I suck at this game", "this is a nice server", "This is stupid", "The game sucks", "7362373628270", "x736237362827x"):
                self.assertIsNone(classify_conduct(text))
            self.assertIsNone(classify_conduct("you suck", config={"conduct_enabled": False}))
            self.assertIsNone(classify_conduct("you suck", config={"bullying_enabled": False}))
            self.assertIsNone(classify_conduct("shit", config={"profanity_enabled": False}))
            self.assertEqual(classify_conduct(TEST_TRIGGER, config={"profanity_enabled": False, "bullying_enabled": False}).rule, "test")

    class ConductFlowTests(unittest.IsolatedAsyncioTestCase):
        async def asyncSetUp(self):
            self.store = CommunityStore(":memory:")
            self.guild = Guild()
            self.bot = FakeBot(self.store, self.guild)

        async def asyncTearDown(self):
            self.store.close()

        async def test_mild_message_times_out_deletes_reminds_and_alerts_all_admins(self):
            item = message(self.guild, self.guild.target, "Evan you suck")
            self.assertTrue(await handle_conduct_message(self.bot, item))
            item.delete.assert_awaited_once()
            self.guild.target.timeout.assert_awaited_once_with(timedelta(minutes=5), reason="Reave automod case #1: bullying")
            self.assertIn("be respectful", self.guild.target.send.await_args.args[0])
            self.guild.owner.send.assert_awaited_once()
            self.guild.admin.send.assert_awaited_once()
            alert = self.guild.admin.send.await_args.kwargs["embed"]
            self.assertIn("Evan you suck", alert.description)
            self.assertIn(str(self.guild.target.id), alert.fields[0].value)
            self.assertIn("5 minutes", alert.fields[3].value)
            self.assertIsInstance(self.guild.admin.send.await_args.kwargs["view"], AutomodReviewView)
            self.guild.modlog.send.assert_awaited_once()
            case = self.store.automod_case(self.guild.id, 1)
            self.assertEqual((case["severity"], case["minutes"], case["timeout_applied"]), ("mild", 5, 1))
            self.assertEqual(self.store.history(self.guild.id)[0]["action"], "automod")

        async def test_severe_timeout_uses_discord_cap_but_stores_requested_duration(self):
            item = message(self.guild, self.guild.target, "I will kill you")
            await handle_conduct_message(self.bot, item)
            self.guild.target.timeout.assert_awaited_once_with(timedelta(minutes=DISCORD_TIMEOUT_MINUTES), reason="Reave automod case #1: harassment")
            case = self.store.automod_case(self.guild.id, 1)
            self.assertEqual((case["severity"], case["minutes"], case["indefinite"]), ("severe", SEVERE_TIMEOUT_MINUTES, 1))
            self.assertIn("9,999,999", self.guild.admin.send.await_args.kwargs["embed"].fields[3].value)

        async def test_admins_are_not_exempt_and_owner_is_reported_if_timeout_is_impossible(self):
            admin_message = message(self.guild, self.guild.admin, TEST_TRIGGER)
            await handle_conduct_message(self.bot, admin_message)
            self.guild.admin.timeout.assert_awaited_once()
            self.assertEqual(self.guild.admin.send.await_count, 2)  # reminder plus admin alert
            owner_message = message(self.guild, self.guild.owner, "you suck", identifier=300000000000000002)
            await handle_conduct_message(self.bot, owner_message)
            self.guild.owner.timeout.assert_not_awaited()
            case = self.store.automod_case(self.guild.id, 2)
            self.assertFalse(case["timeout_applied"])
            self.assertIn("server owner", case["last_error"])
            self.assertIn("server owner", self.guild.admin.send.await_args.kwargs["embed"].fields[4].value)

        async def test_edits_are_deduplicated_and_repeated_bullying_escalates(self):
            first = message(self.guild, self.guild.target, "you suck")
            await handle_conduct_message(self.bot, first)
            await handle_conduct_message(self.bot, first, edited=True)
            self.assertEqual(len(self.store.automod_cases(self.guild.id)), 1)
            self.guild.target.timeout.assert_awaited_once()
            second = message(self.guild, self.guild.target, "you are stupid", identifier=300000000000000002)
            await handle_conduct_message(self.bot, second)
            case = self.store.automod_case(self.guild.id, 2)
            self.assertEqual((case["severity"], case["minutes"]), ("severe", SEVERE_TIMEOUT_MINUTES))

        async def test_review_permissions_release_keep_and_ban(self):
            await handle_conduct_message(self.bot, message(self.guild, self.guild.target, "you suck"))
            denied = await review_case(self.bot, self.guild, 1, self.guild.target, "release")
            self.assertIn("Administrator", denied)
            self.assertEqual(self.store.automod_case(self.guild.id, 1)["status"], "pending")
            released = await review_case(self.bot, self.guild, 1, self.guild.admin, "release")
            self.assertIn("release confirmed", released)
            self.guild.target.timeout.assert_awaited_with(None, reason=f"Released by {self.guild.admin.display_name} for automod case #1")
            self.assertEqual(self.store.automod_case(self.guild.id, 1)["status"], "released")
            kept = await review_case(self.bot, self.guild, 1, self.guild.admin, "keep")
            self.assertIn("keep confirmed", kept)
            self.assertEqual(self.store.automod_case(self.guild.id, 1)["status"], "kept")
            banned = await review_case(self.bot, self.guild, 1, self.guild.admin, "ban")
            self.assertIn("ban confirmed", banned)
            self.guild.target.ban.assert_awaited_once()
            self.assertEqual(self.store.automod_case(self.guild.id, 1)["status"], "banned")

        async def test_severe_timeout_renews_near_expiry(self):
            await handle_conduct_message(self.bot, message(self.guild, self.guild.target, "kill yourself"))
            case = self.store.automod_case(self.guild.id, 1)
            self.store.update_automod_case(self.guild.id, 1, expires_at=time.time() + 60)
            self.assertEqual(await renew_due_timeouts(self.bot), 1)
            self.assertEqual(self.guild.target.timeout.await_count, 2)
            renewed = self.store.automod_case(self.guild.id, 1)
            self.assertGreater(renewed["expires_at"], case["expires_at"])

        async def test_severe_timeout_stops_at_requested_policy_duration(self):
            await handle_conduct_message(self.bot, message(self.guild, self.guild.target, "kill yourself"))
            case = self.store.automod_case(self.guild.id, 1)
            self.store.update_automod_case(self.guild.id, 1, expires_at=case["created_at"])
            self.assertEqual(await renew_due_timeouts(self.bot, now=case["created_at"] + SEVERE_TIMEOUT_MINUTES * 60 + 1), 0)
            self.guild.target.timeout.assert_awaited_once()

        async def test_admin_dm_failure_mentions_admin_in_modlog(self):
            self.guild.admin.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "DM disabled")
            await handle_conduct_message(self.bot, message(self.guild, self.guild.target, TEST_TRIGGER))
            self.guild.modlog.send.assert_awaited_once()
            self.assertIn(f"<@{self.guild.admin.id}>", self.guild.modlog.send.await_args.kwargs["content"])
            self.assertEqual(self.guild.modlog.send.await_args.kwargs["allowed_mentions"].users[0].id, self.guild.admin.id)

        async def test_offender_dm_failure_pings_only_offender_in_channel(self):
            self.guild.target.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "DM disabled")
            channel = Channel(333333333333333333, "general")
            await handle_conduct_message(self.bot, message(self.guild, self.guild.target, "Evan you suck", channel=channel))
            channel.send.assert_awaited_once()
            self.assertIn(f"<@{self.guild.target.id}>", channel.send.await_args.args[0])
            self.assertIn("be respectful", channel.send.await_args.args[0])
            self.assertEqual(channel.send.await_args.kwargs["allowed_mentions"].users[0].id, self.guild.target.id)

        async def test_reports_is_used_if_modlog_is_unavailable(self):
            self.guild.modlog.permissions_for = lambda member: SimpleNamespace(view_channel=False, send_messages=False, embed_links=False)
            reports = Channel(333333333333333333, "🚨・reports")
            self.guild.text_channels.append(reports)
            self.guild.channels = self.guild.text_channels
            await handle_conduct_message(self.bot, message(self.guild, self.guild.target, TEST_TRIGGER))
            self.guild.modlog.send.assert_not_awaited()
            reports.send.assert_awaited_once()

        async def test_reports_is_used_if_modlog_send_fails(self):
            self.guild.modlog.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Cannot post")
            reports = Channel(333333333333333333, "🚨・reports")
            self.guild.text_channels.append(reports)
            self.guild.channels = self.guild.text_channels
            await handle_conduct_message(self.bot, message(self.guild, self.guild.target, TEST_TRIGGER))
            reports.send.assert_awaited_once()

        async def test_admin_roles_are_mentioned_when_member_cache_is_incomplete(self):
            role = SimpleNamespace(id=444444444444444444, permissions=SimpleNamespace(administrator=True), managed=False, members=[])
            self.guild.roles.append(role)
            self.guild.chunked = False
            self.guild.member_count = 20
            await handle_conduct_message(self.bot, message(self.guild, self.guild.target, TEST_TRIGGER))
            self.assertIn(f"<@&{role.id}>", self.guild.modlog.send.await_args.kwargs["content"])
            self.assertEqual(self.guild.modlog.send.await_args.kwargs["allowed_mentions"].roles[0].id, role.id)

        async def test_alert_preserves_message_beyond_old_truncation_limit(self):
            text = "x" * 1600 + " Evan you suck"
            await handle_conduct_message(self.bot, message(self.guild, self.guild.target, text))
            alert = self.guild.admin.send.await_args.kwargs["embed"]
            self.assertIn("Evan you suck", alert.description)
            self.assertIn("Evan you suck", self.store.automod_case(self.guild.id, 1)["message"])

        async def test_edits_can_escalate_mild_cases_to_severe(self):
            item = message(self.guild, self.guild.target, "you suck")
            await handle_conduct_message(self.bot, item)
            item.content = "I will kill you"
            item.edited_at = datetime.now(timezone.utc)
            await handle_conduct_message(self.bot, item, edited=True)
            self.assertEqual(len(self.store.automod_cases(self.guild.id)), 2)
            self.assertEqual(self.store.automod_case(self.guild.id, 2)["minutes"], SEVERE_TIMEOUT_MINUTES)
            self.assertEqual(self.guild.target.timeout.await_count, 2)

        async def test_rejoin_restores_severe_but_not_released_or_mild_cases(self):
            await handle_conduct_message(self.bot, message(self.guild, self.guild.target, "kill yourself"))
            await renew_member_cases(self.bot, self.guild.target)
            self.assertEqual(self.guild.target.timeout.await_count, 2)
            await review_case(self.bot, self.guild, 1, self.guild.admin, "release")
            await renew_member_cases(self.bot, self.guild.target)
            self.assertEqual(self.guild.target.timeout.await_count, 3)  # release call only
            await handle_conduct_message(self.bot, message(self.guild, self.guild.target, TEST_TRIGGER, identifier=300000000000000002))
            await renew_member_cases(self.bot, self.guild.target)
            self.assertEqual(self.guild.target.timeout.await_count, 4)  # mild call only

        async def test_review_views_register_once_including_released_cases(self):
            await handle_conduct_message(self.bot, message(self.guild, self.guild.target, TEST_TRIGGER))
            await review_case(self.bot, self.guild, 1, self.guild.admin, "release")
            register_review_views(self.bot)
            register_review_views(self.bot)
            self.bot.add_view.assert_called_once()

        async def test_admin_list_includes_owner_and_excludes_bots_and_nonadmins(self):
            admins = await admin_members(self.guild)
            self.assertEqual({member.id for member in admins}, {self.guild.owner.id, self.guild.admin.id})


if __name__ == "__main__":
    unittest.main()
