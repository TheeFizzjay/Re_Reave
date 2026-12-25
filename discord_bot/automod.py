"""Conduct filtering, administrator alerts, and persistent timeout review."""

import asyncio
import logging
import re
import time
import unicodedata
import weakref
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import discord

try:
    from .events import channel_slug, sanitize
except ImportError:
    from events import channel_slug, sanitize


TEST_TRIGGER = "736237362827"
MILD_TIMEOUT_MINUTES = 5
SEVERE_TIMEOUT_MINUTES = 9_999_999
DISCORD_TIMEOUT_MINUTES = 40_320
RENEW_BUFFER_SECONDS = 24 * 60 * 60
REPEAT_WINDOW_SECONDS = 10 * 60
EMBER = discord.Colour(0xB3261E)


@dataclass(frozen=True)
class ConductViolation:
    severity: str
    rule: str
    reason: str

    @property
    def minutes(self):
        return SEVERE_TIMEOUT_MINUTES if self.severity == "severe" else MILD_TIMEOUT_MINUTES


_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b"})
_ZERO_WIDTH = re.compile(r"[\u200b-\u200d\u2060\ufeff]")


def normalize(text):
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = _ZERO_WIDTH.sub("", text).replace("’", "'").replace("`", "'")
    text = re.sub(r"(?<=[a-z])!(?=[a-z])", "i", text)
    text = re.sub(r"(?<=[a-z])@(?=[a-z])", "a", text)
    text = re.sub(r"(?<=[a-z])\$(?=[a-z])", "s", text)
    text = text.translate(_LEET)
    return text.replace("'", "")


def word_pattern(word):
    return re.compile(r"\b" + r"[\W_]*".join(re.escape(letter) for letter in word) + r"(?:ing|ed|er|es|s)?\b", re.I)


_PROFANITY = tuple(word_pattern(word) for word in ("fuck", "shit", "bitch", "ass", "asshole", "bastard", "dick", "cunt", "damn", "hell", "crap", "piss", "arse", "whore"))
_PROFANITY += (re.compile(r"\b(?:wtf|stfu|bullshit|motherfuck(?:er|ing)|shithead|dumbass|bitchy|shitty|f[!1i]ck|fck|fuk|fuq|a[$s]{2}hole)\b", re.I),)
_TARGETED = (
    re.compile(r"\b(?:you|u|ya|youre|you are|he|she|they|everyone|all of you)\s+(?:(?:are|is|really|so|such|a|an)\s+)*(?:suck(?:s)?|stupid|idiot|moron|loser|dumb|ugly|fat|pathetic|trash|a failure|a joke|piece of shit|worthless)\b", re.I),
    re.compile(r"\b(?:shut up|nobody likes you|no one likes you|everyone hates you|you have no friends|nobody wants you|go away loser|i hate you)\b", re.I),
    re.compile(r"\b(?:fuck|screw)\s+(?:you|u|them|him|her|off)\b", re.I),
    re.compile(r"\b(?:go (?:f|fuck) yourself|you are (?:a )?(?:waste|disgrace|embarrassment))\b", re.I),
    re.compile(r"\b(?:you|u|ya|youre|you are)\s+(?:(?:are|is|really|so|such|a|an)\s+)*(?!(?:suck(?:s)?|stupid|idiot)\b)(?:s[\W_]*u[\W_]*c[\W_]*k(?:s)?|s[\W_]*t[\W_]*u[\W_]*p[\W_]*i[\W_]*d|i[\W_]*d[\W_]*i[\W_]*o[\W_]*t)\b", re.I),
)
_NAMED_TARGET = re.compile(r"\b(?!(?:This|That|It|The|What|My|Your|His|Her|Their|Our|Everything|Nothing|Life|School|Work|Game|Server|Class|I|We|He|She|They|You)\b)[A-Z][a-z]{1,24}(?:\s+[A-Z][a-z]{1,24}){0,2}\s+(?:(?:is|was)\s+(?:(?:a|an|so|really|such)\s+)*(?:stupid|idiot|moron|loser|dumb|ugly|fat|pathetic|trash|suck(?:s)?|a failure|a joke)|sucks)\b")
_SEVERE = (
    re.compile(r"\b(?:kys|kill yourself|go kill yourself|end your life|go die|you should die|i hope you die|i wish you were dead|better off dead)\b", re.I),
    re.compile(r"\b(?:i|we|ill|i will|im going to|i am going to|gonna)\s+(?:will\s+|am going to\s+|going to\s+|gonna\s+)?(?:kill|hurt|stab|shoot|beat|rape|doxx?|swat|find)\s+(?:you|u|them|him|her)\b", re.I),
    re.compile(r"\b(?:doxx?(?:ing)?|swat(?:ting)?|rape)\s+(?:you|u|them|him|her)\b", re.I),
    re.compile(r"\b(?:send nudes|show me your (?:boobs|body)|i know where you live|i will expose your address)\b", re.I),
    re.compile(r"\b(?:you|u|youre|you are|he|she|they)\s+(?:(?:are|is|a|an)\s+)*(?:worthless|a waste of space|a piece of shit|subhuman|a cancer|better off dead)\b", re.I),
    re.compile(r"\b(?:nobody would miss you|no one would miss you|everyone would be better without you|go back to your country)\b", re.I),
    re.compile(r"\b(?:n[i1]gg(?:er|a)s?|f[a@](?:gg?ot|g)(?:s)?|trann(?:y|ies)|retard(?:ed|s)?)\b", re.I),
)


