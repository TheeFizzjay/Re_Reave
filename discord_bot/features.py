"""Discord leveling, moderation, and community commands for the Reave bot."""

import asyncio
import logging
import re
import weakref
from datetime import timedelta
from typing import Literal, Optional

import discord
from discord import app_commands

try:
    from .automod import handle_conduct_message, is_admin, review_case
    from .events import channel_slug, sanitize
except ImportError:
    from automod import handle_conduct_message, is_admin, review_case
    from events import channel_slug, sanitize


EMBER = discord.Colour(0xB3261E)
MODERATOR_ROLE_NAME = "Moderator"
MODERATOR_FLAGS = ("kick_members", "ban_members", "moderate_members", "manage_messages")
MODERATOR_UNSAFE_FLAGS = ("administrator", "manage_guild", "manage_roles", "manage_channels", "manage_webhooks", "mention_everyone")
MESSAGE_LINK = re.compile(r"^https?://(?:www\.|canary\.|ptb\.)?discord(?:app)?\.com/channels/([0-9]{1,20})/([0-9]{1,20})/([0-9]{1,20})/?(?:[?#].*)?$", re.I)


def clean(value, maximum=500):
    value = str(value or "").replace("\x00", "").replace("```", "` ` `")
    value = re.sub(r"(?i)\b([a-z0-9_]*(?:token|password|secret|api[_-]?key))\s*[:=]\s*([^\s,;]+)", r"\1=[REDACTED]", value)
    return discord.utils.escape_mentions(value)[:maximum].strip() or "No reason provided."


def display(user):
    return str(getattr(user, "display_name", None) or getattr(user, "name", None) or getattr(user, "id", "Unknown"))


def permission(user, name):
    permissions = getattr(user, "guild_permissions", None)
    if permissions is not None and (getattr(permissions, "administrator", False) or getattr(permissions, name, False)):
        return True
    for role in getattr(user, "roles", []) or []:
        permissions = getattr(role, "permissions", None)
        if permissions is not None and (getattr(permissions, "administrator", False) or getattr(permissions, name, False)):
            return True
    return False


def target_error(guild, moderator, target, *, bot_hierarchy=True):
    if target is None:
        return "Choose a member."
    target_id = getattr(target, "id", None)
    moderator_id = getattr(moderator, "id", None)
    if target_id == moderator_id:
        return "You cannot moderate yourself."
    if target_id == getattr(guild, "owner_id", None):
        return "You cannot moderate the server owner."
    me = getattr(guild, "me", None)
    if me is not None and target_id == getattr(me, "id", None):
        return "You cannot moderate the bot."
    target_role = getattr(target, "top_role", None)
    moderator_role = getattr(moderator, "top_role", None)
    if (moderator_id != getattr(guild, "owner_id", None) and target_role is not None and moderator_role is not None
            and getattr(target_role, "position", 0) >= getattr(moderator_role, "position", 0)):
        return "That member has an equal or higher role than you."
    bot_role = getattr(me, "top_role", None)
    if bot_hierarchy and target_role is not None and bot_role is not None and getattr(target_role, "position", 0) >= getattr(bot_role, "position", 0):
        return "The bot's role must be above that member's highest role."
    return None


def moderator_permissions():
    return discord.Permissions(**{flag: True for flag in MODERATOR_FLAGS})


def moderator_role(guild):
    roles = getattr(guild, "roles", []) or []
    for name in (MODERATOR_ROLE_NAME, "mod"):
        for role in roles:
            if str(getattr(role, "name", "")).casefold() == name.casefold():
                return role
    return None


def moderator_role_lock(bot, guild_id):
    locks = getattr(bot, "_moderator_role_locks", None)
    if locks is None:
        locks = bot._moderator_role_locks = weakref.WeakValueDictionary()
    key = str(guild_id)
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    return lock


def moderator_role_problem(guild, actor, role):
    if getattr(role, "managed", False) or (getattr(role, "id", None) is not None and str(role.id) == str(getattr(guild, "id", ""))):
        return "That role is managed or is @everyone; use a dedicated Moderator role."
    permissions = getattr(role, "permissions", None)
    if permissions is not None and any(getattr(permissions, flag, False) for flag in MODERATOR_UNSAFE_FLAGS):
        return "The existing Moderator role has broader administrator permissions. Rename it or use a dedicated role without those permissions."
    bot_member = getattr(guild, "me", None)
    bot_role = getattr(bot_member, "top_role", None)
    if bot_role is not None and getattr(role, "position", 0) >= getattr(bot_role, "position", 0):
        return "The bot's highest role must be above the Moderator role."
    actor_role = getattr(actor, "top_role", None)
    if (str(getattr(actor, "id", "")) != str(getattr(guild, "owner_id", "")) and actor_role is not None
            and getattr(role, "position", 0) >= getattr(actor_role, "position", 0)):
        return "The Moderator role must be below your highest role."
    return None


async def ensure_moderator_role(guild, actor):
    bot_member = getattr(guild, "me", None)
    if bot_member is not None and getattr(bot_member, "guild_permissions", None) is not None and not permission(bot_member, "manage_roles"):
        return None, "The bot needs Manage Roles to create or assign the Moderator role."
    role = moderator_role(guild)
    if role is None:
        if not hasattr(guild, "create_role"):
            return None, "Discord could not create the Moderator role."
        try:
            role = await guild.create_role(name=MODERATOR_ROLE_NAME, colour=discord.Colour.red(), permissions=moderator_permissions(),
                                           hoist=False, mentionable=False, reason=f"Moderator role created by {display(actor)}")
        except discord.HTTPException as error:
            return None, f"Discord could not create the Moderator role: {sanitize(str(error), 180)}"
        if role is None:
            return None, "Discord could not create the Moderator role."
    error = moderator_role_problem(guild, actor, role)
    if error:
        return None, error
    existing = getattr(role, "permissions", None)
    missing = [flag for flag in MODERATOR_FLAGS if not getattr(existing, flag, False)]
    colour = getattr(role, "colour", getattr(role, "color", None))
    colour_value = getattr(colour, "value", colour)
    if missing or colour_value != discord.Colour.red().value:
        if not hasattr(role, "edit"):
            return None, "The existing Moderator role could not be updated to red with the required permissions."
        value = getattr(existing, "value", None)
        permissions = discord.Permissions(value) if isinstance(value, int) else moderator_permissions()
        if isinstance(value, int):
            permissions.update(**{flag: True for flag in MODERATOR_FLAGS})
        try:
            await role.edit(colour=discord.Colour.red(), permissions=permissions, reason=f"Moderator role updated by {display(actor)}")
        except discord.HTTPException as error:
            return None, f"Discord could not update the Moderator role: {sanitize(str(error), 180)}"
    return role, None


