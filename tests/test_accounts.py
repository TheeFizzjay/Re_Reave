import asyncio
import hashlib
import hmac
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))

from accounts import AccountError, AccountStore
from reave_server import CommunityServer, PROTOCOL, encode, proof
from discord_bot.account_link import LinkError, link, normalize


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "accounts.sqlite3"
        self.store = AccountStore(str(self.path), iterations=1000)

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def test_registration_hashing_login_and_persistence(self):
        account = self.store.register("Jay", "correct horse")
        self.assertEqual(account["username"], "Jay")
        self.assertTrue(account["session"])
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT salt,password_hash FROM accounts").fetchone()
        self.assertEqual(len(row[0]), 16)
        self.assertEqual(len(row[1]), 32)
        self.assertNotIn(b"correct horse", self.path.read_bytes())
        with self.assertRaises(AccountError) as duplicate:
            self.store.register("jay", "another password")
        self.assertEqual(duplicate.exception.code, "username_taken")
        with self.assertRaises(AccountError) as wrong:
            self.store.login("jay", "wrong password")
        self.assertEqual(wrong.exception.code, "invalid_credentials")
        self.store.close()
        self.store = AccountStore(str(self.path), iterations=1000)
        self.assertEqual(self.store.login("JAY", "correct horse")["username"], "Jay")
        self.assertEqual(self.store.resume(account["session"])["id"], account["id"])
        self.store.logout(account["session"])
        with self.assertRaises(AccountError):
            self.store.resume(account["session"])

    def test_link_code_is_single_use_and_discord_is_unique(self):
        account = self.store.register("Jay", "correct horse")
        other = self.store.register("Other", "another password")
        code = self.store.link_code(account["session"])["code"]
        self.assertEqual(normalize(code), code)
        linked = self.store.link_discord(code, "123456789012345678", "Jay#1234")
        self.assertEqual(linked["discord_id"], "123456789012345678")
        with self.assertRaises(AccountError) as reused:
            self.store.link_discord(code, "123456789012345678", "Jay#1234")
        self.assertEqual(reused.exception.code, "invalid_code")
        other_code = self.store.link_code(other["session"])["code"]
        with self.assertRaises(AccountError) as duplicate:
            self.store.link_discord(other_code, "123456789012345678", "Jay#1234")
        self.assertEqual(duplicate.exception.code, "discord_already_linked")
        self.assertEqual(self.store.resume(account["session"])["discord_name"], "Jay#1234")

    def test_validation_and_expiry(self):
        for value in ("a", "has space", "name!", "x" * 25):
            with self.subTest(value=value), self.assertRaises(AccountError):
                self.store.register(value, "valid password")
        for value in ("short", "x" * 129, "bad\npassword"):
            with self.subTest(value=value), self.assertRaises(AccountError):
                self.store.register("Valid", value)
        account = self.store.register("Valid", "valid password")
        code = self.store.link_code(account["session"])["code"]
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE link_codes SET expires_at=0")
        with self.assertRaises(AccountError) as expired:
            self.store.link_discord(code, "123456789012345678")
        self.assertEqual(expired.exception.code, "invalid_code")
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE sessions SET expires_at=0")
        with self.assertRaises(AccountError):
            self.store.resume(account["session"])


class AccountWireTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = AccountStore(str(Path(self.directory.name) / "accounts.sqlite3"), iterations=1000)
        self.server = CommunityServer(host="127.0.0.1", port=0, accounts=self.store)
        await self.server.start()

    async def asyncTearDown(self):
        await self.server.close()
        self.store.close()
        self.directory.cleanup()
        await asyncio.sleep(0)

    async def connect(self):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.server.port)
        hello = await self.read(reader)
        self.assertEqual(hello["type"], "hello")
        return reader, writer, hello

    async def read(self, reader):
        return json.loads((await asyncio.wait_for(reader.readline(), 3)).decode())

    async def send(self, writer, message):
        writer.write(encode(message))
        await writer.drain()

    async def account(self, reader, writer, operation, request, **values):
        await self.send(writer, {"type": "account", "operation": operation, "request": request, **values})
        return await self.read(reader)

    async def test_optional_guest_join_then_register_and_rename(self):
        a, aw, ah = await self.connect()
        self.assertTrue(ah["accounts"])
        self.assertFalse(ah["accounts_required"])
        await self.send(aw, {"type": "join", "protocol": PROTOCOL, "name": "Guest", "room": "lobby"})
        self.assertEqual((await self.read(a))["type"], "welcome")
        b, bw, bh = await self.connect()
        await self.send(bw, {"type": "join", "protocol": PROTOCOL, "name": "Other", "room": "lobby"})
        await self.read(b); await self.read(a)
        result = await self.account(a, aw, "register", "r1", username="Jay", password="correct horse")
        self.assertTrue(result["ok"])
        self.assertNotIn("password", result["result"])
        self.assertEqual((await self.read(b))["type"], "left")
        joined = await self.read(b)
        self.assertEqual((joined["type"], joined["player"]["name"]), ("joined", "Jay"))
        await self.send(aw, {"type": "account", "operation": "logout", "request": "r2", "session": result["result"]["session"]})
        self.assertTrue((await self.read(a))["ok"])
        self.assertEqual((await self.read(b))["type"], "left")
        self.assertEqual((await self.read(b))["player"]["name"], "Guest")
        aw.close(); bw.close(); await aw.wait_closed(); await bw.wait_closed()

    async def test_required_account_and_relay_token(self):
        self.server.require_accounts = True
        self.server.token = "relay-secret"
        reader, writer, hello = await self.connect()
        result = await self.account(reader, writer, "register", "r1", username="Jay", password="correct horse")
        self.assertEqual(result["error"], "bad_token")
        result = await self.account(reader, writer, "register", "r2", username="Jay", password="correct horse", proof=proof("relay-secret", hello["nonce"]))
        self.assertTrue(result["ok"])
        await self.send(writer, {"type": "join", "protocol": PROTOCOL, "name": "Ignored", "room": "lobby", "proof": proof("relay-secret", hello["nonce"])})
        self.assertEqual((await self.read(reader))["type"], "welcome")
        self.assertEqual(self.server.peers[1].name, "Jay")
        writer.close(); await writer.wait_closed()
        reader, writer, hello = await self.connect()
        await self.send(writer, {"type": "join", "protocol": PROTOCOL, "name": "Guest", "room": "lobby", "proof": proof("relay-secret", hello["nonce"])})
        self.assertEqual((await self.read(reader))["reason"], "account_required")
        writer.close(); await writer.wait_closed()

    async def test_discord_bot_links_over_relay_and_profile_updates(self):
        reader, writer, _ = await self.connect()
        account = await self.account(reader, writer, "register", "r1", username="Jay", password="correct horse")
        code = await self.account(reader, writer, "link_code", "r2", session=account["result"]["session"])
        username = await link(code["result"]["code"], "123456789012345678", "Jay#1234", host="127.0.0.1", port=self.server.port, token="")
        self.assertEqual(username, "Jay")
        profile = await self.account(reader, writer, "profile", "r3", session=account["result"]["session"])
        self.assertEqual(profile["result"]["discord_id"], "123456789012345678")
        self.assertNotIn("session", profile["result"])
        with self.assertRaises(LinkError):
            await link(code["result"]["code"], "123456789012345678", "Jay#1234", host="127.0.0.1", port=self.server.port, token="")
        writer.close(); await writer.wait_closed()

    async def test_discord_link_token_is_challenge_based(self):
        self.server.link_token = "private-link"
        reader, writer, _ = await self.connect()
        account = await self.account(reader, writer, "register", "r1", username="Jay", password="correct horse")
        code = await self.account(reader, writer, "link_code", "r2", session=account["result"]["session"])
        with self.assertRaises(LinkError):
            await link(code["result"]["code"], "123456789012345678", "Jay", host="127.0.0.1", port=self.server.port, token="wrong")
        self.assertEqual(await link(code["result"]["code"], "123456789012345678", "Jay", host="127.0.0.1", port=self.server.port, token="private-link"), "Jay")
        writer.close(); await writer.wait_closed()


if __name__ == "__main__":
    unittest.main()
