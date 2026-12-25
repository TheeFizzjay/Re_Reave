"""Discord leveling, moderation, and community commands for the Reave bot."""

import logging
import re
from datetime import timedelta
from typing import Literal, Optional

import discord
from discord import app_commands

try:
    from .events import channel_slug, sanitize
except ImportError:
    from events import channel_slug, sanitize


EMBER = discord.Colour(0xB3261E)
DANGEROUS = {"administrator", "manage_guild", "manage_roles", "manage_channels", "kick_members", "ban_members",
             "moderate_members", "manage_messages", "manage_webhooks", "mention_everyone", "manage_threads"}


def clean(value, maximum=500):
    value = str(value or "").replace("\x00", "").replace("```", "` ` `")
    value = re.sub(r"(?i)\b([a-z0-9_]*(?:token|password|secret|api[_-]?key))\s*[:=]\s*([^\s,;]+)", r"\1=[REDACTED]", value)
    return discord.utils.escape_mentions(value)[:maximum].strip() or "No reason provided."


def display(user):
    return str(getattr(user, "display_name", None) or getattr(user, "name", None) or getattr(user, "id", "Unknown"))


def permission(user, name):
    permissions = getattr(user, "guild_permissions", None)
    return bool(permissions is not None and (getattr(permissions, "administrator", False) or getattr(permissions, name, False)))


def staff(user):
    return permission(user, "moderate_members") or permission(user, "manage_messages")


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


def safe_reward_role(guild, role):
    if role is None or role == getattr(guild, "default_role", None) or getattr(role, "managed", False):
        return False
    permissions = getattr(role, "permissions", None)
    if permissions is not None and any(getattr(permissions, flag, False) for flag in DANGEROUS):
        return False
    bot_role = getattr(getattr(guild, "me", None), "top_role", None)
    return bot_role is None or getattr(role, "position", 0) < getattr(bot_role, "position", 0)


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
    embed.add_field(name="Staff", value="`/warn` `/warnings` `/clearwarnings` `/modhistory` `/timeout` `/untimeout` `/kick` `/ban` `/unban` `/purge` `/slowmode`", inline=False)
    embed.add_field(name="Admins", value="`/levelconfig` `/levelrole` `/resetxp` `/automod` `/modlog` `/announce` `/make` `/setupupdate`", inline=False)
    embed.add_field(name="Original commands", value="`/link` `/online` `/suggest` `/bug` `/poll` • prefix: `!setupupdate`, `!rank`, `!leaderboard`, `!help`, `!warn @member reason`, `!warnings @member`", inline=False)
    return embed


async def private_prefix_reply(message, text):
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
    await message.channel.send("Done. Use the slash command for a private response.", allowed_mentions=discord.AllowedMentions.none())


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
    if content.startswith("!"):
        try:
            await prefix_message(bot, message)
        except discord.HTTPException as error:
            logging.warning("Could not reply to a bot prefix command: %s", sanitize(str(error)))
        return
    if not getattr(message.author, "id", None) or not content:
        return
    config = bot.community_store().settings(message.guild.id)
    if config["automod_enabled"] and not staff(message.author):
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
    if award is None or not award["leveled"]:
        return
    for level, role_id in bot.community_store().level_roles(message.guild.id):
        if level > award["level"]:
            continue
        role = message.guild.get_role(int(role_id)) if hasattr(message.guild, "get_role") else None
        if role is None or not safe_reward_role(message.guild, role) or role in getattr(message.author, "roles", []):
            continue
        try:
            await message.author.add_roles(role, reason=f"Reave level {level} reward")
        except discord.HTTPException as error:
            logging.warning("Could not assign level role: %s", sanitize(str(error)))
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

    @tree.command(name="levelrole", description="Add, remove, or list level reward roles (admins)")
    @app_commands.describe(action="Add, remove, or list a reward", level="Level to reward (1–1000)", role="Role to award; must be below the bot")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def levelrole(interaction: discord.Interaction, action: Literal["add", "remove", "list"], level: Optional[int] = None,
                        role: Optional[discord.Role] = None):
        if not permission(interaction.user, "manage_guild"):
            return await reply(interaction, "Admins or users with Manage Server only.")
        if action == "list":
            rewards = bot.community_store().level_roles(interaction.guild.id)
            return await reply(interaction, "\n".join(f"Level {value}: <@&{role_id}>" for value, role_id in rewards) if rewards else "No level reward roles configured.")
        if level is None:
            return await reply(interaction, "Provide a level from 1 to 1000.")
        if action == "add":
            if role is None or not safe_reward_role(interaction.guild, role):
                return await reply(interaction, "Choose a non-managed role below the bot without moderation/admin permissions.")
            try:
                bot.community_store().set_level_role(interaction.guild.id, level, role.id)
            except ValueError as error:
                return await reply(interaction, str(error))
            return await reply(interaction, f"Level {level} now awards {role.name}.")
        try:
            removed = bot.community_store().remove_level_role(interaction.guild.id, level)
        except ValueError as error:
            return await reply(interaction, str(error))
        await reply(interaction, f"Removed the level {level} reward." if removed else "No reward was configured at that level.")

    @tree.command(name="resetxp", description="Reset one member's XP (admins; requires confirmation)")
    @app_commands.describe(member="Member whose XP will be reset", confirm="Set true to confirm the reset")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def resetxp(interaction: discord.Interaction, member: discord.Member, confirm: bool = False):
        if not permission(interaction.user, "manage_guild"):
            return await reply(interaction, "Admins or users with Manage Server only.")
        if not confirm:
            return await reply(interaction, "Set confirm to true to reset this member's XP.")
        bot.community_store().reset_xp(interaction.guild.id, member.id)
        await reply(interaction, f"Reset XP for {clean(display(member), 80)}.")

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

    @tree.command(name="automod", description="Configure spam, mention, and invite filtering (admins; off by default)")
    @app_commands.describe(enabled="Turn automod on or off", spam_limit="Messages in the window (0 disables)", spam_seconds="Spam window in seconds (2–60)", mention_limit="Mentions per message (0 disables)", block_invites="Delete Discord invite links", timeout_minutes="Automatic timeout in minutes (0 deletes only)")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def automod(interaction: discord.Interaction, enabled: Optional[bool] = None, spam_limit: Optional[int] = None,
                      spam_seconds: Optional[int] = None, mention_limit: Optional[int] = None,
                      block_invites: Optional[bool] = None, timeout_minutes: Optional[int] = None):
        if not permission(interaction.user, "manage_guild"):
            return await reply(interaction, "Admins or users with Manage Server only.")
        updates = {}
        for key, value in (("automod_enabled", enabled), ("spam_limit", spam_limit), ("spam_seconds", spam_seconds),
                           ("mention_limit", mention_limit), ("block_invites", block_invites), ("automod_timeout", timeout_minutes)):
            if value is not None:
                updates[key] = value
        try:
            config = bot.community_store().update_settings(interaction.guild.id, **updates)
        except ValueError as error:
            return await reply(interaction, str(error))
        await reply(interaction, f"Automod: {'on' if config['automod_enabled'] else 'off'}; spam: {config['spam_limit']} messages/{config['spam_seconds']}s (0 disables); mentions: {config['mention_limit']} (0 disables); invites: {'blocked' if config['block_invites'] else 'allowed'}; timeout: {config['automod_timeout']} minute(s) (0 deletes only). Staff are exempt.")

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
