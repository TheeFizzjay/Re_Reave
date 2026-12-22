# Reave Revival Discord bot

This is the setup bot you supplied, with the original roles, channels, posts, `/make`, `/suggest`, `/bug`, and `/poll` preserved. It also adds `/link`, `!setupupdate` and `/setupupdate`, private developer logs, and a loopback-by-default event receiver for the community relay and optional developer launcher. Normal VR clients forward through the relay, not directly to Discord.

## Install

Requires Python 3.10+.

```bash
python -m pip install -r discord_bot/requirements.txt
```

On Windows, you can double-click `discord_bot/start-bot.bat`; it checks the selected Python interpreter and installs missing bot dependencies automatically. If you run `bot.py` directly and see `No module named 'discord'`, run `py -3 -m pip install "discord.py>=2.4,<3"` (or `python -m pip install "discord.py>=2.4,<3"` if `py` is unavailable), then restart the bot. Use the same interpreter for installation and launch.

Create a Discord application/bot in the Discord Developer Portal, enable the bot, and invite it to your server using the link printed by the script. Under **Bot → Privileged Gateway Intents**, enable **Message Content Intent** so `!setupupdate` can read ordinary guild messages; save and restart the bot. Keep the bot token private; do not put it in source or chat.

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

## Setup commands

- `/make` creates the original server layout and now also creates the developer log category. It is safe to rerun; it does not duplicate existing channels.
- `!setupupdate` and `/setupupdate` are aliases for an existing server. They create missing log channels, repair their permissions, and do not recreate or alter your public/community/staff channels. Either is safe to rerun. The prefix command replies in the channel where it was sent; the slash command replies privately.
- `/online` is developer-only and shows the latest relay snapshot; the same snapshot is kept up to date in `🟢・online-status`.
- `/link` opens a private modal for the one-time code shown in the in-game account screen. Alternatively, DM the bot `!link CODE`. Do not post codes in public channels; public prefix commands are deleted when possible and are not processed. Codes expire in 10 minutes and can be used once.

`/make`, `!setupupdate`, and `/setupupdate` require Discord Administrator permission. The bot needs permission to manage roles/channels and send embeds; it also needs View Channel and Send Messages where you type `!setupupdate`. Place its role above the Revival roles if Discord rejects role assignment. Discord server owners and users with Administrator can bypass channel permissions; other roles, including Warden unless they also have Restoration Team, cannot see the log category.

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