def classify_conduct(content, *, config=None, mentions=0):
    config = config or {}
    if not config.get("conduct_enabled", True):
        return None
    raw = str(content or "")
    text = normalize(raw)
    targeted = 0
    if config.get("bullying_enabled", True):
        if any(pattern.search(text) for pattern in _SEVERE):
            return ConductViolation("severe", "harassment", "Threat, hate speech, or serious harassment")
        targeted = sum(len(pattern.findall(text)) for pattern in _TARGETED) + len(_NAMED_TARGET.findall(raw))
        if targeted >= 2:
            return ConductViolation("severe", "bullying", "Repeated targeted bullying in one message")
    if re.search(rf"(?<!\w){TEST_TRIGGER}(?!\w)", raw):
        return ConductViolation("mild", "test", f"Automod test trigger ({TEST_TRIGGER})")
    if config.get("bullying_enabled", True):
        if targeted or (mentions and re.search(r"\b(?:suck(?:s)?|idiot|moron|loser|stupid|dumb|ugly|trash)\b", text)):
            return ConductViolation("mild", "bullying", "Targeted insult or bullying")
    if config.get("profanity_enabled", True) and any(pattern.search(text) for pattern in _PROFANITY):
        return ConductViolation("mild", "profanity", "Profanity")
    return None


def display(member):
    return str(getattr(member, "display_name", None) or getattr(member, "name", None) or getattr(member, "id", "Unknown"))


def safe_text(value, maximum=1500):
    value = str(value or "").replace("\x00", "").replace("```", "` ` `")
    value = re.sub(r"(?i)\b([a-z0-9_]*(?:token|password|secret|api[_-]?key))\s*[:=]\s*([^\s,;]+)", r"\1=[REDACTED]", value)
    return discord.utils.escape_mentions(value)[:maximum].strip() or "No message text."


def is_admin(guild, member):
    if member is None:
        return False
    identifier, owner_id = getattr(member, "id", None), getattr(guild, "owner_id", None)
    if identifier is not None and owner_id is not None and str(identifier) == str(owner_id):
        return True
    permissions = getattr(member, "guild_permissions", None)
    return bool(permissions is not None and getattr(permissions, "administrator", False))


def modlog_candidates(guild, configured=None):
    candidates = []
    if configured is not None and hasattr(guild, "get_channel"):
        channel = guild.get_channel(int(configured))
        if channel is not None:
            candidates.append(channel)
    channels = getattr(guild, "text_channels", [])
    for name in ("📋・mod-log", "🚨・reports"):
        candidates.extend(channel for channel in channels if channel_slug(getattr(channel, "name", "")) == channel_slug(name))
    seen, available = set(), []
    for channel in candidates:
        identifier = getattr(channel, "id", None) or id(channel)
        if identifier in seen or not hasattr(channel, "send"):
            continue
        seen.add(identifier)
        if hasattr(channel, "permissions_for") and getattr(guild, "me", None) is not None:
            permissions = channel.permissions_for(guild.me)
            if not (getattr(permissions, "view_channel", True) and getattr(permissions, "send_messages", True) and getattr(permissions, "embed_links", True)):
                continue
        available.append(channel)
    return available


