# Reave Revival Discord bot

This is the setup bot you supplied, with the original roles, channels, posts, `/make`, `/suggest`, `/bug`, and `/poll` preserved. It also adds `/link`, `!setupupdate` and `/setupupdate`, private developer logs, a loopback-by-default event receiver, persistent XP/levels, conduct automod with administrator review, moderation, reports, announcements, and community utilities. Normal VR clients forward through the relay, not directly to Discord.

## Install

Requires Python 3.10+.

```bash
python -m pip install -r discord_bot/requirements.txt
```

On Windows, double-click `discord_bot/start-bot.bat`. It selects Python 3.10+, checks GitHub for bot updates, installs missing/changed dependencies, and starts the bot. It prompts privately for `DISCORD_TOKEN` on first launch and saves it to `discord_bot/.env`; that file is ignored by Git. If you already have the bot in a separate folder, put the updated `.bat` and `launcher.py` beside `bot.py`; the `.bat` can bootstrap `launcher.py` from GitHub if it is missing and online. If you run `bot.py` directly and see `No module named 'discord'`, run `py -3 -m pip install "discord.py>=2.4,<3"` (or `python -m pip install "discord.py>=2.4,<3"` if `py` is unavailable), then restart the bot. Use the same interpreter for installation and launch.

Create a Discord application/bot in the Discord Developer Portal, enable the bot, and invite it to your server using the link printed by the script. Under **Bot → Privileged Gateway Intents**, enable **Message Content Intent** (for prefix commands, XP, and conduct filtering) and **Server Members Intent** (to notify every administrator); save and restart the bot. Keep the bot token private; do not put it in source or chat.

Windows PowerShell:

```powershell
$env:DISCORD_TOKEN = "your-discord-bot-token"
# Optional when the bot and relay are on the same PC:
# $env:REAVE_EVENTS_TOKEN = "a-different-long-random-secret"
$env:REAVE_DISCORD_GUILD_ID = "your-discord-server-id"
py -3 discord_bot/bot.py
```

Linux/macOS:

```bash
export DISCORD_TOKEN='your-discord-bot-token'
# Optional when the bot and relay are on the same PC:
# export REAVE_EVENTS_TOKEN='a-different-long-random-secret'
export REAVE_DISCORD_GUILD_ID='your-discord-server-id'
python3 discord_bot/bot.py
```

`REAVE_DISCORD_GUILD_ID` is optional when the bot is in exactly one server. Set it when the bot is in multiple servers so events cannot go to the wrong guild. The bot prints an invite link and syncs slash commands globally in the background; Discord can take time to show new global commands. Once the bot is online, type `!setupupdate` in a server channel without waiting for slash registration. Restart the bot after updating it.

## Termux on Android

In Termux (no root required):

```sh
pkg update && pkg install -y git python
git clone --depth 1 --branch arena/2c7706d6-re-reave https://github.com/TheeFizzjay/Re_Reave.git
cd Re_Reave
sh discord_bot/start-termux.sh
```

The script creates a venv under Termux home (`$HOME/.local/share/reave-bot/venv`), checks GitHub, installs/updates dependencies, and prompts for the token if it is not already set. The venv stays off Android shared storage because `/storage/emulated/0` cannot create the symlink Python needs; it can reuse already-installed Termux packages. Set `REAVE_BOT_VENV_PATH` to override the location, or `REAVE_BOT_VENV=0` to use system Python. It also requests a Termux wake lock when `termux-wake-lock` is available; set `REAVE_BOT_WAKE_LOCK=0` to disable that. If the wake-lock command is missing, it is optional: install `termux-api` and the Termux:API Android companion app if you want it. Android can still stop Termux in the background; keep it open and exempt it from battery optimization if you want it to stay online. A phone is not a 24/7 guarantee; use a VPS if you need that.

To update and restart from another Termux session (or after pressing Ctrl+C in the current one):

```sh
cd /storage/emulated/0/Download/reavebot/Re_Reave && sh discord_bot/start-termux.sh --update-only && sh discord_bot/start-termux.sh --restart
```

If your checkout is elsewhere, change the `cd` path. The first command updates older launchers that do not yet know `--restart`; after that, `sh discord_bot/start-termux.sh --restart` alone is enough. `--restart` checks GitHub, then stops only bot processes from that checkout and starts the updated bot. It preserves `.env` and SQLite data; it does not stop other repositories or the relay. Normal `sh discord_bot/start-termux.sh` also checks for updates but does not stop an already-running instance.

