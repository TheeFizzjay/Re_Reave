"""Persistent community accounts. Passwords are salted PBKDF2 hashes, never plaintext."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
from typing import Any

USERNAME = re.compile(r"^[A-Za-z0-9_.-]{3,24}$")
DISCORD_ID = re.compile(r"^[0-9]{17,20}$")
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
SESSION_SECONDS = 30 * 24 * 60 * 60
LINK_SECONDS = 10 * 60


class AccountError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def username(value: Any) -> str:
    if not isinstance(value, str) or not USERNAME.fullmatch(value):
        raise AccountError("invalid_username", "Use 3-24 letters, numbers, dots, underscores or dashes.")
    return value


def password(value: Any) -> str:
    if not isinstance(value, str) or not 8 <= len(value) <= 128 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise AccountError("invalid_password", "Password must be 8-128 characters without control characters.")
    return value


def token(value: Any) -> str:
    if not isinstance(value, str) or not 32 <= len(value) <= 128 or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise AccountError("invalid_session", "Your saved session is invalid. Log in again.")
    return value


def normalize_code(value: Any) -> str:
    if not isinstance(value, str):
        raise AccountError("invalid_code", "Enter the code shown in the game.")
    value = value.replace("-", "").replace(" ", "").upper()
    if len(value) != 10 or any(c not in CODE_ALPHABET for c in value):
        raise AccountError("invalid_code", "Enter the 10-character code shown in the game.")
    return value


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class AccountStore:
    def __init__(self, path: str, iterations: int = 200_000):
        self.path = os.fspath(path)
        self.iterations = iterations
        if self.path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(parent, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                username_key TEXT NOT NULL UNIQUE,
                salt BLOB NOT NULL,
                password_hash BLOB NOT NULL,
                discord_id TEXT UNIQUE,
                discord_name TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS link_codes (
                code_hash TEXT PRIMARY KEY,
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL,
                used_at INTEGER
            );
            CREATE INDEX IF NOT EXISTS sessions_account ON sessions(account_id);
            CREATE INDEX IF NOT EXISTS link_codes_account ON link_codes(account_id);
        """)
        self.db.commit()

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def register(self, name: Any, secret: Any) -> dict[str, Any]:
        name, secret = username(name), password(secret)
        salt = secrets.token_bytes(16)
        hashed = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, self.iterations)
        now = int(time.time())
        with self.lock, self.db:
            if self.db.execute("SELECT 1 FROM accounts WHERE username_key=?", (name.casefold(),)).fetchone():
                raise AccountError("username_taken", "That username is already registered.")
            try:
                cursor = self.db.execute("INSERT INTO accounts(username,username_key,salt,password_hash,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                                        (name, name.casefold(), salt, hashed, now, now))
            except sqlite3.IntegrityError:
                raise AccountError("username_taken", "That username is already registered.") from None
            account = self._account(cursor.lastrowid)
            return self._session(account)

    def login(self, name: Any, secret: Any) -> dict[str, Any]:
        name, secret = username(name), password(secret)
        with self.lock:
            row = self.db.execute("SELECT * FROM accounts WHERE username_key=?", (name.casefold(),)).fetchone()
        salt = row["salt"] if row else b"reave-community-dummy-salt"
        hashed = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, self.iterations)
        if row is None or not hmac.compare_digest(hashed, row["password_hash"]):
            raise AccountError("invalid_credentials", "Username or password is incorrect.")
        with self.lock, self.db:
            return self._session(self._account(row["id"]))

    def resume(self, value: Any) -> dict[str, Any]:
        value = token(value)
        with self.lock, self.db:
            row = self.db.execute("SELECT account_id,expires_at FROM sessions WHERE token_hash=?", (digest(value),)).fetchone()
            if row is None or row["expires_at"] <= int(time.time()):
                if row is not None:
                    self.db.execute("DELETE FROM sessions WHERE token_hash=?", (digest(value),))
                raise AccountError("invalid_session", "Your saved session expired. Log in again.")
            account = self._account(row["account_id"])
            return {**account, "session": value}

    def logout(self, value: Any) -> None:
        value = token(value)
        with self.lock, self.db:
            self.db.execute("DELETE FROM sessions WHERE token_hash=?", (digest(value),))

    def link_code(self, value: Any) -> dict[str, Any]:
        account = self.resume(value)
        raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(10))
        code = raw[:5] + "-" + raw[5:]
        expires = int(time.time()) + LINK_SECONDS
        with self.lock, self.db:
            self.db.execute("DELETE FROM link_codes WHERE account_id=?", (account["id"],))
            self.db.execute("INSERT INTO link_codes(code_hash,account_id,expires_at) VALUES(?,?,?)",
                            (digest(raw), account["id"], expires))
        return {"code": code, "expires_at": expires}

    def link_discord(self, value: Any, discord_id: Any, discord_name: Any = "") -> dict[str, Any]:
        code = normalize_code(value)
        if not isinstance(discord_id, str) or not DISCORD_ID.fullmatch(discord_id):
            raise AccountError("invalid_discord", "Discord did not provide a valid account ID.")
        if not isinstance(discord_name, str):
            discord_name = ""
        discord_name = "".join(c for c in discord_name if ord(c) >= 32 and ord(c) != 127).strip()[:64]
        with self.lock, self.db:
            row = self.db.execute("SELECT account_id,expires_at,used_at FROM link_codes WHERE code_hash=?", (digest(code),)).fetchone()
            if row is None or row["used_at"] is not None or row["expires_at"] <= int(time.time()):
                raise AccountError("invalid_code", "That link code is invalid or expired. Generate a new one in the game.")
            existing = self.db.execute("SELECT id FROM accounts WHERE discord_id=?", (discord_id,)).fetchone()
            if existing and existing["id"] != row["account_id"]:
                raise AccountError("discord_already_linked", "That Discord account is already linked to another Reave account.")
            self.db.execute("UPDATE accounts SET discord_id=?,discord_name=?,updated_at=? WHERE id=?",
                            (discord_id, discord_name, int(time.time()), row["account_id"]))
            self.db.execute("UPDATE link_codes SET used_at=? WHERE code_hash=?", (int(time.time()), digest(code)))
            return self._account(row["account_id"])

    def account(self, account_id: int) -> dict[str, Any]:
        with self.lock:
            return self._account(account_id)

    def _account(self, account_id: int) -> dict[str, Any]:
        row = self.db.execute("SELECT id,username,discord_id,discord_name,created_at FROM accounts WHERE id=?", (account_id,)).fetchone()
        if row is None:
            raise AccountError("invalid_session", "That account no longer exists.")
        return {"id": row["id"], "username": row["username"], "discord_id": row["discord_id"] or "",
                "discord_name": row["discord_name"] or "", "created_at": row["created_at"]}

    def _session(self, account: dict[str, Any]) -> dict[str, Any]:
        value = secrets.token_urlsafe(32)
        now = int(time.time())
        self.db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
        self.db.execute("DELETE FROM link_codes WHERE expires_at<=?", (now,))
        self.db.execute("INSERT INTO sessions(token_hash,account_id,expires_at) VALUES(?,?,?)",
                        (digest(value), account["id"], now + SESSION_SECONDS))
        return {**account, "session": value}