def find_modlog(guild, configured=None):
    return next(iter(modlog_candidates(guild, configured)), None)


async def resolve_guild(bot, guild_id, interaction=None):
    if interaction is not None and getattr(interaction, "guild", None) is not None:
        if str(interaction.guild.id) == str(guild_id):
            return interaction.guild
    if hasattr(bot, "get_guild"):
        guild = bot.get_guild(int(guild_id))
        if guild is not None:
            return guild
    return next((guild for guild in getattr(bot, "guilds", []) if str(guild.id) == str(guild_id)), None)


async def resolve_member(guild, identifier):
    if identifier is None:
        return None
    identifier = int(identifier)
    if hasattr(guild, "get_member"):
        member = guild.get_member(identifier)
        if member is not None:
            return member
    if hasattr(guild, "fetch_member"):
        try:
            return await guild.fetch_member(identifier)
        except discord.NotFound:
            return None
        except discord.HTTPException as error:
            logging.warning("Could not fetch member for automod: %s", sanitize(str(error)))
    return None


async def admin_members(guild):
    members = {str(member.id): member for member in getattr(guild, "members", [])
               if getattr(member, "id", None) is not None}
    member_count = getattr(guild, "member_count", None)
    chunked = getattr(guild, "chunked", None)
    if hasattr(guild, "fetch_members") and (chunked is False or (isinstance(member_count, int) and len(members) < member_count)):
        try:
            async for member in guild.fetch_members(limit=None):
                if getattr(member, "id", None) is not None:
                    members[str(member.id)] = member
        except (discord.HTTPException, discord.ClientException) as error:
            logging.warning("Could not refresh administrators for automod: %s", sanitize(str(error)))
    for role in getattr(guild, "roles", []):
        permissions = getattr(role, "permissions", None)
        if permissions is not None and getattr(permissions, "administrator", False):
            for member in getattr(role, "members", []):
                if getattr(member, "id", None) is not None:
                    members[str(member.id)] = member
    owner_id = getattr(guild, "owner_id", None)
    if owner_id is not None and str(owner_id) not in members:
        owner = getattr(guild, "owner", None) or await resolve_member(guild, owner_id)
        if owner is not None:
            members[str(owner_id)] = owner
    return [member for member in members.values() if not getattr(member, "bot", False) and is_admin(guild, member)]


def admin_role_ids(guild):
    roles = []
    for role in getattr(guild, "roles", []):
        identifier = getattr(role, "id", None)
        permissions = getattr(role, "permissions", None)
        if (identifier is not None and str(identifier) != str(getattr(guild, "id", "")) and not getattr(role, "managed", False)
                and permissions is not None and getattr(permissions, "administrator", False)):
            roles.append(identifier)
    return list(dict.fromkeys(roles))


def case_lock(bot, guild_id, case_id):
    locks = getattr(bot, "_automod_case_locks", None)
    if locks is None:
        locks = bot._automod_case_locks = weakref.WeakValueDictionary()
    key = (str(guild_id), str(case_id))
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    return lock


def timeout_text(case):
    if case["indefinite"]:
        return f"{case['minutes']:,} minutes (Discord renews in 28-day chunks)"
    return f"{case['minutes']} minutes"


def alert_embed(guild, case):
    colour = discord.Colour.red() if case["severity"] == "severe" else EMBER
    embed = discord.Embed(title=f"Automod case #{case['case_id']} • {case['severity'].title()}", colour=colour)
    embed.description = f"**Message:**\n{safe_text(case['message'], 2000)}"
    embed.add_field(name="Person", value=f"<@{case['target_id']}> • {safe_text(case['target_name'], 80)} (`{case['target_id']}`)", inline=False)
    if case.get("channel_id"):
        embed.add_field(name="Channel", value=f"<#{case['channel_id']}>", inline=True)
    embed.add_field(name="Time", value=f"<t:{int(case['created_at'])}:F>", inline=True)
    embed.add_field(name="Timeout", value=timeout_text(case), inline=False)
    status = "Applied" if case["timeout_applied"] else "Not applied"
    if case.get("last_error"):
        status += f": {safe_text(case['last_error'], 300)}"
    embed.add_field(name="Status", value=status, inline=False)
    embed.add_field(name="Rule", value=safe_text(case["rule"], 80), inline=True)
    embed.set_footer(text=f"{safe_text(getattr(guild, 'name', 'Reave'), 80)} • Administrators can release, keep, or ban")
    return embed