If `session has been invalidated` repeats and `Online. Invite link:` never appears, the bot warns after three consecutive invalidations. Check that no other copy is running with the same token (another Termux session, PC, or host). To see whether it is sending `IDENTIFY` (fresh login) or `RESUME` (existing session), run:

```sh
REAVE_BOT_GATEWAY_DIAGNOSTICS=1 sh discord_bot/start-termux.sh --restart
```

This mode shows safe gateway events and close codes, not raw payloads, tokens, or session IDs. If it still never reaches `READY`, share the diagnostic lines, not your `.env` or token. An explicit `401` is a token rejection; `4014` means privileged intents are disabled in Discord Developer Portal → Bot. The bot needs **Message Content Intent** and **Server Members Intent**.

To save or replace the token without starting the bot:

```sh
sh discord_bot/start-termux.sh --setup-token
# Show the exact token file path without printing its contents:
sh discord_bot/start-termux.sh --token-path
```

On Windows: `start-bot.bat --setup-token`. On Linux/macOS, `sh discord_bot/start-bot.sh` works too. The canonical file is `discord_bot/.env` (beside `bot.py`); from the repository root, use `nano discord_bot/.env`. A repository-root `.env` is read only as a fallback when the bot-local file does not provide that setting. `--token-path` prints the canonical path without showing the token. If Discord returns `401 Unauthorized`, reset/copy the **Bot Token** in Discord Developer Portal → Bot (not the client secret), then replace it in the canonical file; an exported `DISCORD_TOKEN` overrides `.env`. The token is never printed or uploaded. Do not share `.env` or `data/`.

## Automatic GitHub updates

Every normal launch checks `TheeFizzjay/Re_Reave` on branch `arena/2c7706d6-re-reave` (the branch containing this bot). It downloads only managed bot source, requirements, documentation and launcher scripts from GitHub's API; it verifies each Git blob hash before writing. It does not download the game, client DLL, or relay files. Local `.env`, SQLite data, and unrelated files are never overwritten; changed managed files and the retired `level_roles.py` are backed up under `discord_bot/.update-backups/`. Git is not required once the bot folder is installed. If Windows locks the currently running `.bat` during a future wrapper update, the other bot files still update and the new wrapper is saved under `.update-backups/`; run `py -3 launcher.py --update-only` from the bot folder outside the `.bat` to apply it.

- `--check-update`: report changes without downloading or starting.
- `--update-only`: download updates and exit.
- `--restart`: on Linux/Termux, stop an existing bot from this checkout after checking for updates, then start it again. Run from another Termux session or after Ctrl+C.
- `--no-update`: skip GitHub and start the local copy; `REAVE_BOT_NO_UPDATE=1` does the same.
- `--strict-update`: fail instead of starting locally if GitHub is unavailable. By default, a network failure warns and starts the existing bot.
- `--branch main` or `REAVE_BOT_BRANCH=main`: select another published branch; `--repo OWNER/REPO` or `REAVE_BOT_REPO` selects another repository. The default is the active branch above, not `main`, until these changes are merged there.

Examples: `start-bot.bat --check-update` (Windows) or `sh discord_bot/start-termux.sh --update-only` (Termux). The updater does not require a GitHub token for this public repository.

## Setup commands

- `/make` creates the original server layout and now also creates the developer log category. It is safe to rerun; it does not duplicate existing channels.
- `!setupupdate` and `/setupupdate` are aliases for an existing server. They create missing log channels, repair their permissions, and do not recreate or alter your public/community/staff channels. Either is safe to rerun. The prefix command replies in the channel where it was sent; the slash command replies privately.
- `/online` is developer-only and shows the latest relay snapshot; the same snapshot is kept up to date in `🟢・online-status`.
- `/link` opens a private modal for the one-time code shown in the in-game account screen. Alternatively, DM the bot `!link CODE`. Do not post codes in public channels; public prefix commands are deleted when possible and are not processed. Codes expire in 10 minutes and can be used once.

`/make`, `!setupupdate`, and `/setupupdate` require Discord Administrator permission. The bot needs permission to manage roles/channels and send embeds; it also needs View Channel and Send Messages where you type `!setupupdate`. Place its role above the Revival roles if Discord rejects role assignment. Discord server owners and users with Administrator can bypass channel permissions; other roles, including Warden unless they also have Restoration Team, cannot see the log category.

## Levels and community commands

