"""Reave Revival Discord setup bot and private community event receiver."""

import asyncio
import hmac
import logging
import os
import sys
from datetime import datetime, timezone

try:
    import discord
    from aiohttp import web
    from discord import app_commands
except ImportError as error:
    requirements = os.path.join(os.path.dirname(os.path.abspath(__file__)), "requirements.txt")
    if os.path.isfile(requirements):
        install = f'"{sys.executable}" -m pip install -r "{requirements}"'
    else:
        install = f'"{sys.executable}" -m pip install "discord.py>=2.4,<3"'
    raise SystemExit(f"Missing Discord bot dependency ({error}). Install it with this Python interpreter:\n  {install}\nThen restart the bot.") from None

try:
    from .events import CHANNEL_NAMES, LOG_CATEGORY, LOG_CHANNELS, channel_slug, event_channels, event_display, loopback_host, sanitize, validate_event
    from .account_link import LinkError, link as link_account
    from .community import CommunityStore, SpamGuard
    from .features import handle_message, register_features
    from .automod import automod_timeout_worker, handle_conduct_message, register_review_views, renew_member_cases
    from .gateway_diagnostics import configure_gateway_logging, diagnostics_enabled
except ImportError:
    from events import CHANNEL_NAMES, LOG_CATEGORY, LOG_CHANNELS, channel_slug, event_channels, event_display, loopback_host, sanitize, validate_event
    from account_link import LinkError, link as link_account
    from community import CommunityStore, SpamGuard
    from features import handle_message, register_features
    from automod import automod_timeout_worker, handle_conduct_message, register_review_views, renew_member_cases
    from gateway_diagnostics import configure_gateway_logging, diagnostics_enabled

try:
    from .launcher import get_token, load_environment
except ImportError:
    try:
        from launcher import get_token, load_environment
    except ImportError:
        def load_environment(directory):
            return None

        def get_token(directory, **kwargs):
            return os.environ.get("DISCORD_TOKEN", "").strip()

EMBER = discord.Colour(0xB3261E)
LEAD, TEAM, MOD = "👑 Revival Lead", "⚒️ Restoration Team", "🛡️ Warden"
TESTER, MEMBER = "🧪 Playtester", "🗡️ Wanderer"
CRAFTS = ["💻 Coder", "🎨 Artist", "🧱 3D Modeler", "🎵 Sound Smith", "📚 Archivist", "✍️ Writer"]
PLATFORMS = ["🥽 Quest", "🖥️ PC VR"]
PINGS = ["📣 News Ping", "🧪 Playtest Ping", "🎉 Event Ping"]

ROLES = [
    (LEAD, 0xE0A526, discord.Permissions(administrator=True), True),
    (MOD, 0x7A1F1F, discord.Permissions(kick_members=True, ban_members=True,
        moderate_members=True, manage_messages=True, manage_threads=True), True),
    (TEAM, 0xC2562D, discord.Permissions.none(), True),
    (TESTER, 0x5B8C7A, discord.Permissions.none(), True),
    (MEMBER, 0x8A8F98, discord.Permissions.none(), False),
    *[(n, 0x6E7F99, discord.Permissions.none(), False) for n in CRAFTS + PLATFORMS + PINGS],
]

LAYOUT = [
    ("🕯️ THE GATE", "public", ["r:👋・welcome", "r:📜・rules", "r:📣・announcements", "r:📰・devlog",
        "r:🗺️・roadmap", "r:❔・faq", "r:🤝・join-the-team", "r:🎫・support"]),
    ("🔥 THE TAVERN", "community", ["r:🎭・pick-roles", "💬・general", "🙋・introductions", "📸・memories-and-clips",
        "🎨・fan-art", "😂・memes", "💡・suggestions", "❓・help", "🤖・bot-commands",
        "v:🍺 Campfire", "v:🌙 Late Night", "v:🎶 Bard's Corner"]),
    ("📖 THE LIBRARY", "community", ["📖・lore", "🕰️・old-screenshots", "🎞️・old-footage", "🧠・what-do-you-remember"]),
    ("⚔️ ADVENTURERS", "community", ["🔎・looking-for-group", "🏆・achievements", "📅・events", "🗳️・polls",
        "v:⚔️ Raid Party", "v:🛡️ Dungeon Run", "v:🏹 Scouting"]),
    ("🧪 PROVING GROUNDS", "testing", ["📦・test-builds", "🐛・bug-reports", "📝・feedback", "📊・test-schedule",
        "v:🧪 Playtest A", "v:🧪 Playtest B"]),
    ("⚒️ THE FORGE", "dev", ["📌・dev-general", "💻・code", "🖥️・servers", "🌐・networking", "🧱・3d-models",
        "🖌️・textures", "🎵・audio", "🗺️・level-design", "🔍・research", "✅・tasks",
        "v:🔨 Workshop", "v:🔨 Pair Coding"]),
    ("🛡️ WARDEN'S KEEP", "staff", ["🔒・staff-chat", "📨・applications", "🚨・reports", "📋・mod-log", "v:🔒 Council"]),
]

