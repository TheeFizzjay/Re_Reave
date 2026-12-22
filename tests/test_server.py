import asyncio
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from reave_server import CommunityServer, PROTOCOL, decode, encode, proof


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.server = CommunityServer(host="127.0.0.1", port=0, max_players=8)
        await self.server.start()

    async def asyncTearDown(self):
        await self.server.close()
        await asyncio.sleep(0)

    async def connect(self):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.server.port)
        hello = await self.read(reader)
        self.assertEqual(hello["type"], "hello")
        self.assertEqual(hello["protocol"], PROTOCOL)
        self.assertEqual(len(hello["nonce"]), 32)
        return reader, writer, hello

    async def read(self, reader):
        return json.loads((await asyncio.wait_for(reader.readline(), 2)).decode())

    async def send(self, writer, message):
        writer.write(encode(message))
        await writer.drain()

    async def join(self, reader, writer, hello, name, room="lobby", token=""):
        message = {"type": "join", "protocol": PROTOCOL, "name": name, "room": room}
        if token:
            message["proof"] = proof(token, hello["nonce"])
        await self.send(writer, message)
        return await self.read(reader)

    async def test_room_isolation_and_pose_relay(self):
        a, aw, ah = await self.connect()
        self.assertEqual((await self.join(a, aw, ah, "Alice"))["id"], 1)
        b, bw, bh = await self.connect()
        welcome = await self.join(b, bw, bh, "Bob")
        self.assertEqual([p["name"] for p in welcome["players"]], ["Alice"])
        self.assertEqual((await self.read(a))["type"], "joined")
        c, cw, ch = await self.connect()
        self.assertEqual((await self.join(c, cw, ch, "Carol", "other"))["players"], [])
        await self.send(aw, {"type": "pose", "scene": "Dungeon", "x": 1, "y": 2, "z": 3, "qx": 0, "qy": 0, "qz": 0, "qw": 1})
        pose = await self.read(b)
        self.assertEqual((pose["type"], pose["id"], pose["name"], pose["scene"], pose["x"]), ("pose", 1, "Alice", "Dungeon", 1))
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(c.readline(), 0.1)
        await self.send(bw, {"type": "leave"})
        self.assertEqual((await self.read(a))["type"], "left")
        for writer in (aw, bw, cw):
            writer.close()
            await writer.wait_closed()

    async def test_token_is_challenge_based(self):
        self.server.token = "secret"
        reader, writer, hello = await self.connect()
        await self.send(writer, {"type": "join", "protocol": PROTOCOL, "name": "Bad", "room": "lobby", "proof": "wrong"})
        self.assertEqual((await self.read(reader))["reason"], "bad_token")
        writer.close(); await writer.wait_closed()
        reader, writer, hello = await self.connect()
        self.assertEqual((await self.join(reader, writer, hello, "Good", token="secret"))["type"], "welcome")
        writer.close(); await writer.wait_closed()

    async def test_full_and_protocol_mismatch(self):
        self.server.max_players = 1
        a, aw, ah = await self.connect()
        self.assertEqual((await self.join(a, aw, ah, "Alice"))["type"], "welcome")
        b, bw, bh = await self.connect()
        self.assertEqual((await self.join(b, bw, bh, "Bob"))["reason"], "server_full")
        c, cw, ch = await self.connect()
        await self.send(cw, {"type": "join", "protocol": 2, "name": "Carol"})
        self.assertEqual((await self.read(c))["reason"], "protocol_mismatch")
        for writer in (aw, bw, cw):
            writer.close(); await writer.wait_closed()

    async def test_invalid_pose_and_ping(self):
        reader, writer, hello = await self.connect()
        await self.join(reader, writer, hello, "Alice")
        await self.send(writer, {"type": "ping"})
        self.assertEqual((await self.read(reader))["type"], "pong")
        await self.send(writer, {"type": "pose", "scene": "Dungeon", "x": 1, "y": "bad", "z": 3})
        self.assertEqual((await self.read(reader))["reason"], "invalid_pose")
        writer.close(); await writer.wait_closed()

    async def test_oversized_frame(self):
        reader, writer, _ = await self.connect()
        writer.write(b"x" * 5000 + b"\n")
        await writer.drain()
        self.assertEqual((await self.read(reader))["reason"], "message_too_large")
        writer.close(); await writer.wait_closed()

    def test_decode_rejects_invalid_json(self):
        for value in (b"[]", b"{bad", b'{"a":NaN}', b'{"a":1,"a":2}'):
            with self.subTest(value=value), self.assertRaises(Exception):
                decode(value)


if __name__ == "__main__":
    unittest.main()