- `/rank [member]` privately shows level, total XP, progress and server rank. `/leaderboard` posts the top 10 in the channel. Prefix aliases: `!rank [@member]` and `!leaderboard`.
- Members earn 15–25 XP per message with a 60-second cooldown by default. Bots, DMs, empty messages, `!` commands, and literal `/delete` reply commands are excluded. Level 1 starts at 0 XP; level 2 is 100 XP, level 3 is 300 XP; the formula is `50 × (level − 1) × level`.
- `/levelconfig` lets admins change XP, cooldown, announcements and an optional announcement channel. Announcements default to the channel where the member leveled up. `/resetxp` requires `confirm:true`.
- Automatic level roles were removed. The bot clears old level-role mappings on startup, but does not delete Discord roles or remove roles already assigned to members; manage those manually in Discord. The original `/make` roles and role picker are unchanged.
- `/help` lists commands; `!help` works before slash sync. `/ping`, `/serverinfo`, `/userinfo [member]`, `/avatar [member]`, `/report`, and `/announce` are also available. `/report` goes privately to `🚨・reports` (or the configured `/modlog` channel); `/announce` posts without pinging everyone.

XP, settings, automod cases and moderation history are stored per Discord server in `discord_bot/data/community.sqlite3`. Set `REAVE_BOT_DB` to change the path. Stop the bot before copying/backing up the database. Message Content Intent is required for prefix commands, XP and conduct filtering; Server Members Intent is required to find and notify all administrators.

## Moderation and automod

| Command | Permission / behavior |
| --- | --- |
| `/mod user:@member` | Administrator only; creates/reuses the red Moderator role, grants Kick Members, Ban Members, Moderate Members and Manage Messages, and DMs commands and basic moderator guidance |
| `/delete [message:<link or ID>] [reason:...]` | Manage Messages; delete one message by ID/link, or reply to a message with literal `/delete`; **Apps → Delete message** is also available on a message |
| `/warn`, `/warnings`, `!warn @member reason`, `!warnings @member` | Moderate Members; warnings are persistent and warn DMs are best-effort |
| `/clearwarnings` | Manage Server; clears active warnings but preserves audit history |
| `/modhistory [member] [limit]` | Moderate Members; recent cases, up to 25 |
| `/timeout`, `/untimeout` | Moderate Members; 1–40,320 minutes (28 days maximum) |
| `/kick` | Kick Members |
| `/ban`, `/unban` | Ban Members; optional 0–7 days of message deletion for bans; unban takes a Discord user ID |
| `/purge` | Manage Messages; 1–100 recent messages, optionally from one member; Discord only bulk-deletes messages under 14 days |
| `/slowmode` | Manage Channels; 0–21,600 seconds, 0 disables |
| `/modlog` | Manage Server; choose a staff-only channel; otherwise the existing `📋・mod-log` is used if present |
| `/automod` | Manage Server; conduct/profanity/bullying are on by default; optional spam, excessive mentions, invite blocking and 0–60 minute spam timeout |
| `/automodcase case_id:<id> action:<release\|keep\|ban>` | Administrator only; fallback for alert buttons; `confirm:true` is required for ban |

Slash moderation replies are private and cases are logged to the staff mod-log when available. Prefix `!warn`/`!warnings` attempts to delete the command and DM the moderator; use slash commands if DMs are disabled. The bot checks Discord permissions and role hierarchy; its role must be above targets. Discord does not allow bots to timeout or ban the server owner, so owner violations are still deleted, logged and reported, but cannot be timed out by the bot.

For `/delete`, Discord's slash picker does not provide the replied-message target to bots. Reply to a message and send literal `/delete` (or `/delete reason`) if Discord lets it send as text; if the picker intercepts it, use the message's **Apps → Delete message** menu, or `/delete message:<message link or ID>`. The bot deletes only the selected message and logs the action. `/mod` reuses an existing `Moderator`/`Mod` role when safe, makes it red, and adds only the required permissions; it refuses managed roles or roles with broader administrator permissions. If DMs are closed, the admin receives the guidance privately to forward.

Conduct automod applies to **everyone, including administrators and moderators**. Profanity and targeted bullying such as `you suck` get a **5-minute timeout** and a reminder to be nice. Threats, hate speech, serious harassment, or repeated abuse get a **9,999,999-minute policy**: Discord caps an individual timeout at 28 days, so the bot renews it in 28-day chunks until an administrator releases or bans the member, or the requested duration ends. The bot also checks edited messages. Send `736237362827` in a server channel to test the 5-minute flow; it is a real trigger, so use it only when ready (the test works for admins too).