async def notify_offender(message, case):
    reminder = (f"Please be respectful and nice to others. Bullying, harassment, and profanity are not allowed. "
                f"Automod case #{case['case_id']}: {timeout_text(case)}.\n"
                f"Time: <t:{int(case['created_at'])}:F>\nMessage: {safe_text(case['message'], 500)}")
    if hasattr(message.author, "send"):
        try:
            await message.author.send(reminder, allowed_mentions=discord.AllowedMentions.none())
            return
        except discord.HTTPException:
            pass
    if hasattr(message.channel, "send"):
        try:
            identifier = getattr(message.author, "id", None)
            mention = f"<@{identifier}> " if identifier is not None else ""
            allowed = discord.AllowedMentions(users=[discord.Object(id=identifier)]) if identifier is not None else discord.AllowedMentions.none()
            await message.channel.send(f"{mention}Please be respectful and nice to others. Bullying, harassment, and profanity are not allowed.",
                                       allowed_mentions=allowed)
        except discord.HTTPException:
            pass


async def send_admin_alerts(bot, guild, case):
    admins = await admin_members(guild)
    failed = []
    for admin in admins:
        if not hasattr(admin, "send"):
            failed.append(admin)
            continue
        try:
            await admin.send(embed=alert_embed(guild, case), view=AutomodReviewView(bot, guild.id, case["case_id"]),
                             allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            failed.append(admin)
            logging.warning("Could not DM administrator about automod: %s", sanitize(str(error)))
    mentions = [("user", admin.id) for admin in failed if getattr(admin, "id", None) is not None]
    member_count = getattr(guild, "member_count", None)
    incomplete = getattr(guild, "chunked", True) is False or (isinstance(member_count, int) and len(getattr(guild, "members", [])) < member_count)
    if not admins or incomplete:
        mentions.extend(("role", identifier) for identifier in admin_role_ids(guild))
    chunks = [mentions[index:index + 80] for index in range(0, len(mentions), 80)] or [[]]
    for channel in modlog_candidates(guild, bot.community_store().settings(guild.id)["modlog_channel"]):
        try:
            for index, chunk in enumerate(chunks):
                content = " ".join(f"<@&{identifier}>" if kind == "role" else f"<@{identifier}>" for kind, identifier in chunk)
                allowed = discord.AllowedMentions(users=[discord.Object(id=identifier) for kind, identifier in chunk if kind == "user"],
                                                 roles=[discord.Object(id=identifier) for kind, identifier in chunk if kind == "role"])
                if index == 0:
                    await channel.send(content=content or None, embed=alert_embed(guild, case), view=AutomodReviewView(bot, guild.id, case["case_id"]),
                                       allowed_mentions=allowed)
                else:
                    await channel.send(content=f"Automod case #{case['case_id']} also needs review: {content}", allowed_mentions=allowed)
            return len(admins) - len(failed), len(failed), True
        except discord.HTTPException as error:
            logging.warning("Could not post automod alert: %s", sanitize(str(error)))
    if not admins:
        logging.warning("No administrators could be found for automod alerts in guild %s; enable Server Members Intent.", guild.id)
    return len(admins) - len(failed), len(failed), False


async def apply_timeout(guild, member, case, *, now=None):
    now = time.time() if now is None else float(now)
    if member is None or not hasattr(member, "timeout"):
        return False, None, "Member is no longer available in the server."
    if getattr(member, "id", None) == getattr(guild, "owner_id", None):
        return False, None, "Discord does not allow bots to timeout the server owner."
    minutes = min(case["minutes"], DISCORD_TIMEOUT_MINUTES)
    if case.get("indefinite"):
        remaining = case.get("created_at", now) + case["minutes"] * 60 - now
        if remaining <= 0:
            return False, None, "The requested timeout duration has elapsed."
        minutes = min(minutes, max(1, int(remaining / 60)))
    try:
        await member.timeout(timedelta(minutes=minutes), reason=f"Reave automod case #{case['case_id']}: {case['rule']}")
    except discord.HTTPException as error:
        return False, None, sanitize(str(error), 300)
    return True, now + minutes * 60, ""


async def handle_conduct_message(bot, message, *, edited=False):
    guild = getattr(message, "guild", None)
    author = getattr(message, "author", None)
    content = str(getattr(message, "content", "") or "").strip()
    if guild is None or author is None or getattr(author, "bot", False) or not getattr(author, "id", None) or not content:
        return False
    store = bot.community_store()
    config = store.settings(guild.id)
    mentions = len(set(getattr(message, "raw_mentions", []) or [])) + len(set(getattr(message, "raw_role_mentions", []) or []))
    violation = classify_conduct(content, config=config, mentions=mentions)
    if violation is None:
        return False
    message_id = getattr(message, "id", None)
    existing = store.automod_case_for_message(guild.id, message_id) if message_id is not None else None
    if existing is not None and not (existing["severity"] == "mild" and violation.severity == "severe"):
        return True
    now = time.time()
    timestamp = getattr(message, "edited_at", None) if edited else getattr(message, "created_at", None)
    if isinstance(timestamp, datetime):
        now = timestamp.timestamp()
    if violation.severity == "mild" and violation.rule in {"profanity", "bullying", "harassment"}:
        if store.recent_conduct_cases(guild.id, author.id, now - REPEAT_WINDOW_SECONDS):
            violation = ConductViolation("severe", "harassment", "Repeated bullying or harassment")
    moderator = getattr(guild, "me", None) or getattr(bot, "user", None)
    moderator_id = getattr(moderator, "id", None) or 1
    reason = f"{violation.reason}; timeout: {violation.minutes:,} minute(s)"
    case_id = store.add_case(guild.id, author.id, moderator_id, "automod", reason,
                             target_name=display(author), moderator_name=display(moderator))
    case = store.save_automod_case(guild.id, case_id, author.id, target_name=display(author), message_id=message_id,
                                   channel_id=getattr(getattr(message, "channel", None), "id", None), message=safe_text(content, 2000),
                                   severity=violation.severity, rule=violation.rule, minutes=violation.minutes,
                                   indefinite=violation.severity == "severe", created_at=now)
    if hasattr(message, "delete"):
        try:
            await message.delete()
        except discord.HTTPException as error:
            logging.warning("Could not delete automod message: %s", sanitize(str(error)))
    target = author if hasattr(author, "timeout") else await resolve_member(guild, author.id)
    applied, expires_at, error = await apply_timeout(guild, target, case, now=time.time())
    case = store.update_automod_case(guild.id, case_id, timeout_applied=applied, expires_at=expires_at, last_error=error)
    await notify_offender(message, case)
    await send_admin_alerts(bot, guild, case)
    return True


async def audit_review(bot, guild, case, actor, action):
    reason = f"Administrator {display(actor)} chose {action} for automod case #{case['case_id']}."
    bot.community_store().add_case(guild.id, case["target_id"], actor.id, f"automod_{action}", reason,
                                   target_name=case["target_name"], moderator_name=display(actor))
    channel = find_modlog(guild, bot.community_store().settings(guild.id)["modlog_channel"])
    if channel is not None and hasattr(channel, "send"):
        try:
            await channel.send(embed=discord.Embed(title=f"Automod case #{case['case_id']}: {action}", description=safe_text(reason, 500), colour=EMBER),
                               allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            logging.warning("Could not log automod review: %s", sanitize(str(error)))


async def review_case(bot, guild, case_id, actor, action):
    if not is_admin(guild, actor):
        return "Administrator permission required."
    if action not in {"release", "keep", "ban"}:
        return "Choose release, keep, or ban."
    store = bot.community_store()
    async with case_lock(bot, guild.id, case_id):
        case = store.automod_case(guild.id, case_id)
        if case is None:
            return "Automod case not found."
        if case["status"] == "banned":
            return "This member is already banned. Use /unban if you want to reverse it."
        if case["status"] == "released" and action == "release":
            return "This timeout is already released."
        target = await resolve_member(guild, case["target_id"])
        now = time.time()
        if action == "release":
            if target is None or not hasattr(target, "timeout") or str(case["target_id"]) == str(getattr(guild, "owner_id", "")):
                case = store.update_automod_case(guild.id, case_id, status="released", timeout_applied=False, expires_at=None,
                                                 reviewed_by=actor.id, reviewed_name=display(actor), reviewed_at=now, last_error="")
                await audit_review(bot, guild, case, actor, action)
                return f"Automod case #{case_id}: release recorded; no Discord timeout can be changed for this member."
            try:
                await target.timeout(None, reason=f"Released by {display(actor)} for automod case #{case_id}")
            except discord.HTTPException as error:
                return f"Discord could not release the timeout: {sanitize(str(error), 180)}"
            case = store.update_automod_case(guild.id, case_id, status="released", timeout_applied=False, expires_at=None,
                                             reviewed_by=actor.id, reviewed_name=display(actor), reviewed_at=now, last_error="")
        elif action == "keep":
            applied, expires_at, error = case["timeout_applied"], case["expires_at"], case["last_error"]
            if not applied or expires_at is None or expires_at <= now + (RENEW_BUFFER_SECONDS if case["indefinite"] else 0):
                applied, expires_at, error = await apply_timeout(guild, target, case, now=now)
            if not applied:
                store.update_automod_case(guild.id, case_id, last_error=error)
                return f"Could not keep the timeout: {error}"
            case = store.update_automod_case(guild.id, case_id, status="kept", timeout_applied=True, expires_at=expires_at,
                                             reviewed_by=actor.id, reviewed_name=display(actor), reviewed_at=now, last_error="")
        else:
            if str(case["target_id"]) == str(getattr(guild, "owner_id", "")):
                return "Discord does not allow banning the server owner."
            try:
                if target is not None and hasattr(target, "ban"):
                    await target.ban(reason=f"Automod case #{case_id} reviewed by {display(actor)}", delete_message_seconds=0)
                elif hasattr(guild, "ban"):
                    await guild.ban(discord.Object(id=int(case["target_id"])), reason=f"Automod case #{case_id} reviewed by {display(actor)}", delete_message_seconds=0)
                else:
                    return "Discord could not find a member to ban."
            except discord.HTTPException as error:
                return f"Discord could not ban that member: {sanitize(str(error), 180)}"
            case = store.update_automod_case(guild.id, case_id, status="banned", timeout_applied=False, expires_at=None,
                                             reviewed_by=actor.id, reviewed_name=display(actor), reviewed_at=now, last_error="")
        await audit_review(bot, guild, case, actor, action)
        if target is not None and hasattr(target, "send") and action in {"release", "ban"}:
            try:
                await target.send(f"An administrator chose to {action} automod case #{case_id} in {safe_text(getattr(guild, 'name', 'the server'), 80)}.",
                                  allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass
        return f"Automod case #{case_id}: {action} confirmed."


async def review_interaction(bot, interaction, guild_id, case_id, action):
    private = getattr(interaction, "guild", None) is not None
    guild = await resolve_guild(bot, guild_id, interaction)
    if guild is None:
        return await interaction.response.send_message("This server is no longer available.", ephemeral=private)
    actor = interaction.user
    if getattr(interaction, "guild", None) is None or not hasattr(actor, "guild_permissions"):
        actor = await resolve_member(guild, getattr(actor, "id", None)) or actor
    if not is_admin(guild, actor):
        return await interaction.response.send_message("Administrator permission required.", ephemeral=private)
    if action == "ban":
        return await interaction.response.send_message(f"Ban the member from automod case #{case_id}?", view=BanConfirmView(bot, guild_id, case_id), ephemeral=private)
    await interaction.response.defer(ephemeral=private, thinking=True)
    result = await review_case(bot, guild, case_id, actor, action)
    await interaction.followup.send(result, ephemeral=private, allowed_mentions=discord.AllowedMentions.none())


class ReviewButton(discord.ui.Button):
    def __init__(self, bot, guild_id, case_id, action, label, style):
        super().__init__(label=label, style=style, custom_id=f"reave:automod:{guild_id}:{case_id}:{action}")
        self.bot, self.guild_id, self.case_id, self.action = bot, guild_id, case_id, action

    async def callback(self, interaction):
        await review_interaction(self.bot, interaction, self.guild_id, self.case_id, self.action)


class AutomodReviewView(discord.ui.View):
    def __init__(self, bot, guild_id, case_id):
        super().__init__(timeout=None)
        self.add_item(ReviewButton(bot, guild_id, case_id, "release", "Release timeout", discord.ButtonStyle.success))
        self.add_item(ReviewButton(bot, guild_id, case_id, "keep", "Keep timeout", discord.ButtonStyle.primary))
        self.add_item(ReviewButton(bot, guild_id, case_id, "ban", "Ban", discord.ButtonStyle.danger))


class BanConfirmView(discord.ui.View):
    def __init__(self, bot, guild_id, case_id):
        super().__init__(timeout=60)
        self.bot, self.guild_id, self.case_id = bot, guild_id, case_id

    @discord.ui.button(label="Confirm ban", style=discord.ButtonStyle.danger, custom_id="reave:automod:confirm-ban")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        private = getattr(interaction, "guild", None) is not None
        guild = await resolve_guild(self.bot, self.guild_id, interaction)
        if guild is None:
            return await interaction.response.send_message("This server is no longer available.", ephemeral=private)
        actor = interaction.user
        if getattr(interaction, "guild", None) is None or not hasattr(actor, "guild_permissions"):
            actor = await resolve_member(guild, getattr(actor, "id", None)) or actor
        await interaction.response.defer(ephemeral=private, thinking=True)
        result = await review_case(self.bot, guild, self.case_id, actor, "ban")
        await interaction.followup.send(result, ephemeral=private, allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, custom_id="reave:automod:cancel-ban")
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("Ban cancelled.", ephemeral=getattr(interaction, "guild", None) is not None)


def policy_expired(case, now):
    return case.get("created_at", now) + case["minutes"] * 60 <= now


async def renew_due_timeouts(bot, *, now=None):
    now = time.time() if now is None else float(now)
    renewed = 0
    for case in bot.community_store().automod_cases(active_only=True):
        if (not case["indefinite"] or policy_expired(case, now) or
                (case["expires_at"] is not None and case["expires_at"] > now + RENEW_BUFFER_SECONDS)):
            continue
        guild = await resolve_guild(bot, case["guild_id"])
        if guild is None:
            continue
        member = await resolve_member(guild, case["target_id"])
        if member is None:
            continue
        applied, expires_at, error = await apply_timeout(guild, member, case, now=now)
        bot.community_store().update_automod_case(guild.id, case["case_id"], timeout_applied=applied, expires_at=expires_at, last_error=error)
        if applied:
            renewed += 1
        elif error != case.get("last_error"):
            logging.warning("Could not renew automod timeout for case %s: %s", case["case_id"], error)
    return renewed


async def renew_member_cases(bot, member):
    guild = getattr(member, "guild", None)
    if guild is None or getattr(member, "bot", False):
        return
    now = time.time()
    for case in bot.community_store().automod_cases(guild.id, active_only=True):
        if not case["indefinite"] or case["target_id"] != str(member.id) or policy_expired(case, now):
            continue
        applied, expires_at, error = await apply_timeout(guild, member, case, now=now)
        bot.community_store().update_automod_case(guild.id, case["case_id"], timeout_applied=applied, expires_at=expires_at, last_error=error)


async def automod_timeout_worker(bot):
    while True:
        try:
            await renew_due_timeouts(bot)
        except Exception as error:
            logging.warning("Could not renew automod timeouts: %s", sanitize(str(error)))
        await asyncio.sleep(3600)


def register_review_views(bot):
    registered = getattr(bot, "_automod_registered_cases", None)
    if registered is None:
        registered = bot._automod_registered_cases = set()
    for case in bot.community_store().automod_cases():
        key = (str(case["guild_id"]), str(case["case_id"]))
        if key in registered or bot.get_guild(int(case["guild_id"])) is None:
            continue
        bot.add_view(AutomodReviewView(bot, case["guild_id"], case["case_id"]))
        registered.add(key)