def member_has_role(member, role):
    identifier = getattr(role, "id", None)
    return any(role == current or (identifier is not None and str(identifier) == str(getattr(current, "id", "")))
               for current in getattr(member, "roles", []) or [])


def moderator_instructions(guild):
    name = clean(getattr(guild, "name", "this server"), 100)
    return (f"You were given the red Moderator role in **{name}**.\n\n"
            "**Commands**\n"
            "• `/kick member:@user reason:...` — remove a member from the server.\n"
            "• `/timeout member:@user minutes:10 reason:...` — temporarily mute a member.\n"
            "• `/ban member:@user reason:...` — ban a member; use for serious or repeated issues.\n"
            "• `/delete` — reply to a message with `/delete`; if Discord opens the slash picker, use Apps → Delete message or `/delete message:<message link or ID>`.\n"
            "• `/warn`, `/warnings`, `/untimeout`, `/modhistory`, `/unban`, and `/purge` are also available.\n\n"
            "**Moderator basics**\n"
            "Follow and enforce the server rules fairly. Be respectful; de-escalate conflicts, warn when appropriate, and delete spam or harassment. "
            "Use timeouts for repeat issues and escalate threats or uncertainty to an administrator. Record clear reasons, protect members' privacy, "
            "and never use your powers in personal disputes. Moderators are subject to automod too.")


async def grant_moderator(bot, guild, actor, user):
    if not is_admin(guild, actor):
        return "Administrator permission required."
    if user is None or getattr(user, "bot", False):
        return "Choose a human member."
    async with moderator_role_lock(bot, guild.id):
        role, error = await ensure_moderator_role(guild, actor)
        if error:
            return error
        already = member_has_role(user, role)
        if not already:
            if not hasattr(user, "add_roles"):
                return "Discord could not assign the Moderator role to this member."
            try:
                await user.add_roles(role, reason=f"Moderator role granted by {display(actor)}")
            except discord.HTTPException as error:
                return f"Discord could not assign the Moderator role: {sanitize(str(error), 180)}"
    instructions = moderator_instructions(guild)
    delivered = False
    if hasattr(user, "send"):
        try:
            await user.send(instructions, allowed_mentions=discord.AllowedMentions.none())
            delivered = True
        except discord.HTTPException:
            pass
    case = await record(bot, guild, user, actor, "mod", f"{'Confirmed' if already else 'Granted'} the red Moderator role; instructions {'sent by DM' if delivered else 'not delivered'}.")
    status = f"{clean(display(user), 80)} already has the red Moderator role." if already else f"Gave {clean(display(user), 80)} the red Moderator role."
    if delivered:
        return f"{status} Commands and moderator guidance were sent by DM. Case #{case}."
    return f"{status} Their DMs are closed or unavailable; send these instructions yourself:\n{instructions}\nCase #{case}."


def find_text(guild, name):
    for channel in getattr(guild, "text_channels", []):
        if channel_slug(getattr(channel, "name", "")) == channel_slug(name):
            return channel
    return None


def channel_for(guild, configured):
    if configured is not None and hasattr(guild, "get_channel"):
        channel = guild.get_channel(int(configured))
        if channel is not None:
            return channel
    return None


async def fetch_message(channel, identifier):
    if hasattr(channel, "fetch_message"):
        return await channel.fetch_message(int(identifier))
    if hasattr(channel, "get_partial_message"):
        return channel.get_partial_message(int(identifier))
    return None


async def replied_message(guild, message):
    reference = getattr(message, "reference", None) or getattr(message, "message_reference", None)
    if reference is None:
        return None, "Reply to a message with `/delete`, or use `/delete message:<message link or ID>`."
    if hasattr(reference, "delete") and getattr(reference, "id", None) is not None:
        return reference, None
    field = (lambda key: reference.get(key)) if isinstance(reference, dict) else (lambda key: getattr(reference, key, None))
    guild_id = field("guild_id")
    channel_id = field("channel_id")
    if guild_id is not None and str(guild_id) != str(guild.id):
        return None, "Only messages from this server can be deleted."
    if channel_id is not None and str(channel_id) != str(getattr(message.channel, "id", "")):
        return None, "Reply to a message in this channel."
    resolved = field("resolved")
    if hasattr(resolved, "delete") and getattr(resolved, "id", None) is not None:
        return resolved, None
    identifier = field("message_id") or field("id")
    if identifier is None:
        return None, "Discord could not find the replied message."
    try:
        target = await fetch_message(message.channel, identifier)
    except discord.NotFound:
        return None, "That message was already deleted or is unavailable."
    except discord.HTTPException as error:
        return None, f"Discord could not find that message: {sanitize(str(error), 180)}"
    return (target, None) if target is not None else (None, "Discord could not find the replied message.")


async def message_target(bot, guild, channel, value):
    if value is None:
        return None, "Reply to a message with `/delete`, use Apps → Delete message, or provide a message link or ID."
    if hasattr(value, "delete") and getattr(value, "id", None) is not None:
        return value, None
    text = str(value).strip().strip("<>")
    match = MESSAGE_LINK.fullmatch(text)
    if match:
        guild_id, channel_id, identifier = match.groups()
        if str(guild_id) != str(guild.id):
            return None, "Only messages from this server can be deleted."
        target_channel = channel_for(guild, channel_id)
        if target_channel is None and hasattr(bot, "get_channel"):
            found = bot.get_channel(int(channel_id))
            if getattr(found, "guild", None) is not None and str(found.guild.id) == str(guild.id):
                target_channel = found
        if target_channel is None and hasattr(guild, "fetch_channel"):
            try:
                target_channel = await guild.fetch_channel(int(channel_id))
            except discord.NotFound:
                target_channel = None
            except discord.HTTPException as error:
                return None, f"Discord could not find that channel: {sanitize(str(error), 180)}"
    elif re.fullmatch(r"[0-9]{1,20}", text) and int(text) > 0:
        identifier, target_channel = text, channel
    else:
        return None, "Enter a Discord message ID or a message link from this server."
    if target_channel is None:
        return None, "That channel is unavailable in this server."
    try:
        target = await fetch_message(target_channel, identifier)
    except discord.NotFound:
        return None, "That message was already deleted or is unavailable."
    except discord.HTTPException as error:
        return None, f"Discord could not find that message: {sanitize(str(error), 180)}"
    return (target, None) if target is not None else (None, "Discord could not find that message.")


