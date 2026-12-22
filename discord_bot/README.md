# Reave Revival Discord bot

This is the setup bot you supplied, with the original roles, channels, posts, `/make`, `/suggest`, `/bug`, and `/poll` preserved. It also adds `!setupupdate` and `/setupupdate`, private developer logs, and a local authenticated event receiver for the community relay and game launcher.

## Install

Requires Python 3.10+.

```bash
python -m pip install -r discord_bot/requirements.txt
```

Create a Discord application/bot in the Discord Developer Portal, enable the bot, and invite it to your server using the link printed by the script. Under **Bot → Privileged Gateway Intents**, enable **Message Content Intent** so `!setupupdate` can read ordinary guild messages; save and restart the bot. Keep the bot token private; do not put it in source or chat.

Windows PowerShell:

```powershell
$env:DISCORD_TOKEN = "your-discord-bot-token"
$env:REAVE_EVENTS_TOKEN = "a-different-long-random-secret"
$env:REAVE_DISCORD_GUILD_ID = "your-discord-server-id"
py -3 discord_bot/bot.py
```

Linux/macOS:

```bash
export DISCORD_TOKEN='your-discord-bot-token'
export REAVE_EVENTS_TOKEN='a-different-long-random-secret'
export REAVE_DISCORD_GUILD_ID='your-discord-server-id'
python3 discord_bot/bot.py
```

`REAVE_DISCORD_GUILD_ID` is optional when the bot is in exactly one server. Set it when the bot is in multiple servers so events cannot go to the wrong guild. The bot prints an invite link and syncs slash commands globally in the background; Discord can take time to show new global commands. Once the bot is online, type `!setupupdate` in a server channel without waiting for slash registration. Restart the bot after updating it.

## Setup commands

- `/make` creates the original server layout and now also creates the developer log category. It is safe to rerun; it does not duplicate existing channels.
- `!setupupdate` and `/setupupdate` are aliases for an existing server. They create missing log channels, repair their permissions, and do not recreate or alter your public/community/staff channels. Either is safe to rerun. The prefix command replies in the channel where it was sent; the slash command replies privately.
- `/online` is developer-only and shows the latest relay snapshot; the same snapshot is kept up to date in `🟢・online-status`.

`/make`, `!setupupdate`, and `/setupupdate` require Discord Administrator permission. The bot needs permission to manage roles/channels and send embeds; it also needs View Channel and Send Messages where you type `!setupupdate`. Place its role above the Revival roles if Discord rejects role assignment. Discord server owners and users with Administrator can bypass channel permissions; other roles, including Warden unless they also have Restoration Team, cannot see the log category.

## Private log category

`🧾 LOGS` is hidden from `@everyone`. Only `👑 Revival Lead`, `⚒️ Restoration Team`, and the bot are explicitly granted access; developers are read-only and the bot posts updates.

| Channel | Contents |
| --- | --- |
| `📥・game-logs` | Sanitized MelonLoader/Unity log lines from the Windows launcher |
| `🖥️・server-logs` | Community relay startup, shutdown and diagnostics |
| `🚪・joins-leaves` | Successful relay joins and departures, with room and reason |
| `🟢・online-status` | One edited status message with player count, rooms and names |
| `🚨・errors` | Relay/game errors and trace IDs |
| `🌐・outbound` | Community-only firewall policy notices |
| `🤖・bot-logs` | Bot startup and setup-update notices |

## Connect the relay and game launcher

Run the bot, relay, and game on the same PC for the default setup. Set the same `REAVE_EVENTS_TOKEN` in each process; this is separate from the relay's `REAVE_TOKEN` and is never sent to Discord as a message. The receiver defaults to `http://127.0.0.1:8787/events` and is disabled if the event token is unset. `REAVE_EVENTS_PORT` changes the port; `REAVE_EVENTS_HOST` changes the bind address.

```powershell
$env:REAVE_EVENTS_TOKEN = "the-same-long-random-secret"
py -3 server/reave_server.py
```

The relay emits joins, leaves, errors, startup/shutdown and an online snapshot every 60 seconds. `--online-interval 0` disables periodic snapshots; joins/leaves still update the status. The launcher forwards new lines from `MelonLoader/Latest.log`, Unity `Player.log`, and optional `--log-file PATH` files. It does not send old log files or raw secrets; paths, IPs and tokens are redacted. The bot also redacts before posting.

For a remote setup, set `REAVE_EVENTS_URL` to the bot receiver URL and bind the bot with `REAVE_EVENTS_HOST=0.0.0.0` only behind a trusted VPN/firewall or HTTPS reverse proxy. The receiver uses bearer authentication; plain HTTP outside loopback is not encrypted. The game and relay never need the Discord bot token.

If the bot is offline, relay/game operation continues; event delivery is best-effort and bounded. Run `!setupupdate` or `/setupupdate` before expecting logs to appear. The launcher blocks native Internet traffic; it forwards log lines and policy notices, not arbitrary network packets or unknown Alta API payloads.