POSTS = {
    "👋・welcome": ("Welcome to the Reave Revival",
        "The servers went dark. We are relighting the fire.\n\n"
        "We're a fan team working to make Reave playable again. "
        "Read the rules, then swear the oath to enter."),
    "📜・rules": ("The Wanderer's Oath",
        "**1.** Respect each other.\n**2.** No spam, scams or NSFW.\n"
        "**3.** Don't share leaked or pirated files.\n**4.** Don't nag for release dates.\n"
        "**5.** Don't harass the original developers.\n**6.** Follow Discord's Terms of Service.\n\n"
        "This is an unofficial fan project, not affiliated with Alta."),
    "🗺️・roadmap": ("Roadmap",
        "🔲 Gather research and footage\n🔲 Rebuild the server side\n"
        "🔲 First closed playtest\n🔲 Open playtest"),
    "❔・faq": ("Questions",
        "**When can I play?** No date yet.\n**Is this official?** No, it's a fan project.\n"
        "**How can I help?** Visit join-the-team."),
    "🤝・join-the-team": ("Join the Restoration", "Code, art, sound, research: we need hands. Press below to apply."),
    "🎫・support": ("Need a Warden?", "Open a private ticket to ask for help or report someone."),
    "🎭・pick-roles": ("Choose your path", "Pick your crafts, headset and pings from the menus."),
}


class Oath(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Swear the oath", emoji="🗡️", style=discord.ButtonStyle.danger, custom_id="reave:oath")
    async def swear(self, interaction: discord.Interaction, button: discord.ui.Button):
        role = discord.utils.get(interaction.guild.roles, name=MEMBER)
        if role is None:
            return await interaction.response.send_message("Role missing. Tell a Warden.", ephemeral=True)
        await interaction.user.add_roles(role)
        await interaction.response.send_message("The gate opens, Wanderer.", ephemeral=True)


class RoleSelect(discord.ui.Select):
    def __init__(self, key, label, names):
        super().__init__(custom_id=f"reave:{key}", placeholder=label, min_values=0,
            max_values=len(names), options=[discord.SelectOption(label=n) for n in names])
        self.names = names

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True)
        for role in interaction.guild.roles:
            if role.name in self.names:
                if role.name in self.values:
                    await interaction.user.add_roles(role)
                else:
                    await interaction.user.remove_roles(role)
        await interaction.followup.send("Roles updated.", ephemeral=True)