async def delete_message(bot, guild, actor, target, *, channel=None, reason=""):
    if not permission(actor, "manage_messages"):
        return False, "Manage Messages permission required."
    if target is None or not hasattr(target, "delete"):
        return False, "That message is unavailable."
    target_guild = getattr(target, "guild", None)
    if target_guild is not None and str(getattr(target_guild, "id", "")) != str(guild.id):
        return False, "Only messages from this server can be deleted."
    target_channel = getattr(target, "channel", None) or channel
    bot_member = getattr(guild, "me", None)
    if target_channel is not None and bot_member is not None and hasattr(target_channel, "permissions_for"):
        permissions = target_channel.permissions_for(bot_member)
        if not getattr(permissions, "manage_messages", True):
            return False, "The bot needs Manage Messages in that channel."
    try:
        await target.delete()
    except discord.NotFound:
        return False, "That message was already deleted or is unavailable."
    except discord.HTTPException as error:
        return False, f"Discord could not delete that message: {sanitize(str(error), 180)}"
    identifier = getattr(target, "id", None)
    author = getattr(target, "author", None)
    audit_target = author if getattr(author, "id", None) is not None else target_channel
    if audit_target is None or getattr(audit_target, "id", None) is None:
        audit_target = actor
    channel_id = getattr(target_channel, "id", None)
    detail = f"Deleted message {identifier or 'unknown'}" + (f" in <#{channel_id}>" if channel_id is not None else "")
    detail += f": {clean(reason, 400)}" if reason else "."
    case = await record(bot, guild, audit_target, actor, "delete", detail)
    return True, f"Deleted message `{identifier}`. Case #{case}."


async def prefix_delete(bot, message, reason=""):
    if not permission(message.author, "manage_messages"):
        await message.channel.send("Manage Messages permission required.", allowed_mentions=discord.AllowedMentions.none())
        return
    target, error = await replied_message(message.guild, message)
    if error:
        await message.channel.send(error, allowed_mentions=discord.AllowedMentions.none())
        return
    success, text = await delete_message(bot, message.guild, message.author, target, channel=message.channel, reason=reason)
    if not success:
        await message.channel.send(text, allowed_mentions=discord.AllowedMentions.none())
        return
    if getattr(target, "id", None) != getattr(message, "id", None) and hasattr(message, "delete"):
        try:
            await message.delete()
        except discord.HTTPException:
            pass
    if hasattr(message.author, "send"):
        try:
            await message.author.send(text, allowed_mentions=discord.AllowedMentions.none())
            return
        except discord.HTTPException:
            pass
    await message.channel.send(text, allowed_mentions=discord.AllowedMentions.none())


async def reply(interaction, content=None, *, embed=None, ephemeral=True):
    kwargs = {"ephemeral": ephemeral, "allowed_mentions": discord.AllowedMentions.none()}
    if content is not None:
        kwargs["content"] = content
    if embed is not None:
        kwargs["embed"] = embed
    if getattr(interaction.response, "is_done", lambda: False)():
        await interaction.followup.send(**kwargs)
    else:
        await interaction.response.send_message(**kwargs)


async def defer(interaction):
    if not getattr(interaction.response, "is_done", lambda: False)():
        await interaction.response.defer(ephemeral=True, thinking=True)


async def modlog(bot, guild, case_id, action, target, moderator, reason):
    config = bot.community_store().settings(guild.id)
    channel = channel_for(guild, config["modlog_channel"]) or find_text(guild, "📋・mod-log")
    if channel is None:
        return
    if hasattr(channel, "permissions_for") and getattr(guild, "me", None) is not None:
        permissions = channel.permissions_for(guild.me)
        if not permissions.view_channel or not permissions.send_messages or not permissions.embed_links:
            return
    embed = discord.Embed(title=f"Moderation case #{case_id}: {action}", colour=EMBER)
    embed.add_field(name="Target", value=f"{clean(display(target), 80)} (`{getattr(target, 'id', 'unknown')}`)", inline=False)
    embed.add_field(name="Moderator", value=f"{clean(display(moderator), 80)} (`{getattr(moderator, 'id', 'unknown')}`)", inline=False)
    embed.add_field(name="Reason", value=clean(reason, 500), inline=False)
    try:
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException as error:
        logging.warning("Could not post moderation case: %s", sanitize(str(error)))


async def record(bot, guild, target, moderator, action, reason):
    case = bot.community_store().add_case(guild.id, getattr(target, "id", None), getattr(moderator, "id", None), action,
                                          clean(reason), target_name=display(target), moderator_name=display(moderator))
    await modlog(bot, guild, case, action, target, moderator, reason)
    return case


