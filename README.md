# Reave Community: headless server + client mod

This repository contains three matching pieces:

| Piece | What it does | Where |
| --- | --- | --- |
| **Headless server** | Accepts TCP connections, rooms, shared-token handshakes and player camera positions; stores community accounts and Discord links in SQLite | `server/reave_server.py` |
| **Client mod** | MelonLoader IL2CPP mod with a VR login/account screen, relay connection, peer markers and sanitized game diagnostics from normal VR launches | `client/ReaveCommunity.Client.dll` (prebuilt), `client/` (source) |
| **Discord bot** | Preserves your Revival setup bot and adds `/link`, `!setupupdate` / `/setupupdate`, developer-only logs, persistent levels, conduct automod with administrator review, and Windows/Termux auto-updating launchers | `discord_bot/bot.py` |

**Important:** this is a working community relay/peer overlay, **not a restoration of Alta's original game server**. The new username/password accounts are community accounts only; they do not authenticate with Alta or bypass its original login, matchmaking, raid simulation, combat, AI, loot, or inventory persistence. The supplied `Assembly-CSharp.dll` is an IL2CPP interop wrapper: it contains UI/helpers, not the original networking implementation. The client is compiled and tested against the included server; no Windows Reave executable or headset was available here, so the original game-entry error and VR rendering have not been verified in-game.

## 1. Start the headless server

Requires Python 3.10+; no pip packages are needed.

```bash
python server/reave_server.py
```

Windows: double-click `server/start-server.bat`, or run `py -3 server/reave_server.py`. Linux/macOS: `./server/start-server.sh` (or `python3 server/reave_server.py`).

Defaults: `0.0.0.0:7777` (all IPv4 interfaces), TCP, 16 players globally. The server prints joins/leaves and stays in the terminal; press Ctrl+C to stop. To change it:

```bash
python server/reave_server.py --host 0.0.0.0 --port 7777 --max-players 16
```

For friends, set the same shared token on the server and every client. Prefer an environment variable instead of putting it in command history:

```powershell
$env:REAVE_TOKEN = "replace-with-a-long-random-secret"
py -3 server/reave_server.py
```

```bash
export REAVE_TOKEN='replace-with-a-long-random-secret'
python3 server/reave_server.py
```

`--token` is also supported. The token is not sent in plaintext; the handshake uses HMAC-SHA256 with a fresh nonce. The connection itself is **not encrypted**: use a trusted VPN/tunnel or private network when using passwords over a network; do not expose plain TCP publicly. Names and positions are not private.

Community accounts are enabled by default and stored in `server/data/accounts.sqlite3` (ignored by Git). Use `--accounts-db PATH` or `REAVE_ACCOUNTS_DB` to choose a persistent location; back up that file. Passwords are salted PBKDF2-SHA256 hashes, never plaintext. Sessions expire after 30 days; Discord IDs and names are saved with the account. Guest relay access remains available for existing clients by default; use `--require-accounts` or `REAVE_REQUIRE_ACCOUNTS=1` to require a community login before joining. This does not change Alta's original game gate.

### LAN and port forwarding

- **Same PC:** client host `127.0.0.1`.
- **Same LAN:** client host is the server PC's LAN IPv4 address (for example `192.168.1.50`). Keep the server bound to `0.0.0.0` and allow inbound **TCP 7777** in the host firewall.
- **Internet:** forward **TCP 7777** on the router to the server PC's LAN address, allow it in the firewall, and give friends your public IP or DDNS hostname. Forward TCP, not UDP. This is the community relay's port, not a claim about Alta's original port.
- If your ISP uses CGNAT or your router cannot forward, use a VPN/tunnel or a VPS; the mod cannot bypass that. Do not expose an unprotected server publicly; configure a token and keep the player limit reasonable.

## 2. Install the client mod