class RoleMenu(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(RoleSelect("crafts", "Your crafts", CRAFTS))
        self.add_item(RoleSelect("platforms", "Your headset", PLATFORMS))
        self.add_item(RoleSelect("pings", "Your pings", PINGS))


class LinkAccount(discord.ui.Modal, title="Link your Reave account"):
    code = discord.ui.TextInput(label="Code shown in the game", min_length=10, max_length=11, placeholder="ABCDE-FGHIJ")

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await link_reply(interaction.user, self.code.value)
        await interaction.followup.send(result, ephemeral=True)


class Application(discord.ui.Modal, title="Join the Restoration"):
    skill = discord.ui.TextInput(label="What can you do?", max_length=200)
    why = discord.ui.TextInput(label="Why do you want to help?", style=discord.TextStyle.paragraph, max_length=900)

    async def on_submit(self, interaction):
        channel = find_text(interaction.guild.text_channels, "📨・applications")
        if channel is None:
            return await interaction.response.send_message("Tell a Warden: channel missing.", ephemeral=True)
        embed = discord.Embed(title="New application", colour=EMBER)
        embed.add_field(name="From", value=interaction.user.mention, inline=False)
        embed.add_field(name="Skills", value=self.skill.value, inline=False)
        embed.add_field(name="Why", value=self.why.value, inline=False)
        await channel.send(embed=embed)
        await interaction.response.send_message("Your application is with the team.", ephemeral=True)


class Apply(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Apply", emoji="⚒️", style=discord.ButtonStyle.primary, custom_id="reave:apply")
    async def apply(self, interaction, button):
        await interaction.response.send_modal(Application())


class CloseTicket(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Close ticket", emoji="🔒", custom_id="reave:close")
    async def close(self, interaction, button):
        await interaction.response.send_message("Closing.")
        await interaction.channel.delete()


class Ticket(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Open ticket", emoji="🎫", style=discord.ButtonStyle.secondary, custom_id="reave:ticket")
    async def open(self, interaction, button):
        await interaction.response.defer(ephemeral=True)
        guild, user = interaction.guild, interaction.user
        name = f"ticket-{user.id}"
        channel = find_text(guild.text_channels, name)
        if channel is None:
            allow = discord.PermissionOverwrite(view_channel=True, send_messages=True)
            perms = {guild.default_role: discord.PermissionOverwrite(view_channel=False), guild.me: allow, user: allow}
            for role in guild.roles:
                if role.name in (LEAD, MOD):
                    perms[role] = allow
            channel = await guild.create_text_channel(name, overwrites=perms)
            await channel.send("Tell us what's going on. A Warden will answer.", view=CloseTicket())
        await interaction.followup.send(f"Your ticket: {channel.mention}", ephemeral=True)


VIEWS = {"📜・rules": Oath, "🎭・pick-roles": RoleMenu, "🤝・join-the-team": Apply, "🎫・support": Ticket}


async def link_reply(user, code):
    try:
        username = await link_account(code, str(user.id), str(user))
    except LinkError as error:
        return str(error)
    return f"Discord linked to Reave account **{sanitize(username, 24)}**. Your account and link are saved."


def find_text(channels, name):
    exact = discord.utils.get(channels, name=name)
    if exact is not None:
        return exact
    return next((channel for channel in channels if channel_slug(channel.name) == channel_slug(name)), None)


def find_category(guild, name):
    exact = discord.utils.get(guild.categories, name=name)
    if exact is not None:
        return exact
    return next((category for category in guild.categories if channel_slug(category.name) == channel_slug(name)), None)


def overwrites(guild, roles, level, read_only):
    hide = discord.PermissionOverwrite(view_channel=False)
    allow = discord.PermissionOverwrite(view_channel=True, send_messages=True, connect=True)
    look = discord.PermissionOverwrite(view_channel=True, send_messages=False)
    staff = [roles[LEAD], roles[MOD]]
    who = {
        "public": [], "community": [roles[MEMBER], roles[TEAM], roles[TESTER], *staff],
        "testing": [roles[TESTER], roles[TEAM], *staff], "dev": [roles[TEAM], roles[LEAD]], "staff": staff,
    }[level]
    result = {guild.me: allow}
    if level == "public":
        result[guild.default_role] = look if read_only else allow
        if read_only:
            for role in staff:
                result[role] = allow
    else:
        result[guild.default_role] = hide
        for role in who:
            result[role] = allow
    return result


def log_overwrites(guild, roles):
    bot = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True,
                                      embed_links=True, attach_files=True, manage_messages=True)
    developer = discord.PermissionOverwrite(view_channel=True, send_messages=False, read_message_history=True)
    return {guild.default_role: discord.PermissionOverwrite(view_channel=False), guild.me: bot,
            roles[LEAD]: developer, roles[TEAM]: developer}


async def ensure_roles(guild, definitions=ROLES):
    roles = {}
    for name, colour, permissions, hoist in definitions:
        roles[name] = discord.utils.get(guild.roles, name=name) or await guild.create_role(
            name=name, colour=discord.Colour(colour), permissions=permissions, hoist=hoist)
    return roles


async def ensure_log_channels(guild):
    definitions = [definition for definition in ROLES if definition[0] in (LEAD, TEAM)]
    roles = await ensure_roles(guild, definitions)
    permissions = log_overwrites(guild, roles)
    category = find_category(guild, LOG_CATEGORY)
    created = []
    if category is None:
        category = await guild.create_category(LOG_CATEGORY, overwrites=permissions)
        created.append(LOG_CATEGORY)
    else:
        await category.edit(overwrites=permissions)
    for key, name, topic in LOG_CHANNELS:
        channel = find_text(category.text_channels, name)
        if channel is None:
            channel = await category.create_text_channel(name, overwrites=permissions, topic=topic)
            created.append(name)
        else:
            await channel.edit(overwrites=permissions)
            if not channel.topic:
                await channel.edit(topic=topic)
    return category, created


class EventHTTP:
    def __init__(self, bot, token, host="127.0.0.1", port=8787):
        self.bot, self.token, self.host, self.port = bot, token, host, port
        self.runner = None

    async def start(self):
        if not self.token and not loopback_host(self.host):
            raise ValueError("REAVE_EVENTS_TOKEN is required when binding the event receiver outside loopback")
        app = web.Application(client_max_size=64 * 1024)
        app.router.add_get("/health", self.health)
        app.router.add_post("/events", self.events)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, self.host, self.port).start()

    async def close(self):
        if self.runner is not None:
            await self.runner.cleanup()

    async def health(self, request):
        ready = self.bot.is_ready()
        guild = self.bot.target_guild() if ready else None
        missing = self.bot.channel_status(guild) if guild is not None and hasattr(self.bot, "channel_status") else None
        return web.json_response({"ok": ready and guild is not None, "bot_ready": ready, "guild_id": guild.id if guild is not None and hasattr(guild, "id") else None,
                                  "private_channels_ready": not missing if missing is not None else None,
                                  "missing_channels": missing if missing is not None else [],
                                  "setup": "Run !setupupdate or /setupupdate in Discord." if missing else None,
                                  "error": "Set REAVE_DISCORD_GUILD_ID when the bot is in multiple servers or verify the configured ID." if ready and guild is None else None}, status=200 if ready and guild is not None else 503)

    async def events(self, request):
        authorization = request.headers.get("Authorization", "")
        if self.token:
            expected = "Bearer " + self.token
            if not hmac.compare_digest(authorization.encode("utf-8"), expected.encode("utf-8")):
                return web.json_response({"error": "unauthorized"}, status=401)
        elif not loopback_host(request.remote):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            payload = await request.json()
            event = validate_event(payload)
        except (ValueError, web.HTTPException):
            return web.json_response({"error": "invalid event"}, status=400)
        if not self.bot.is_ready():
            return web.json_response({"error": "bot not ready"}, status=503)
        guild = self.bot.target_guild()
        if guild is None:
            return web.json_response({"error": "set REAVE_DISCORD_GUILD_ID when the bot is in multiple servers"}, status=409)
        if not self.bot.enqueue(event):
            return web.json_response({"error": "event queue full"}, status=503)
        missing = self.bot.channel_status(guild, event_channels(event)) if hasattr(self.bot, "channel_status") else []
        if missing:
            return web.json_response({"ok": True, "delivery": "queued; private Discord channels are missing", "missing_channels": missing,
                                      "setup": "Run !setupupdate or /setupupdate in Discord."}, status=202)
        return web.json_response({"ok": True, "delivery": "queued for Discord"}, status=202)


class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.tree = app_commands.CommandTree(self)
        self.lock = asyncio.Lock()
        self.event_queue = asyncio.Queue(maxsize=1000)
        self.event_worker = None
        self.command_sync_task = None
        self.automod_worker = None
        self.event_http = None  # discord.Client owns `http`; do not overwrite its Discord API client.
        self.latest_online = {}
        self.online_messages = {}
        self.warned_channels = set()
        self.pending_events = {}
        self._community = None
        self.spam_guard = SpamGuard()
        register_features(self)

    def community_store(self):
        if self._community is None:
            self._community = CommunityStore()
        return self._community

    async def setup_hook(self):
        for view in (Oath, RoleMenu, Apply, Ticket, CloseTicket):
            self.add_view(view())
        token = os.environ.get("REAVE_EVENTS_TOKEN", "")
        enabled = os.environ.get("REAVE_EVENTS_ENABLED", "1").strip().casefold() not in {"0", "false", "no", "off"}
        if enabled:
            host = os.environ.get("REAVE_EVENTS_HOST", "127.0.0.1")
            try:
                port = int(os.environ.get("REAVE_EVENTS_PORT", "8787"))
                if not 1 <= port <= 65535:
                    raise ValueError("port must be 1-65535")
                self.event_http = EventHTTP(self, token, host, port)
                await self.event_http.start()
            except (OSError, ValueError) as error:
                logging.warning("Discord event receiver disabled: %s", sanitize(str(error)))
                if self.event_http is not None:
                    await self.event_http.close()
                self.event_http = None
        if self.command_sync_task is None:
            self.command_sync_task = asyncio.create_task(self.sync_commands())

    async def sync_commands(self):
        try:
            await self.tree.sync()
        except (discord.HTTPException, OSError, asyncio.TimeoutError) as error:
            logging.warning("Could not sync slash commands; !setupupdate remains available: %s", sanitize(str(error)))

    async def on_ready(self):
        if self.event_worker is None:
            self.event_worker = asyncio.create_task(self.consume_events())
        if self.automod_worker is None or self.automod_worker.done():
            self.automod_worker = asyncio.create_task(automod_timeout_worker(self))
        register_review_views(self)
        for guild in self.guilds:
            cleared = self.community_store().clear_level_roles(guild.id)
            if cleared:
                logging.info("Cleared %s legacy level-role mappings in guild %s; Discord roles were not deleted.", cleared, guild.id)
        link = discord.utils.oauth_url(self.user.id, permissions=discord.Permissions(administrator=True),
                                       scopes=("bot", "applications.commands"))
        print(f"\nOnline. Invite link:\n{link}\n\nUse /make for a new server, !setupupdate (or /setupupdate) for existing channels, or /help for community and moderation commands. Conduct automod is on by default.")
        if self.event_http:
            mode = "bearer token" if self.event_http.token else "loopback only; no token required"
            print(f"Private event receiver: http://{self.event_http.host}:{self.event_http.port}/events ({mode})")
            print(f"Event health: http://{self.event_http.host}:{self.event_http.port}/health; run !setupupdate or /setupupdate for private log channels.")
        else:
            print("Discord event receiver is disabled or failed to start; relay/game logs cannot arrive.")
        for guild in self.guilds:
            await self.publish_local(guild, {"type": "bot_log", "source": "discord-bot", "message": "Discord bot online."})

    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return
        content = message.content.strip()
        if content.casefold() == "!link" or content.casefold().startswith("!link "):
            if message.guild is not None:
                try:
                    if await handle_conduct_message(self, message):
                        return
                except Exception as error:
                    logging.warning("Could not check a public link command for automod: %s", sanitize(str(error)))
                if content.casefold() != "!link":
                    try:
                        await message.delete()
                    except discord.HTTPException:
                        pass
                try:
                    await message.channel.send(content="Use /link privately, or DM me `!link CODE`. Do not post link codes in public channels.", allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    pass
                return
            if content.casefold() == "!link":
                result = "Generate a code in the Reave account screen, then DM me `!link CODE`."
            else:
                result = await link_reply(message.author, content[5:].strip())
            try:
                await message.channel.send(content=result, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass
            return
        if message.guild is None:
            return
        if content.casefold() == "!setupupdate":
            result = await self.update_setup(message.guild, message.author)
            try:
                await message.channel.send(content=result, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as error:
                logging.warning("Could not reply to !setupupdate in guild %s: %s", message.guild.id, sanitize(str(error)))
            return
        try:
            await handle_message(self, message)
        except Exception as error:
            logging.warning("Could not process a community message: %s", sanitize(str(error)))

    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if getattr(before, "content", "") == getattr(after, "content", ""):
            return
        try:
            await handle_conduct_message(self, after, edited=True)
        except Exception as error:
            logging.warning("Could not check an edited message for automod: %s", sanitize(str(error)))

    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent):
        if getattr(payload, "cached_message", None) is not None or getattr(payload, "guild_id", None) is None or "content" not in getattr(payload, "data", {}):
            return
        guild = self.get_guild(payload.guild_id)
        channel = guild.get_channel(payload.channel_id) if guild is not None else None
        if channel is None:
            channel = self.get_channel(payload.channel_id)
        if channel is None or not hasattr(channel, "fetch_message"):
            return
        try:
            message = await channel.fetch_message(payload.message_id)
            await handle_conduct_message(self, message, edited=True)
        except discord.NotFound:
            return
        except Exception as error:
            logging.warning("Could not check an uncached edited message for automod: %s", sanitize(str(error)))

    async def on_member_join(self, member: discord.Member):
        try:
            await renew_member_cases(self, member)
        except Exception as error:
            logging.warning("Could not restore an automod timeout after rejoin: %s", sanitize(str(error)))

    async def close(self):
        for task in (self.event_worker, self.command_sync_task, self.automod_worker):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        if self.event_http:
            await self.event_http.close()
        if self._community is not None:
            self._community.close()
            self._community = None
        await super().close()

    def setup_update_unavailable(self, user):
        permissions = getattr(user, "guild_permissions", None)
        if permissions is None or not permissions.administrator:
            return "Admins only."
        if self.lock.locked():
            return "Already updating."
        return None

    async def update_setup(self, guild, user):
        unavailable = self.setup_update_unavailable(user)
        if unavailable:
            return unavailable
        async with self.lock:
            try:
                lead = discord.utils.get(guild.roles, name=LEAD)
                _, created = await ensure_log_channels(guild)
                if lead is None:
                    lead = discord.utils.get(guild.roles, name=LEAD)
                    if lead is not None:
                        await user.add_roles(lead)
                await self.flush_pending(guild)
                await self.publish_local(guild, {"type": "bot_log", "source": "discord-bot",
                "message": f"Developer log setup updated by {user.display_name}."})
            except discord.Forbidden:
                return "Missing permissions. Give the bot Administrator and place its role above the Revival roles."
            except discord.HTTPException as error:
                return f"Discord error: {sanitize(str(error))}"
        return "Developer-only log channels are ready. " + ("Created: " + ", ".join(created) + "." if created else "Existing channels were verified; nothing was duplicated.")

    def target_guild(self):
        configured = os.environ.get("REAVE_DISCORD_GUILD_ID", "")
        if configured.isdigit():
            return self.get_guild(int(configured))
        return self.guilds[0] if len(self.guilds) == 1 else None

    @staticmethod
    def channel_status(guild, keys=None):
        keys = tuple(keys) if keys is not None else tuple(CHANNEL_NAMES)
        category = find_category(guild, LOG_CATEGORY)
        if category is None:
            return list(keys)
        return [key for key in keys if find_text(category.text_channels, CHANNEL_NAMES[key]) is None]

    def enqueue(self, event):
        if self.event_queue.full():
            return False
        self.event_queue.put_nowait(event)
        return True

    async def consume_events(self):
        while True:
            event = await self.event_queue.get()
            try:
                guild = self.target_guild()
                if guild is not None:
                    await self.publish(guild, event)
            except Exception as error:
                logging.warning("Could not publish Reave event: %s", sanitize(str(error)))
            finally:
                self.event_queue.task_done()

    async def publish_local(self, guild, event):
        try:
            await self.publish(guild, validate_event(event))
        except (discord.HTTPException, ValueError) as error:
            logging.warning("Could not publish bot event: %s", sanitize(str(error)))

    def cache_pending(self, guild, event, keys):
        if not keys or event["type"] == "online":
            return
        pending = self.pending_events.setdefault(guild.id, [])
        if len(pending) >= 100:
            pending.pop(0)
        pending.append((event, tuple(keys)))

    async def flush_pending(self, guild):
        pending = self.pending_events.pop(guild.id, [])
        for index, (event, keys) in enumerate(pending):
            try:
                await self.publish(guild, event, keys)
            except discord.HTTPException as error:
                for remaining_event, remaining_keys in pending[index:]:
                    self.cache_pending(guild, remaining_event, remaining_keys)
                logging.warning("Could not flush queued events for guild %s: %s", guild.id, sanitize(str(error)))
                break
        latest = self.latest_online.get(guild.id)
        if latest is not None:
            await self.publish(guild, latest, ("online-status",))

    async def publish(self, guild, event, keys=None):
        if event["type"] == "online":
            self.latest_online[guild.id] = event
        keys = tuple(keys) if keys is not None else event_channels(event)
        category = find_category(guild, LOG_CATEGORY)
        if category is None:
            self.cache_pending(guild, event, keys)
            if guild.id not in self.warned_channels:
                self.warned_channels.add(guild.id)
                logging.warning("Run !setupupdate or /setupupdate in guild %s to create the private log channels; events are queued", guild.id)
            return
        missing = []
        for key in keys:
            channel = find_text(category.text_channels, CHANNEL_NAMES[key])
            if channel is None:
                missing.append(key)
                if (guild.id, key) not in self.warned_channels:
                    self.warned_channels.add((guild.id, key))
                    logging.warning("Missing private log channel %s; run !setupupdate or /setupupdate", key)
                continue
            if key == "online-status":
                await self.publish_online(guild, channel, event)
            else:
                await self.publish_message(channel, event)
        if missing:
            self.cache_pending(guild, event, missing)

    async def publish_message(self, channel, event):
        title, description = event_display(event)
        colour = discord.Colour.red() if event.get("level") == "error" or event["type"] == "error" else EMBER
        chunks = [description[index:index + 1700] for index in range(0, len(description), 1700)] or ["No details provided."]
        for chunk in chunks:
            embed = discord.Embed(title=title, description=chunk, colour=colour)
            embed.set_footer(text=f"Reave Community • {event.get('source', 'unknown')} • {event.get('received_at', '')}")
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    async def publish_online(self, guild, channel, event):
        title, description = event_display(event)
        embed = discord.Embed(title=title, description=description, colour=discord.Colour.green())
        embed.set_footer(text="Reave Community • online snapshot")
        embed.timestamp = datetime.now(timezone.utc)
        message = self.online_messages.get(guild.id)
        if message is None:
            try:
                async for previous in channel.history(limit=20):
                    if previous.author.id == self.user.id and previous.embeds and previous.embeds[0].footer.text == "Reave Community • online snapshot":
                        message = previous
                        break
            except discord.HTTPException:
                pass
        if message is not None:
            try:
                await message.edit(embed=embed)
                self.online_messages[guild.id] = message
                return
            except discord.NotFound:
                self.online_messages.pop(guild.id, None)
        self.online_messages[guild.id] = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


bot = Bot()


@bot.tree.command(name="make", description="Build the Reave Revival server")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
async def make(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator:
        return await interaction.response.send_message("Admins only.", ephemeral=True)
    if bot.lock.locked():
        return await interaction.response.send_message("Already building.", ephemeral=True)
    await interaction.response.defer(ephemeral=True, thinking=True)
    guild = interaction.guild
    async with bot.lock:
        try:
            roles = await ensure_roles(guild)
            await interaction.user.add_roles(roles[LEAD])
            for cat_name, level, channels in LAYOUT:
                category = find_category(guild, cat_name) or await guild.create_category(
                    cat_name, overwrites=overwrites(guild, roles, level, False))
                for entry in channels:
                    kind, name = entry.split(":", 1) if ":" in entry else ("t", entry)
                    if kind == "v":
                        if any(channel_slug(channel.name) == channel_slug(name) for channel in category.voice_channels):
                            continue
                        await category.create_voice_channel(name, overwrites=overwrites(guild, roles, level, False))
                        continue
                    if find_text(category.text_channels, name):
                        continue
                    channel = await category.create_text_channel(name, overwrites=overwrites(guild, roles, level, kind == "r"))
                    if name in POSTS:
                        title, text = POSTS[name]
                        embed = discord.Embed(title=title, description=text, colour=EMBER)
                        embed.set_footer(text="Reave Revival • unofficial fan project")
                        if name in VIEWS:
                            await channel.send(embed=embed, view=VIEWS[name]())
                        else:
                            await channel.send(embed=embed)
            await ensure_log_channels(guild)
            await bot.flush_pending(guild)
        except discord.Forbidden:
            return await interaction.followup.send("Missing permissions. Give the bot Administrator, then run /make again.", ephemeral=True)
        except discord.HTTPException as error:
            return await interaction.followup.send(f"Discord error: {sanitize(str(error))}", ephemeral=True)
    await interaction.followup.send("🔥 The fire is lit. Your server is ready.", ephemeral=True)


@bot.tree.command(name="setupupdate", description="Add or repair the developer-only Reave log channels")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
async def setupupdate(interaction: discord.Interaction):
    unavailable = bot.setup_update_unavailable(interaction.user)
    if unavailable:
        return await interaction.response.send_message(unavailable, ephemeral=True)
    await interaction.response.defer(ephemeral=True, thinking=True)
    text = await bot.update_setup(interaction.guild, interaction.user)
    await interaction.followup.send(text, ephemeral=True)


@bot.tree.command(name="link", description="Link your Discord account to your Reave community account")
async def link(interaction: discord.Interaction):
    await interaction.response.send_modal(LinkAccount())


@bot.tree.command(name="online", description="Show the latest community relay player count (developers only)")
@app_commands.guild_only()
async def online(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator and not any(role.name in (LEAD, TEAM) for role in interaction.user.roles):
        return await interaction.response.send_message("Developers only.", ephemeral=True)
    event = bot.latest_online.get(interaction.guild.id)
    if event is None:
        return await interaction.response.send_message("No relay snapshot yet. Start the relay and check the bot event receiver at /health; for remote senders configure matching REAVE_EVENTS_TOKEN values.", ephemeral=True)
    title, description = event_display(event)
    await interaction.response.send_message(embed=discord.Embed(title=title, description=description, colour=discord.Colour.green()), ephemeral=True)


async def post(interaction, channel_name, title, text, reactions):
    channel = find_text(interaction.guild.text_channels, channel_name)
    if channel is None:
        return await interaction.response.send_message("Run /make first.", ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    embed = discord.Embed(title=title, description=text, colour=EMBER)
    embed.set_author(name=interaction.user.display_name)
    message = await channel.send(embed=embed)
    for emoji in reactions:
        await message.add_reaction(emoji)
    await interaction.followup.send("Posted.", ephemeral=True)


@bot.tree.command(description="Suggest an idea")
@app_commands.guild_only()
async def suggest(interaction: discord.Interaction, idea: app_commands.Range[str, 1, 1500]):
    await post(interaction, "💡・suggestions", "Suggestion", idea, ["👍", "👎"])


@bot.tree.command(description="Report a bug")
@app_commands.guild_only()
async def bug(interaction: discord.Interaction, what_happened: app_commands.Range[str, 1, 1500]):
    await post(interaction, "🐛・bug-reports", "Bug report", what_happened, ["👀", "✅"])


@bot.tree.command(description="Start a yes/no poll")
@app_commands.guild_only()
async def poll(interaction: discord.Interaction, question: app_commands.Range[str, 1, 1500]):
    await post(interaction, "🗳️・polls", "Poll", question, ["✅", "❌"])


def main():
    directory = os.path.dirname(os.path.abspath(__file__))
    load_environment(directory)
    configure_gateway_logging(diagnostics_enabled())
    token = get_token(directory)
    if not token:
        raise SystemExit("Set DISCORD_TOKEN in your environment, or run start-bot.bat / start-termux.sh with --setup-token; never put it in source or chat.")
    try:
        bot.run(token)
    except discord.PrivilegedIntentsRequired:
        raise SystemExit("Enable Message Content Intent and Server Members Intent in Discord Developer Portal > Bot > Privileged Gateway Intents, save, and restart the bot.") from None
    except discord.LoginFailure:
        raise SystemExit(f"Discord rejected the bot token (401). Edit {os.path.join(directory, '.env')} or run the launcher with --setup-token. "
                         "In Discord Developer Portal > Bot, reset/copy the Bot Token (not the client secret). "
                         "If DISCORD_TOKEN is exported in your shell, it overrides .env. Never share the token.") from None


if __name__ == "__main__":
    main()
