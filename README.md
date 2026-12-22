# Reave Community: headless server + client mod

This repository contains three matching pieces:

| Piece | What it does | Where |
| --- | --- | --- |
| **Headless server** | Accepts TCP connections, rooms, shared-token handshakes and player camera positions; no GUI, Unity, or game files required | `server/reave_server.py` |
| **Client mod** | MelonLoader IL2CPP mod that connects to that server, relays the local camera, and shows simple markers for peers; optional headset-free desktop controls | `client/ReaveCommunity.Client.dll` (prebuilt), `client/` (source) |
| **Discord bot** | Preserves your Revival setup bot and adds `!setupupdate` / `/setupupdate` plus developer-only joins, online status, game/relay logs and errors | `discord_bot/bot.py` |

**Important:** this is a working community relay/peer overlay, **not a restoration of Alta's original game server**. It does not implement or bypass the original login, matchmaking, raid simulation, combat, AI, loot, inventory persistence, or account services. The supplied `Assembly-CSharp.dll` is an IL2CPP interop wrapper: it contains UI/helpers, not the original networking implementation. The client is compiled and tested against the included server; no Windows Reave executable or headset was available here, so Unity camera/marker integration and the headset-free launch have not been verified in-game.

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

`--token` is also supported. The token is not sent in plaintext; the handshake uses HMAC-SHA256 with a fresh nonce. The connection itself is **not encrypted**: use trusted friends, a VPN/tunnel, or a private network for sensitive use. Names and positions are not private. No accounts or data are persisted.

### LAN and port forwarding

- **Same PC:** client host `127.0.0.1`.
- **Same LAN:** client host is the server PC's LAN IPv4 address (for example `192.168.1.50`). Keep the server bound to `0.0.0.0` and allow inbound **TCP 7777** in the host firewall.
- **Internet:** forward **TCP 7777** on the router to the server PC's LAN address, allow it in the firewall, and give friends your public IP or DDNS hostname. Forward TCP, not UDP. This is the community relay's port, not a claim about Alta's original port.
- If your ISP uses CGNAT or your router cannot forward, use a VPN/tunnel or a VPS; the mod cannot bypass that. Do not expose an unprotected server publicly; configure a token and keep the player limit reasonable.

## 2. Install the client mod

1. Use **MelonLoader 0.7.x for Unity IL2CPP** on a Windows PCVR installation of Reave (not a Quest standalone APK). Install it with the [official MelonLoader project](https://github.com/LavaGang/MelonLoader), then launch the game once so it generates its interop assemblies. Do not install BepInEx and MelonLoader together.
2. Copy **only** `client/ReaveCommunity.Client.dll` to `<Reave game folder>/Mods/`. Do **not** replace the game's `Assembly-CSharp.dll` or copy the build-stub DLL. The client uses Unity reflection; it does not require your supplied interop DLL to be overwritten.
3. For a physical headset, launch Reave normally. For **no headset**, use the desktop launcher below. The client creates `<Reave game folder>/UserData/ReaveCommunity/config.json` on first launch. The launcher tries to address the OpenXR hardware/compositor failure; it cannot bypass Alta's login or a game-specific loading gate.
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
  "community_only": true
}
```

Change `host` to the server PC's LAN/public address, choose a unique `name`, and use the same `room` and `token` as your friends. `REAVE_HOST`, `REAVE_PORT`, `REAVE_ROOM`, `REAVE_NAME`, `REAVE_TOKEN`, `REAVE_DESKTOP`, `REAVE_COMMUNITY_ONLY`, and `REAVE_CLIENT_CONFIG` environment variables can override the corresponding config values/path. The config is read at startup; restart after editing.

The client reconnects automatically. It shows a colored sphere at each peer's camera position when Unity APIs are available; it does not spawn original player avatars. The optional HUD uses Unity IMGUI and may be unavailable if that module is stripped. Connection status, joins/leaves, and errors are always written to the MelonLoader log. `scene_isolation` hides markers from different Unity scene names; set it to `false` if you want to see all peers in the room regardless of scene.

## 3. Optional developer desktop test environment (Windows)

This is only a headset-free test environment for developers. **VR players launch the main `Reave.exe` normally**; they do not need the desktop launcher or simulator to play.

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

Your latest log confirms the community relay accepted the client as `#3` and puppetxr initialized Oculus/OpenXR successfully. The screenshot's `AN ERROR HAS OCCURED AND BEEN SENT TO THE DEVELOPER` screen is separate: it is not a response from this relay, and the supplied `Assembly-CSharp.dll` contains no Alta login/matchmaking endpoint implementation. The original game may still show that screen; the community relay does not replace the original login. The screenshot's trace ID is not proof that a report reached Alta.

