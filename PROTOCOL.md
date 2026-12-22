# Reave Community protocol v1

This is a new community protocol. It is **not** the original Reave/Alta network protocol and does not replace the original login, matchmaking, raid simulation, loot, combat, enemies, or persistence.

## Transport

- TCP, default port `7777`; UTF-8, one JSON object per line, `\n` terminated.
- Maximum frame size: 4096 bytes including newline. No binary or UDP transport is used by this mod.
- The server sends `hello` immediately. The client must send `join` within 10 seconds.
- The server sends `ping` after 10 seconds without a server ping; clients should respond `pong`. The server disconnects after 30 seconds without any client traffic by default. The client also sends a `ping` every 8 seconds.
- Positions are rate-limited to 30 per second per client. The client defaults to 10 per second.
- All positions are Unity world-space camera positions and quaternions. The server relays them within a room; it does not simulate gameplay.

## Messages

Server to client, immediately after connect:

```json
{"type":"hello","protocol":1,"version":"1.0.0","nonce":"32 hexadecimal characters"}
```

Client to server:

```json
{"type":"join","protocol":1,"name":"Player","room":"lobby","version":"1.0.0"}
```

If the server has a token, add `proof`: lowercase hex HMAC-SHA256 of `reave-community-v1:<nonce>` using the UTF-8 shared token as key. The token itself is never sent. The nonce is unique per connection. This is a simple shared-secret gate, not account authentication or encryption.

Server to joining client:

```json
{"type":"welcome","id":1,"room":"lobby","max_players":16,"players":[],"events":true}
```

Server to other clients in the same room:

```json
{"type":"joined","player":{"id":1,"name":"Player"}}
```

Client to server:

```json
{"type":"pose","scene":"Dungeon","x":1,"y":2,"z":3,"qx":0,"qy":0,"qz":0,"qw":1}
```

Server to other clients in the same room:

```json
{"type":"pose","id":1,"name":"Player","scene":"Dungeon","x":1,"y":2,"z":3,"qx":0,"qy":0,"qz":0,"qw":1}
```

The server also sends `{"type":"left","id":1,"name":"Player"}` on disconnect. `ping`/`pong` use `{"type":"ping"}` and `{"type":"pong"}`. The client can send `{"type":"leave"}` before closing. Errors are `{"type":"error","reason":"bad_token"}` and the server closes the connection. Common reasons: `protocol_mismatch`, `bad_token`, `server_full`, `invalid_name`, `invalid_room`, `invalid_pose`, `rate_limit`, `message_too_large`.

Rooms are isolated on the server. The client optionally hides markers from different Unity scene names (`scene_isolation`, default `true`); it still shows their room roster count. Names are limited to 24 characters; room names are 1–32 ASCII letters, digits, underscores or dashes. No data is persisted.

## Optional client diagnostics (relay v1.1.0+, client v1.3.0+)

The welcome field `events` is an optional backward-compatible capability flag. It is `true` when the relay has Discord event forwarding enabled; older relays omit it. A joined client may send sanitized game diagnostics only when it is true:

```json
{"type":"event","event":{"type":"game_log","source":"game","level":"error","message":"[Latest.log] example error","trace_id":"-826143806_639385065486252530_0"}}
```

The inner event type is limited to `game_log`, `error`, or `outbound`; source is limited to `game` or `client`. The relay supplies the authenticated peer name, room and ID; it does not accept client-supplied joins, online snapshots, bot events or arbitrary network packets. Messages are sanitized, bounded and rate-limited to 15 per 10 seconds; excess diagnostics are dropped without disconnecting gameplay. The relay forwards them to the developer-only Discord event receiver if configured. Players do not need a Discord token, HTTP endpoint or Windows Firewall changes.