1. Use **MelonLoader 0.7.x for Unity IL2CPP** on a Windows PCVR installation of Reave (not a Quest standalone APK). Install it with the [official MelonLoader project](https://github.com/LavaGang/MelonLoader), then launch the game once so it generates its interop assemblies. Do not install BepInEx and MelonLoader together.
2. Copy **only** `client/ReaveCommunity.Client.dll` to `<Reave game folder>/Mods/`. Do **not** replace the game's `Assembly-CSharp.dll` or copy the build-stub DLL. The client uses Unity reflection; it does not require your supplied interop DLL to be overwritten.
3. Players launch the main `Reave.exe` normally in VR. **No administrator/UAC, Windows Firewall changes, Python, Discord token, or desktop launcher are required on player PCs.** The client creates `<Reave game folder>/UserData/ReaveCommunity/config.json` on first launch. The desktop launcher below is only for the developer's headset-free testing; it is not a player feature and is not distributed to players.
4. Edit that config and restart the game. The config is also provided as `client/config.example.json`:

```json
{
  "host": "127.0.0.1",
  "port": 7777,
  "room": "lobby",
  "name": "Player",
  "token": "",
  "auto_connect": true,
  "send_hz": 10,
  "reconnect_seconds": 5,
  "show_markers": true,
  "scene_isolation": true,
  "show_hud": true,
  "desktop_mode": false,
  "community_only": true,
  "diagnostics": true
}
```

Change `host` to the server PC's LAN/public address, choose a unique `name`, and use the same `room` and `token` as your friends. `REAVE_HOST`, `REAVE_PORT`, `REAVE_ROOM`, `REAVE_NAME`, `REAVE_TOKEN`, `REAVE_DESKTOP`, `REAVE_COMMUNITY_ONLY`, `REAVE_DIAGNOSTICS`, and `REAVE_CLIENT_CONFIG` environment variables can override the corresponding config values/path. The config is read at startup; restart after editing. `diagnostics` defaults to `true`: sanitized current-session MelonLoader/Unity logs are queued through the already configured relay for developer-only Discord logs. It does not contact Discord directly and does not require a separate token from players. Set it to `false` to disable game-log forwarding on that client; relay joins/online are independent.

The client reconnects automatically. It shows a colored sphere at each peer's camera position when Unity APIs are available; it does not spawn original player avatars. The optional status HUD uses Unity IMGUI and may be unavailable if that module is stripped. Connection status, joins/leaves, and errors are always written to the MelonLoader log. `scene_isolation` hides markers from different Unity scene names; set it to `false` if you want to see all peers in the room regardless of scene.

### Community login and Discord linking

- The account screen opens automatically in VR when the mod starts. Look at a key or button for about 1.3 seconds to select it, or use a controller trigger. The on-screen keyboard supports letters, numbers and common password symbols; Shift changes case. On desktop, click and type normally; **F8** toggles the screen. The compact Account button reopens it after dismissal.
- Choose **Create account**, enter a username (3–24 letters, digits, dots, underscores or dashes), a password of at least 8 characters, and confirm it. Choose **Log in** on later launches. **Remember me** is on by default: only a session token and username are saved in `UserData/ReaveCommunity/session.json` (or `REAVE_SESSION_FILE`); the password is never saved locally. Do not share that file. The account itself remains on the relay database.
- After signing in, choose **Generate code**, then use `/link` in Discord and enter the code in the private modal, or DM the bot `!link CODE`. Codes expire in 10 minutes and are single-use. The game polls for the link and shows the linked Discord name. The bot connects to the relay on `127.0.0.1:7777` by default; for a separate machine set `REAVE_RELAY_HOST`/`REAVE_RELAY_PORT` and the same private `REAVE_LINK_TOKEN` on bot and relay, over a trusted VPN/tunnel. Players never need a Discord or event token.
- Guest relay access is optional by default. Community login is separate from Alta's original login and does not itself fix the generic original game error.

## 3. Optional developer desktop test environment (Windows)

This is only a headset-free test environment for the developer. **VR players launch the main `Reave.exe` normally**; do not distribute the desktop launcher or simulator to players. It does not change the system-wide OpenXR runtime, and by default it does not touch Windows Firewall or request Administrator privileges.

The log you supplied reached the community relay, then failed with `XR_ERROR_FORM_FACTOR_UNAVAILABLE` and `Unable to create compositor: -1006` in **Oculus OpenXR**. The updated client includes a process-local launcher for [puppetxr 0.2.0](https://github.com/FlexW/puppetxr/tree/v0.2.0), an MIT-licensed OpenXR simulator that reports a headset and two controllers and has compatibility for Meta's `OVRPlugin`. It is selected **before Reave starts**, without changing your system-wide OpenXR runtime or registry. The launcher downloads the pinned Windows x64 archive (about 13 MB) on first use and verifies its SHA-256; it needs Python 3.8+ and internet access only for that first download. The runtime is not bundled in this repository; see [third-party notices](client/THIRD_PARTY_NOTICES.md).

1. Copy `client/launch-desktop.bat` and `client/desktop_launcher.py` to the **game folder**, next to `Reave.exe`. Keep the updated `ReaveCommunity.Client.dll` in `Mods/` as above. Optionally copy `client/desktop-runtime.json` beside the launcher to customize the simulator; a default is embedded if it is absent.
2. Close Reave, then double-click `launch-desktop.bat`. It finds `Reave.exe` beside it. If Steam is required by your copy, leave Steam running. The simulator is installed under `UserData/ReaveCommunity/puppetxr/` and does not require administrator privileges.
3. If Reave opens a separate **puppetxr** preview window, click it to capture the mouse. The regular Reave window may still be present; use the preview for input and to see the simulated headset view. Press **F1** for the simulator's controls or **Esc** to release the mouse.

| Key | Desktop headset mode |
| --- | --- |
| `1` | Body mode (default) |
| `W A S D` | Move forward/left/back/right |
| `Q` / `E` | Move down/up |
| Mouse | Look around after clicking the preview; `Esc` releases it |
| `3` | Hands mode: `WASD` moves the left hand; `IJKL`/arrows move the right hand; mouse turns the right hand, Shift+mouse turns the left |
| `U` / `O` | Trigger / grip; mouse left/right also trigger/grip |
| `H` / `Y` | Primary / secondary controller button |
| `2` | Thumbsticks: `WASD` left, `IJKL`/arrows right |
| `R` / `0` | Reset head and hands / reset hands only |
| `T` | Toggle tracked hand vs controller for the primary hand (Shift+T left, Ctrl+T right) |

The launcher uses Quest 2 / Oculus Touch compatibility by default. It sets `REAVE_DESKTOP=1` for the mod and `XR_RUNTIME_JSON` only for the Reave process. The config's `desktop_mode` remains `false` by default so normal headset users are unchanged; set it to `true` only for the optional flat fallback without the launcher. The runtime's own controls are not implemented by the Python server or by the relay.

If the launcher cannot download, download [`puppetxr-0.2.0-windows-x64.zip`](https://github.com/FlexW/puppetxr/releases/download/v0.2.0/puppetxr-0.2.0-windows-x64.zip) yourself and run `launch-desktop.bat --archive "C:\path\to\puppetxr-0.2.0-windows-x64.zip"`. For an executable elsewhere: `launch-desktop.bat --game "C:\path\to\Reave.exe"`. `--install-only` downloads without launching; `--dry-run` shows the command without launching. If Unity still complains about stereo/compositor startup, try `launch-desktop.bat --no-stereo`; that adds Unity's documented `-no-stereo-rendering` flag and is optional.

`launch-desktop.bat --flat` is a separate fallback: it asks Unity to stop XR and tries to move the active Unity camera, with simple hand markers. In this fallback, hold **right mouse** to look; `1` is body mode, `3` is hands mode, `WASD` moves the left hand, `IJKL` moves the right, `Q/E` moves the left hand down/up, `Z/X` moves the right hand down/up, and `0` resets both. This fallback does **not** emulate OpenXR input or bypass a game-specific VR gate; prefer the native simulator. Neither mode restores Alta's original gameplay or guarantees passage through a server/login loading screen. No Windows Reave build was available here to verify that final game behavior.

## 4. Community-only traffic and developer Discord logs

The latest supplied relay output accepted the client as `#1` in `lobby`; the desktop log showed puppetxr initialize Oculus/OpenXR (Quest 2, session state 5). The screenshot's `AN ERROR HAS OCCURED AND BEEN SENT TO THE DEVELOPER` screen is separate and is not a response from this relay. Its trace ID `-826143806_639385065486252530_0` is not proof that a report reached Alta or Discord. The supplied managed DLL does not expose the original login/matchmaking implementation. The log also showed `Set Unity audio input/output - FAILED` and `www.facebook.com` curl failures; neither is proven to be the cause of the generic game screen. The mod now captures matching current-session log lines and trace IDs, but it cannot fix or bypass an unknown original game service. If the screen persists, the complete MelonLoader and Unity `Player.log` from that run (with tokens redacted) are needed to identify a cause.

The updated client is **v1.4.0**. Normal VR does **not** change Windows Firewall and does **not** require admin privileges. The mod disables Unity analytics/crash-capture APIs where available (`community_only: true`); this does not block arbitrary native packets, Meta/OVRPlugin traffic, or unknown Alta endpoints and does not redirect original login. The optional developer desktop launcher now leaves Windows Firewall unchanged by default; previously installed rules remain. Only explicit developer actions `--setup-firewall` or `--community-only` install/verify persistent outbound Internet rules for `Reave.exe` and Unity crash handlers beside it; they may request UAC and are never a VR requirement. `--remove-firewall` removes only our rules; `--allow-internet` explicitly removes them before desktop launch. Steam, Windows services, and other executables are not targeted. The simulator download is from GitHub, not Alta.

To route logs to your Discord bot:

1. Install the bot dependency: `python -m pip install -r discord_bot/requirements.txt`. On Windows, `discord_bot/start-bot.bat` checks GitHub for bot-file updates before installing missing/changed dependencies and starting; if launching `bot.py` directly, use `py -3 -m pip install "discord.py>=2.4,<3"` (or `python -m pip` if `py` is unavailable). On Android/Termux, run `sh discord_bot/start-termux.sh` after cloning; it creates a virtual environment and prompts privately for the token. The updater only downloads bot files, preserves `.env` and SQLite data, and starts the local copy if GitHub is offline. See [Discord bot setup](discord_bot/README.md) for flags, leveling, moderation and Termux instructions.
2. Start the bot with `DISCORD_TOKEN` (and optionally `REAVE_DISCORD_GUILD_ID` if it is in multiple servers): `python discord_bot/bot.py`. Keep it running. The event receiver starts by default on `http://127.0.0.1:8787/events`; **when the bot and relay are on the same PC, no `REAVE_EVENTS_TOKEN` is needed**. The receiver rejects non-loopback senders unless a token is configured.
3. Enable **Message Content Intent** and **Server Members Intent** in the Discord Developer Portal for prefix commands, conduct filtering and administrator alerts, then run `!setupupdate` (available once the bot is online) or `/setupupdate` in your existing Discord server; use `/make` for a new one. It creates `🧾 LOGS` and developer-only channels for game logs, relay logs, joins/leaves, online status, errors, outbound notices and bot logs. It is safe to rerun and does not alter existing public/staff channels. The bot queues up to 100 events and the latest online snapshot while channels are missing; rerunning setup flushes them. `http://127.0.0.1:8787/health` reports readiness and missing channels.
4. Start the updated relay; it forwards joins, online status and sanitized client diagnostics to the bot. Players do **not** configure an event URL or Discord token: their existing relay connection carries diagnostics. If you configure `REAVE_EVENTS_TOKEN` on the bot (required when its receiver binds outside loopback), set the same token on the relay; if the bot and relay are on different machines, also set the relay's `REAVE_EVENTS_URL` to the bot's reachable URL and bind the bot behind HTTPS or a trusted VPN. The game never needs the Discord bot token.

The relay emits joins/leaves, errors, startup/shutdown and an online snapshot every 60 seconds; `--online-interval 0` disables periodic snapshots. Normal VR clients read current-session `MelonLoader/Latest.log`, Unity `Player.log` and common Unity output paths, and send bounded, sanitized diagnostics through the relay. v1.3.1 filters informational OpenXR extension/texture chatter and deduplicates known telemetry retries; curl/telemetry and optional MelonLoader RemoteAPI failures are warnings, not game errors. Genuine errors and trace IDs are forwarded separately. The optional developer desktop launcher forwards new lines from the same locations and optional `--log-file PATH` files. Logs are sanitized for tokens, credentials, public IPs and Windows usernames before posting; Discord's `@everyone`/`@here` mentions are neutralized. If the bot is offline, the relay warns in its console; game/relay operation continues. See [Discord bot setup](discord_bot/README.md) for commands, permissions and examples.

## Build and test

The prebuilt `client/ReaveCommunity.Client.dll` is included; no build is required to install it. To rebuild from source, use a .NET SDK with .NET Standard 2.0 support:

```bash
dotnet build client/ReaveCommunity.Client.csproj -c Release
```

If you have the real loader DLL, you can build against it explicitly:

```bash
dotnet build client/ReaveCommunity.Client.csproj -c Release -p:MelonLoaderDll=/path/to/MelonLoader.dll
```

The fallback `client/BuildStubs` contains compile-time API stubs only; it is not copied to the output and must never be installed. The client targets .NET Standard 2.0 and has no third-party runtime dependency beyond MelonLoader. The prebuilt DLL was compiled against the .NET Standard 2.0 reference API and MelonLoader's public signatures; it references only `netstandard` and `MelonLoader`.

Run the server/protocol tests:

```bash
python -m unittest discover -s tests -v
```

The optional compiled-client integration test also runs if `REAVE_TEST_CLIENT=1`, `REAVE_DOTNET_ROOT`, and `REAVE_MELONLOADER_DLL` are configured; it requires Python.NET and a .NET runtime compatible with the client. The default test command does not require these. Discord setup tests run when `discord.py` is installed; no Discord token or live server is needed. The launcher tests use a synthetic ZIP and do not download anything; `python client/desktop_launcher.py --game /path/to/Reave.exe --dry-run` shows what would be launched without starting Windows Reave or changing firewall rules.

## What is still needed to restore original gameplay

The supplied DLL has no original network, matchmaking, authentication, or raid-server classes. To diagnose and fix the generic original game-entry screen, provide the complete current-session `MelonLoader/Latest.log` and Unity `Player.log` (game root or `%USERPROFILE%\AppData\LocalLow\Alta\Reave\Player.log`), plus the current trace ID. To implement a native endpoint redirect or a faithful replacement server, please provide the actual game build artifacts, especially:

- `GameAssembly.dll` (native IL2CPP game code),
- `Reave_Data/il2cpp_data/Metadata/global-metadata.dat`,
- the generated `MelonLoader/Il2CppAssemblies/` directory, especially any networking/Alta assemblies, and
- any original dedicated-server files or logs showing the real protocol/endpoints, with credentials and tokens redacted.

Do not upload account credentials or private tokens. The [wire protocol for this community relay](PROTOCOL.md) is documented separately. This project is not affiliated with Alta.