The updated client is v1.2.0. The optional desktop test launcher defaults to **community-only**: it installs persistent Windows Firewall rules for `Reave.exe` and any Unity crash-handler executable beside it, blocking outbound Internet while allowing loopback/LAN. It does not modify game assemblies or the system-wide OpenXR runtime. It blocks native outbound traffic; it does not mirror arbitrary packets or redirect unknown Alta endpoints. The first run may prompt for Administrator/UAC; if the rules cannot be installed and verified, the launcher refuses to start Reave rather than silently allowing Alta traffic. The rules remain after exit, so direct VR launches of the same executable are also covered. For VR players, an administrator can run `launch-desktop.bat --setup-firewall` once from the game folder (or `py -3 client/desktop_launcher.py --game "C:\path\to\Reave.exe" --setup-firewall` from the repository); this only installs/verifies the rules and does not start Reave or download puppetxr. Players then launch `Reave.exe` normally in VR. `launch-desktop.bat --remove-firewall` removes only our rules, and `--allow-internet` explicitly removes them before launching. Steam, Windows services, and other executables are not blocked. The optional puppetxr download still comes from GitHub, not Alta. The mod also disables Unity analytics/crash-capture APIs where available (`community_only: true`).

To route logs to your Discord bot:

1. Install the bot dependency: `python -m pip install -r discord_bot/requirements.txt`.
2. Set `DISCORD_TOKEN`, `REAVE_EVENTS_TOKEN` (a separate long random secret), and optionally `REAVE_DISCORD_GUILD_ID` in the bot process. Start `python discord_bot/bot.py`; keep it running.
3. Enable **Message Content Intent** in the Discord Developer Portal for the prefix command, then run `!setupupdate` (available once the bot is online) or `/setupupdate` in your existing Discord server; use `/make` for a new one. It creates `🧾 LOGS` and developer-only channels for game logs, relay logs, joins/leaves, online status, errors, outbound notices and bot logs. It is safe to rerun and does not alter existing public/staff channels.
4. Set the same `REAVE_EVENTS_TOKEN` in the relay and launcher environment. The default receiver is `http://127.0.0.1:8787/events`; it is disabled if the token is unset. The game never needs your Discord bot token.

The relay emits joins/leaves, errors, startup/shutdown and an online snapshot every 60 seconds; `--online-interval 0` disables periodic snapshots. The launcher forwards new lines from `MelonLoader/Latest.log`, Unity `Player.log`, and optional `--log-file PATH` files. Logs are sanitized for tokens, credentials, public IPs and Windows usernames before posting; Discord's `@everyone`/`@here` mentions are neutralized. The bot receiver is loopback-only by default; use HTTPS or a trusted VPN for remote senders. See [Discord bot setup](discord_bot/README.md) for commands, permissions and examples.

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

The supplied DLL has no network, matchmaking, authentication, or raid-server classes. To implement a native endpoint redirect or a faithful replacement server, please provide the actual game build artifacts, especially:

- `GameAssembly.dll` (native IL2CPP game code),
- `Reave_Data/il2cpp_data/Metadata/global-metadata.dat`,
- the generated `MelonLoader/Il2CppAssemblies/` directory, especially any networking/Alta assemblies, and
- any original dedicated-server files or logs showing the real protocol/endpoints, with credentials and tokens redacted.

Do not upload account credentials or private tokens. The [wire protocol for this community relay](PROTOCOL.md) is documented separately. This project is not affiliated with Alta.