Every administrator is notified by DM when possible; the same alert is posted to `/modlog`, `📋・mod-log`, or `🚨・reports` when available. Alerts include the person, original message, channel, timestamp, timeout, and buttons to **Release timeout**, **Keep timeout**, or **Ban** (ban asks for confirmation). If DMs are closed, the staff-channel alert mentions the affected administrators. Enable **Server Members Intent** so the bot can find all admins. The existing spam/mention/invite filters remain opt-in via `/automod enabled:true`; they are not exempt for staff. Repeated spam is deleted and audit entries/timeouts are throttled to avoid floods.

## Private log category

`🧾 LOGS` is hidden from `@everyone`. Only `👑 Revival Lead`, `⚒️ Restoration Team`, and the bot are explicitly granted access; developers are read-only and the bot posts updates.

| Channel | Contents |
| --- | --- |
| `📥・game-logs` | Sanitized MelonLoader/Unity log lines and warnings from normal VR through the relay, or from the optional developer launcher; known telemetry/RemoteAPI warnings are not game errors |
| `🖥️・server-logs` | Community relay startup, shutdown and diagnostics |
| `🚪・joins-leaves` | Successful relay joins and departures, with room and reason |
| `🟢・online-status` | One edited status message with player count, rooms and names |
| `🚨・errors` | Relay/game errors and trace IDs; informational XR chatter and known telemetry warnings do not go here |
| `🌐・outbound` | Community-only policy and game log notices; not proof of network delivery |
| `🤖・bot-logs` | Bot startup and setup-update notices |

## Connect the relay and game launcher

Run the bot and relay on the same PC for the default setup. The receiver starts automatically on `http://127.0.0.1:8787/events`; when neither process sets `REAVE_EVENTS_TOKEN`, only loopback connections are accepted and no token is needed. If you set a token on the bot, set the same token on the relay (and optional developer launcher); it is separate from the relay's `REAVE_TOKEN` and is never sent to Discord as a message. `REAVE_EVENTS_PORT` changes the port; `REAVE_EVENTS_HOST` changes the bind address; `REAVE_EVENTS_ENABLED=0` explicitly disables forwarding/receiving.

```powershell
py -3 server/reave_server.py
```

The relay emits joins, leaves, errors, startup/shutdown and an online snapshot every 60 seconds. `--online-interval 0` disables periodic snapshots; joins/leaves still update the status. Normal VR clients (v1.3.0+) send bounded, sanitized current-session `MelonLoader/Latest.log` and Unity `Player.log` diagnostics through their existing relay connection; v1.3.1 filters informational XR startup chatter and separates warnings from errors. Players need no Discord token, Python, firewall changes, or administrator privileges. The optional developer launcher forwards new lines and optional `--log-file PATH` files; it does not send old log files. Paths, IPs and tokens are redacted before forwarding and again by the bot.

For a remote setup, set `REAVE_EVENTS_URL` on the relay to the bot receiver URL and set the same `REAVE_EVENTS_TOKEN` on **bot and relay only**. Bind the bot with `REAVE_EVENTS_HOST=0.0.0.0` only behind a trusted VPN or HTTPS reverse proxy; a non-loopback bind without a token is rejected. Plain HTTP outside loopback is not encrypted. The game and relay never need the Discord bot token; players never need the separate event token.

Discord account linking uses a separate bot-to-relay TCP connection. The default is `127.0.0.1:7777` and needs no token when bot and relay are on the same PC. If they are on different machines, set `REAVE_RELAY_HOST`/`REAVE_RELAY_PORT` on the bot and the same private `REAVE_LINK_TOKEN` on bot and relay; use a trusted VPN/tunnel because the relay TCP connection is not encrypted. This token is separate from `DISCORD_TOKEN`, `REAVE_EVENTS_TOKEN`, and the player relay token. The relay stores the Discord ID/name with the community account; it never receives the Discord bot token.

Run `!setupupdate` or `/setupupdate` to create private log channels. The bot queues up to 100 events and the latest online snapshot when channels are missing; rerunning setup flushes them. `http://127.0.0.1:8787/health` reports bot readiness, selected guild, and missing channels. If the bot is offline or returns an authentication/guild error, the relay/launcher warns in its console; gameplay continues and delivery is best-effort/bounded. The default developer launcher leaves Windows Firewall unchanged; explicit firewall options are optional and not required by VR players. The bot receives log lines and policy notices, not arbitrary network packets or unknown Alta API payloads.