async def notify(target, guild, reason):
    if not hasattr(target, "send"):
        return
    try:
        await target.send(f"You received a warning in **{clean(getattr(guild, 'name', 'this server'), 100)}**: {clean(reason)}",
                          allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass


async def warn_target(bot, guild, moderator, target, reason):
    error = target_error(guild, moderator, target, bot_hierarchy=False)
    if error:
        return error
    case = await record(bot, guild, target, moderator, "warn", reason)
    await notify(target, guild, reason)
    return f"Warned {clean(display(target), 80)}. Case #{case}."


def warning_text(store, guild_id, user_id, include_cleared=False):
    rows = store.warnings(guild_id, user_id, include_cleared)
    if not rows:
        return "No active warnings." if not include_cleared else "No warnings found."
    lines = []
    for row in rows[:10]:
        status = " (cleared)" if not row["active"] else ""
        lines.append(f"`#{row['case_id']}`{status} {clean(row['reason'], 180)}")
    return "\n".join(lines)


def rank_embed(member, rank):
    embed = discord.Embed(title=f"{clean(display(member), 80)} • Reave rank", colour=EMBER)
    embed.add_field(name="Level", value=str(rank["level"]), inline=True)
    embed.add_field(name="Total XP", value=f"{rank['xp']:,}", inline=True)
    embed.add_field(name="Server rank", value=f"#{rank['rank']}" if rank["rank"] is not None else "Unranked", inline=True)
    blocks = max(0, min(10, round(rank["percent"] / 10)))
    embed.add_field(name="Progress", value=f"{'▰' * blocks}{'▱' * (10 - blocks)} {rank['current']}/{rank['needed']} XP", inline=False)
    avatar = getattr(member, "display_avatar", None)
    if avatar is not None and getattr(avatar, "url", None):
        embed.set_thumbnail(url=avatar.url)
    return embed


def leaderboard_embed(store, guild):
    rows = store.leaderboard(guild.id, 10)
    embed = discord.Embed(title="Reave community leaderboard", colour=EMBER)
    if not rows:
        embed.description = "No XP yet. Send messages to start climbing."
    else:
        embed.description = "\n".join(f"**{index}.** {clean(row['name'], 60) if row['name'] else '<@' + row['user_id'] + '>'} — Level {row['level']} • {row['xp']:,} XP"
                                      for index, row in enumerate(rows, 1))
    return embed


def help_embed():
    embed = discord.Embed(title="Reave Revival bot", description="Community tools, levels, moderation, and the original server setup.", colour=EMBER)
    embed.add_field(name="Community", value="`/rank` `/leaderboard` `/help` `/ping` `/serverinfo` `/userinfo` `/avatar` `/report`", inline=False)
    embed.add_field(name="Staff", value="`/warn` `/warnings` `/clearwarnings` `/modhistory` `/timeout` `/untimeout` `/kick` `/ban` `/unban` `/delete` `/purge` `/slowmode`", inline=False)
    embed.add_field(name="Admins", value="`/mod` `/levelconfig` `/resetxp` `/automod` `/automodcase` `/modlog` `/announce` `/make` `/setupupdate`", inline=False)
    embed.add_field(name="Conduct", value="Profanity and bullying are filtered for everyone, including admins. Test: `736237362827`.", inline=False)
    embed.add_field(name="Original commands", value="`/link` `/online` `/suggest` `/bug` `/poll` • prefix: `!setupupdate`, `!rank`, `!leaderboard`, `!help`, `!warn @member reason`, `!warnings @member`", inline=False)
    return embed


async def private_prefix_reply(message, text, *, fallback=None):
    if hasattr(message, "delete"):
        try:
            await message.delete()
        except discord.HTTPException:
            pass
    if hasattr(message.author, "send"):
        try:
            await message.author.send(text, allowed_mentions=discord.AllowedMentions.none())
            return
        except discord.HTTPException:
            pass
    await message.channel.send(fallback or "Done. Use the slash command for a private response.", allowed_mentions=discord.AllowedMentions.none())


async def prefix_message(bot, message):
    content = message.content.strip()
    parts = content.split(None, 2)
    if not parts:
        return False
    command = parts[0].casefold()
    if command not in {"!help", "!rank", "!leaderboard", "!warn", "!warnings"}:
        return False
    if command == "!help":
        await message.channel.send(embed=help_embed(), allowed_mentions=discord.AllowedMentions.none())
        return True
    if command == "!rank":
        member = message.mentions[0] if getattr(message, "mentions", []) else message.author
        if not getattr(member, "id", None):
            return True
        await message.channel.send(embed=rank_embed(member, bot.community_store().rank(message.guild.id, member.id)),
                                   allowed_mentions=discord.AllowedMentions.none())
        return True
    if command == "!leaderboard":
        await message.channel.send(embed=leaderboard_embed(bot.community_store(), message.guild), allowed_mentions=discord.AllowedMentions.none())
        return True
    if not permission(message.author, "moderate_members"):
        await message.channel.send("Moderators only.", allowed_mentions=discord.AllowedMentions.none())
        return True
    member = message.mentions[0] if getattr(message, "mentions", []) else None
    if member is None:
        await message.channel.send(f"Usage: `{command} @member" + (" reason`" if command == "!warn" else "`"), allowed_mentions=discord.AllowedMentions.none())
        return True
    if command == "!warn":
        reason = parts[2] if len(parts) > 2 else ""
        if not reason:
            await message.channel.send("Usage: `!warn @member reason`", allowed_mentions=discord.AllowedMentions.none())
            return True
        result = await warn_target(bot, message.guild, message.author, member, reason)
    else:
        result = warning_text(bot.community_store(), message.guild.id, member.id)
    await private_prefix_reply(message, result)
    return True


async def handle_message(bot, message):
    if message.guild is None or getattr(message.author, "bot", False):
        return
    content = message.content.strip()
    if not getattr(message.author, "id", None) or not content:
        return
    if await handle_conduct_message(bot, message):
        return
    delete_command = re.fullmatch(r"/delete(?:\s+(.+))?", content, re.I)
    if delete_command:
        try:
            await prefix_delete(bot, message, delete_command.group(1) or "")
        except discord.HTTPException as error:
            logging.warning("Could not process a delete reply command: %s", sanitize(str(error)))
        return
    if content.startswith("!"):
        try:
            await prefix_message(bot, message)
        except discord.HTTPException as error:
            logging.warning("Could not reply to a bot prefix command: %s", sanitize(str(error)))
        return
    config = bot.community_store().settings(message.guild.id)
    if config["automod_enabled"]:
        mentions = len(set(getattr(message, "raw_mentions", []) or [])) + len(set(getattr(message, "raw_role_mentions", []) or []))
        if getattr(message, "mention_everyone", False):
            mentions = max(mentions, config["mention_limit"] or 1)
        reason = bot.spam_guard.evaluate(message.guild.id, message.author.id, content, mentions=mentions, config=config)
        if reason:
            try:
                await message.delete()
            except discord.HTTPException:
                pass
            if bot.spam_guard.should_act(message.guild.id, message.author.id):
                await record(bot, message.guild, message.author, getattr(message.guild, "me", message.author), "automod", reason)
                if config["automod_timeout"] and hasattr(message.author, "timeout"):
                    try:
                        await message.author.timeout(timedelta(minutes=config["automod_timeout"]), reason=reason)
                    except discord.HTTPException as error:
                        logging.warning("Could not apply automod timeout: %s", sanitize(str(error)))
            return
    award = bot.community_store().award_xp(message.guild.id, message.author.id, display(message.author))
    if not config["levels_enabled"] or award is None or not award["leveled"]:
        return
    if config["level_announcements"]:
        channel = channel_for(message.guild, config["level_channel"]) or message.channel
        embed = discord.Embed(title="Level up!", description=f"{clean(display(message.author), 80)} reached **level {award['level']}**.", colour=EMBER)
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            logging.warning("Could not announce level-up: %s", sanitize(str(error)))


def register_features(bot):
    tree = bot.tree

    @tree.command(name="help", description="Show Reave bot commands and features")
    async def help_command(interaction: discord.Interaction):
        await reply(interaction, embed=help_embed())

    @tree.command(name="ping", description="Show Discord gateway latency")
    async def ping(interaction: discord.Interaction):
        await reply(interaction, f"Pong! {round(bot.latency * 1000)} ms.")

    @tree.command(name="rank", description="Show your level and XP, or another member's")
    @app_commands.describe(member="Member to inspect; defaults to you")
    @app_commands.guild_only()
    async def rank(interaction: discord.Interaction, member: Optional[discord.Member] = None):
        member = member or interaction.user
        await reply(interaction, embed=rank_embed(member, bot.community_store().rank(interaction.guild.id, member.id)))

    @tree.command(name="leaderboard", description="Show the top 10 members by XP")
    @app_commands.guild_only()
    async def leaderboard(interaction: discord.Interaction):
        await reply(interaction, embed=leaderboard_embed(bot.community_store(), interaction.guild), ephemeral=False)

    @tree.command(name="levelconfig", description="Configure XP, cooldown, and level-up announcements (admins)")
    @app_commands.describe(enabled="Turn leveling on or off", announcements="Announce level-ups", channel="Channel for level-up announcements", min_xp="Minimum XP per message (1–100)", max_xp="Maximum XP per message (1–100)", cooldown="Seconds between XP awards (0–3600)", clear_channel="Use the message channel instead")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def levelconfig(interaction: discord.Interaction, enabled: Optional[bool] = None, announcements: Optional[bool] = None,
                          channel: Optional[discord.TextChannel] = None, min_xp: Optional[int] = None,
                          max_xp: Optional[int] = None, cooldown: Optional[int] = None, clear_channel: bool = False):
        if not permission(interaction.user, "manage_guild"):
            return await reply(interaction, "Admins or users with Manage Server only.")
        updates = {}
        for key, value in (("levels_enabled", enabled), ("level_announcements", announcements), ("xp_min", min_xp),
                           ("xp_max", max_xp), ("xp_cooldown", cooldown)):
            if value is not None:
                updates[key] = value
        if clear_channel:
            updates["level_channel"] = None
        elif channel is not None:
            updates["level_channel"] = channel.id
        try:
            config = bot.community_store().update_settings(interaction.guild.id, **updates)
        except ValueError as error:
            return await reply(interaction, str(error))
        channel_text = f"<#{config['level_channel']}>" if config["level_channel"] else "the message channel"
        await reply(interaction, f"Levels: {'on' if config['levels_enabled'] else 'off'}; announcements: {'on' if config['level_announcements'] else 'off'} in {channel_text}. XP: {config['xp_min']}–{config['xp_max']} per message; cooldown: {config['xp_cooldown']}s.")

    @tree.command(name="resetxp", description="Reset one member's XP (admins; requires confirmation)")
    @app_commands.describe(member="Member whose XP will be reset", confirm="Set true to confirm the reset")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def resetxp(interaction: discord.Interaction, member: discord.Member, confirm: bool = False):
        if not permission(interaction.user, "manage_guild"):
            return await reply(interaction, "Admins or users with Manage Server only.")
        if not confirm:
            return await reply(interaction, "Set confirm to true to reset this member's XP.")
        await defer(interaction)
        bot.community_store().reset_xp(interaction.guild.id, member.id)
        await reply(interaction, f"Reset XP for {clean(display(member), 80)}.")

    @tree.command(name="mod", description="Give a member the red Moderator role and DM their commands (admins)")
    @app_commands.describe(user="Member to give the Moderator role")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def mod(interaction: discord.Interaction, user: discord.Member):
        if not is_admin(interaction.guild, interaction.user):
            return await reply(interaction, "Administrator permission required.")
        await defer(interaction)
        await reply(interaction, await grant_moderator(bot, interaction.guild, interaction.user, user))

    @tree.command(name="delete", description="Delete a message by reply, link, or ID (Manage Messages)")
    @app_commands.describe(message="Message link or ID; omit only when Discord provides a reply target", reason="Optional reason for the moderation log")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    async def delete(interaction: discord.Interaction, message: Optional[str] = None, reason: Optional[str] = None):
        if not permission(interaction.user, "manage_messages"):
            return await reply(interaction, "Manage Messages permission required.")
        await defer(interaction)
        target = message or getattr(interaction, "message", None)
        if target is None:
            reference = getattr(interaction, "message_reference", None)
            data = getattr(interaction, "data", None)
            if reference is None and isinstance(data, dict):
                reference = data.get("message_reference") or data.get("message")
            if isinstance(reference, dict):
                target = reference.get("message_id") or reference.get("id")
            elif reference is not None:
                target = getattr(reference, "message_id", None) or getattr(reference, "id", None)
        target, error = await message_target(bot, interaction.guild, interaction.channel, target)
        if error:
            return await reply(interaction, error)
        _, text = await delete_message(bot, interaction.guild, interaction.user, target, channel=interaction.channel, reason=reason or "")
        await reply(interaction, text)

    @tree.context_menu(name="Delete message")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    async def delete_context(interaction: discord.Interaction, message: discord.Message):
        if not permission(interaction.user, "manage_messages"):
            return await reply(interaction, "Manage Messages permission required.")
        await defer(interaction)
        _, text = await delete_message(bot, interaction.guild, interaction.user, message, channel=interaction.channel)
        await reply(interaction, text)

    @tree.command(name="warn", description="Warn a member and save a moderation case")
    @app_commands.describe(member="Member to warn", reason="Reason saved in the moderation case")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    async def warn(interaction: discord.Interaction, member: discord.Member, reason: app_commands.Range[str, 1, 500]):
        if not permission(interaction.user, "moderate_members"):
            return await reply(interaction, "Moderators only.")
        await defer(interaction)
        await reply(interaction, await warn_target(bot, interaction.guild, interaction.user, member, reason))

    @tree.command(name="warnings", description="Show a member's active or cleared warnings")
    @app_commands.describe(member="Member to inspect", include_cleared="Include cleared warnings")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    async def warnings(interaction: discord.Interaction, member: discord.Member, include_cleared: bool = False):
        if not permission(interaction.user, "moderate_members"):
            return await reply(interaction, "Moderators only.")
        await reply(interaction, warning_text(bot.community_store(), interaction.guild.id, member.id, include_cleared))

    @tree.command(name="clearwarnings", description="Clear a member's active warnings but keep audit history (admins)")
    @app_commands.describe(member="Member whose active warnings will be cleared", reason="Audit reason")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def clearwarnings(interaction: discord.Interaction, member: discord.Member, reason: str = "Warnings cleared"):
        if not permission(interaction.user, "manage_guild"):
            return await reply(interaction, "Admins or users with Manage Server only.")
        count = bot.community_store().clear_warnings(interaction.guild.id, member.id)
        if count:
            await record(bot, interaction.guild, member, interaction.user, "clearwarnings", reason)
        await reply(interaction, f"Cleared {count} active warning(s). Audit history is preserved.")

    @tree.command(name="modhistory", description="Show recent moderation cases (staff only)")
    @app_commands.describe(member="Filter by member", limit="Number of cases (1–25)")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    async def modhistory(interaction: discord.Interaction, member: Optional[discord.Member] = None,
                         limit: app_commands.Range[int, 1, 25] = 10):
        if not permission(interaction.user, "moderate_members"):
            return await reply(interaction, "Moderators only.")
        rows = bot.community_store().history(interaction.guild.id, member.id if member else None, limit)
        if not rows:
            return await reply(interaction, "No moderation cases found.")
        text = "\n".join(f"`#{row['case_id']}` {row['action']} • {clean(row['target_name'] or row['target_id'], 60)} • {clean(row['reason'], 120)}" for row in rows)
        await reply(interaction, text[:1900])

    @tree.command(name="timeout", description="Timeout a member for 1–40320 minutes (28 days maximum)")
    @app_commands.describe(member="Member to timeout", minutes="Duration in minutes (1–40320)", reason="Audit reason")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    async def timeout(interaction: discord.Interaction, member: discord.Member, minutes: app_commands.Range[int, 1, 40320], reason: str = "No reason provided."):
        if not permission(interaction.user, "moderate_members"):
            return await reply(interaction, "Moderators only.")
        error = target_error(interaction.guild, interaction.user, member)
        if error:
            return await reply(interaction, error)
        await defer(interaction)
        try:
            await member.timeout(timedelta(minutes=minutes), reason=clean(reason, 500))
        except discord.HTTPException as error:
            return await reply(interaction, f"Discord could not timeout that member: {sanitize(str(error), 180)}")
        case = await record(bot, interaction.guild, member, interaction.user, "timeout", f"{minutes} minute(s): {reason}")
        await reply(interaction, f"Timed out {clean(display(member), 80)} for {minutes} minute(s). Case #{case}.")

    @tree.command(name="untimeout", description="Remove a member's timeout")
    @app_commands.describe(member="Member to untimeout", reason="Audit reason")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    async def untimeout(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided."):
        if not permission(interaction.user, "moderate_members"):
            return await reply(interaction, "Moderators only.")
        error = target_error(interaction.guild, interaction.user, member)
        if error:
            return await reply(interaction, error)
        await defer(interaction)
        try:
            await member.timeout(None, reason=clean(reason, 500))
        except discord.HTTPException as error:
            return await reply(interaction, f"Discord could not remove the timeout: {sanitize(str(error), 180)}")
        case = await record(bot, interaction.guild, member, interaction.user, "untimeout", reason)
        await reply(interaction, f"Removed timeout for {clean(display(member), 80)}. Case #{case}.")

    @tree.command(name="kick", description="Kick a member from the server")
    @app_commands.describe(member="Member to kick", reason="Audit reason")
    @app_commands.guild_only()
    @app_commands.default_permissions(kick_members=True)
    async def kick(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided."):
        if not permission(interaction.user, "kick_members"):
            return await reply(interaction, "Kick Members permission required.")
        error = target_error(interaction.guild, interaction.user, member)
        if error:
            return await reply(interaction, error)
        await defer(interaction)
        try:
            await member.kick(reason=clean(reason, 500))
        except discord.HTTPException as error:
            return await reply(interaction, f"Discord could not kick that member: {sanitize(str(error), 180)}")
        case = await record(bot, interaction.guild, member, interaction.user, "kick", reason)
        await reply(interaction, f"Kicked {clean(display(member), 80)}. Case #{case}.")

    @tree.command(name="ban", description="Ban a member; optionally delete up to 7 days of messages")
    @app_commands.describe(member="Member to ban", days="Days of messages to delete (0–7)", reason="Audit reason")
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    async def ban(interaction: discord.Interaction, member: discord.Member, days: app_commands.Range[int, 0, 7] = 0, reason: str = "No reason provided."):
        if not permission(interaction.user, "ban_members"):
            return await reply(interaction, "Ban Members permission required.")
        error = target_error(interaction.guild, interaction.user, member)
        if error:
            return await reply(interaction, error)
        await defer(interaction)
        try:
            await member.ban(delete_message_seconds=days * 86400, reason=clean(reason, 500))
        except discord.HTTPException as error:
            return await reply(interaction, f"Discord could not ban that member: {sanitize(str(error), 180)}")
        case = await record(bot, interaction.guild, member, interaction.user, "ban", reason)
        await reply(interaction, f"Banned {clean(display(member), 80)}. Case #{case}.")

    @tree.command(name="unban", description="Unban a Discord user ID")
    @app_commands.describe(user_id="17–20 digit Discord user ID", reason="Audit reason")
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    async def unban(interaction: discord.Interaction, user_id: str, reason: str = "No reason provided."):
        if not permission(interaction.user, "ban_members"):
            return await reply(interaction, "Ban Members permission required.")
        if not re.fullmatch(r"[0-9]{17,20}", user_id):
            return await reply(interaction, "Enter a 17–20 digit Discord user ID.")
        await defer(interaction)
        try:
            target = discord.Object(id=int(user_id))
            if hasattr(interaction.guild, "fetch_ban"):
                ban_entry = await interaction.guild.fetch_ban(target)
                target = ban_entry.user
            await interaction.guild.unban(target, reason=clean(reason, 500))
        except discord.NotFound:
            return await reply(interaction, "That user is not banned or the bot cannot find the ban.")
        except discord.HTTPException as error:
            return await reply(interaction, f"Discord could not unban that user: {sanitize(str(error), 180)}")
        case = await record(bot, interaction.guild, target, interaction.user, "unban", reason)
        await reply(interaction, f"Unbanned user `{user_id}`. Case #{case}.")

    @tree.command(name="purge", description="Delete 1–100 recent messages (Discord only allows messages under 14 days)")
    @app_commands.describe(amount="Number of messages to delete (1–100)", member="Only delete messages from this member")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    async def purge(interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100], member: Optional[discord.Member] = None):
        if not permission(interaction.user, "manage_messages"):
            return await reply(interaction, "Manage Messages permission required.")
        channel = interaction.channel
        if channel is None or not hasattr(channel, "purge"):
            return await reply(interaction, "Run this in a text channel.")
        await defer(interaction)
        try:
            kwargs = {"limit": amount}
            if member is not None:
                kwargs["check"] = lambda message: message.author.id == member.id
            deleted = await channel.purge(**kwargs)
        except discord.HTTPException as error:
            return await reply(interaction, f"Discord could not purge messages: {sanitize(str(error), 180)}")
        count = len(deleted) if isinstance(deleted, list) else amount
        case = await record(bot, interaction.guild, channel, interaction.user, "purge", f"Deleted {count} message(s)" + (f" from {display(member)}." if member else "."))
        await reply(interaction, f"Deleted {count} message(s). Case #{case}.")

    @tree.command(name="slowmode", description="Set slowmode in seconds for a text channel (0 disables it)")
    @app_commands.describe(seconds="Seconds between messages (0–21600)", channel="Text channel; defaults to this channel")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_channels=True)
    async def slowmode(interaction: discord.Interaction, seconds: app_commands.Range[int, 0, 21600], channel: Optional[discord.TextChannel] = None):
        if not permission(interaction.user, "manage_channels"):
            return await reply(interaction, "Manage Channels permission required.")
        channel = channel or interaction.channel
        if channel is None or not hasattr(channel, "edit"):
            return await reply(interaction, "Choose a text channel.")
        await defer(interaction)
        try:
            await channel.edit(slowmode_delay=seconds, reason=f"Reave bot slowmode by {display(interaction.user)}")
        except discord.HTTPException as error:
            return await reply(interaction, f"Discord could not set slowmode: {sanitize(str(error), 180)}")
        case = await record(bot, interaction.guild, channel, interaction.user, "slowmode", f"Slowmode set to {seconds} second(s).")
        await reply(interaction, f"Slowmode set to {seconds} second(s). Case #{case}.")

    @tree.command(name="modlog", description="Set or clear the staff moderation-log channel (admins)")
    @app_commands.describe(channel="Staff-only moderation log channel", clear="Clear the custom channel")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def modlog_command(interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None, clear: bool = False):
        if not permission(interaction.user, "manage_guild"):
            return await reply(interaction, "Admins or users with Manage Server only.")
        if clear:
            bot.community_store().update_settings(interaction.guild.id, modlog_channel=None)
            return await reply(interaction, "Custom moderation log cleared; the existing mod-log channel is used if present.")
        if channel is None:
            configured = bot.community_store().settings(interaction.guild.id)["modlog_channel"]
            return await reply(interaction, f"Moderation log: <#{configured}>." if configured else "No custom log; the existing mod-log channel is used if present.")
        bot.community_store().update_settings(interaction.guild.id, modlog_channel=channel.id)
        await reply(interaction, f"Moderation log set to <#{channel.id}>. Use a staff-only channel.")

    @tree.command(name="automod", description="Configure conduct, profanity, bullying, spam, and invite filtering")
    @app_commands.describe(enabled="Turn legacy spam/mention/invite filtering on or off", conduct="Turn conduct filtering on or off (on by default)", profanity="Filter profanity", bullying="Filter bullying and serious harassment", spam_limit="Messages in the window (0 disables)", spam_seconds="Spam window in seconds (2–60)", mention_limit="Mentions per message (0 disables)", block_invites="Delete Discord invite links", timeout_minutes="Spam timeout in minutes (0 deletes only)")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def automod(interaction: discord.Interaction, enabled: Optional[bool] = None, conduct: Optional[bool] = None,
                      profanity: Optional[bool] = None, bullying: Optional[bool] = None, spam_limit: Optional[int] = None,
                      spam_seconds: Optional[int] = None, mention_limit: Optional[int] = None,
                      block_invites: Optional[bool] = None, timeout_minutes: Optional[int] = None):
        if not permission(interaction.user, "manage_guild"):
            return await reply(interaction, "Admins or users with Manage Server only.")
        updates = {}
        for key, value in (("automod_enabled", enabled), ("conduct_enabled", conduct), ("profanity_enabled", profanity),
                           ("bullying_enabled", bullying), ("spam_limit", spam_limit), ("spam_seconds", spam_seconds),
                           ("mention_limit", mention_limit), ("block_invites", block_invites), ("automod_timeout", timeout_minutes)):
            if value is not None:
                updates[key] = value
        try:
            config = bot.community_store().update_settings(interaction.guild.id, **updates)
        except ValueError as error:
            return await reply(interaction, str(error))
        await reply(interaction, f"Conduct: {'on' if config['conduct_enabled'] else 'off'}; profanity: {'on' if config['profanity_enabled'] else 'off'}; bullying: {'on' if config['bullying_enabled'] else 'off'}. Mild: 5 minutes; severe: 9,999,999 minutes (Discord renews in 28-day chunks). Test: `736237362827`. Spam/mentions/invites: {'on' if config['automod_enabled'] else 'off'}; spam: {config['spam_limit']} messages/{config['spam_seconds']}s; mentions: {config['mention_limit']}; invites: {'blocked' if config['block_invites'] else 'allowed'}; spam timeout: {config['automod_timeout']} minute(s). Everyone, including admins, is checked.")

    @tree.command(name="automodcase", description="Release, keep, or ban an automod case (Administrators only)")
    @app_commands.describe(case_id="Automod case ID from the alert", action="Release timeout, keep timeout, or ban", confirm="Required for ban")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def automodcase(interaction: discord.Interaction, case_id: app_commands.Range[int, 1, 2_000_000_000],
                          action: Literal["release", "keep", "ban"], confirm: bool = False):
        if not is_admin(interaction.guild, interaction.user):
            return await reply(interaction, "Administrator permission required.")
        if action == "ban" and not confirm:
            return await reply(interaction, "Set confirm to true to ban this member.")
        await defer(interaction)
        await reply(interaction, await review_case(bot, interaction.guild, case_id, interaction.user, action))

    @tree.command(name="report", description="Send a private report to staff")
    @app_commands.describe(details="What happened?", member="Member involved, if any")
    @app_commands.guild_only()
    async def report(interaction: discord.Interaction, details: app_commands.Range[str, 1, 1500], member: Optional[discord.Member] = None):
        config = bot.community_store().settings(interaction.guild.id)
        channel = channel_for(interaction.guild, config["modlog_channel"]) or find_text(interaction.guild, "🚨・reports")
        if channel is None:
            return await reply(interaction, "No staff report channel was found. Ask an admin to run /make or set /modlog.")
        await defer(interaction)
        embed = discord.Embed(title="Member report", description=clean(details, 1500), colour=EMBER)
        embed.add_field(name="From", value=f"{clean(display(interaction.user), 80)} (`{interaction.user.id}`)", inline=False)
        if member is not None:
            embed.add_field(name="About", value=f"{clean(display(member), 80)} (`{member.id}`)", inline=False)
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            return await reply(interaction, f"Could not send the report: {sanitize(str(error), 180)}")
        await reply(interaction, "Your report was sent privately to staff.")

    @tree.command(name="announce", description="Post an announcement to a channel (admins)")
    @app_commands.describe(channel="Channel to post in", message="Announcement text")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def announce(interaction: discord.Interaction, channel: discord.TextChannel, message: app_commands.Range[str, 1, 1500]):
        if not permission(interaction.user, "manage_guild"):
            return await reply(interaction, "Admins or users with Manage Server only.")
        await defer(interaction)
        embed = discord.Embed(title="Reave Revival announcement", description=clean(message, 1500), colour=EMBER)
        embed.set_footer(text=f"From {clean(display(interaction.user), 80)}")
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            return await reply(interaction, f"Could not post the announcement: {sanitize(str(error), 180)}")
        await reply(interaction, f"Announcement sent to <#{channel.id}>.")

    @tree.command(name="serverinfo", description="Show server statistics")
    @app_commands.guild_only()
    async def serverinfo(interaction: discord.Interaction):
        guild = interaction.guild
        embed = discord.Embed(title=clean(guild.name, 100), colour=EMBER)
        embed.add_field(name="Members", value=str(getattr(guild, "member_count", None) or "Unknown"), inline=True)
        embed.add_field(name="Channels", value=str(len(getattr(guild, "channels", []))), inline=True)
        embed.add_field(name="Roles", value=str(len(getattr(guild, "roles", []))), inline=True)
        if getattr(guild, "created_at", None):
            embed.add_field(name="Created", value=f"<t:{int(guild.created_at.timestamp())}:D>", inline=True)
        icon = getattr(guild, "icon", None)
        if icon is not None and getattr(icon, "url", None):
            embed.set_thumbnail(url=icon.url)
        await reply(interaction, embed=embed)

    @tree.command(name="userinfo", description="Show a member's Discord account and join information")
    @app_commands.describe(member="Member to inspect; defaults to you")
    @app_commands.guild_only()
    async def userinfo(interaction: discord.Interaction, member: Optional[discord.Member] = None):
        member = member or interaction.user
        embed = discord.Embed(title=clean(display(member), 80), colour=EMBER)
        embed.add_field(name="ID", value=str(member.id), inline=True)
        if getattr(member, "created_at", None):
            embed.add_field(name="Account created", value=f"<t:{int(member.created_at.timestamp())}:D>", inline=True)
        if getattr(member, "joined_at", None):
            embed.add_field(name="Joined server", value=f"<t:{int(member.joined_at.timestamp())}:D>", inline=True)
        avatar = getattr(member, "display_avatar", None)
        if avatar is not None and getattr(avatar, "url", None):
            embed.set_thumbnail(url=avatar.url)
        await reply(interaction, embed=embed)

    @tree.command(name="avatar", description="Show a member's avatar")
    @app_commands.describe(member="Member to inspect; defaults to you")
    @app_commands.guild_only()
    async def avatar(interaction: discord.Interaction, member: Optional[discord.Member] = None):
        member = member or interaction.user
        avatar = getattr(member, "display_avatar", None)
        if avatar is None or not getattr(avatar, "url", None):
            return await reply(interaction, "No avatar URL is available.")
        embed = discord.Embed(title=f"{clean(display(member), 80)}'s avatar", colour=EMBER)
        embed.set_image(url=avatar.url)
        await reply(interaction, embed=embed)
