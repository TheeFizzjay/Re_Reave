"""Persistent, dependency-free Discord community state and leveling helpers."""

import math
import os
import random
import re
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone
from pathlib import Path


DEFAULT_SETTINGS = {
    "levels_enabled": True,
    "level_announcements": True,
    "level_channel": None,
    "xp_min": 15,
    "xp_max": 25,
    "xp_cooldown": 60,
    "modlog_channel": None,
    "automod_enabled": False,
    "conduct_enabled": True,
    "profanity_enabled": True,
    "bullying_enabled": True,
    "spam_limit": 5,
    "spam_seconds": 8,
    "mention_limit": 5,
    "block_invites": False,
    "automod_timeout": 0,
}

_BOOL_KEYS = {"levels_enabled", "level_announcements", "automod_enabled", "conduct_enabled", "profanity_enabled", "bullying_enabled", "block_invites"}
_CHANNEL_KEYS = {"level_channel", "modlog_channel"}
_RANGES = {"xp_min": (1, 100), "xp_max": (1, 100), "xp_cooldown": (0, 3600),
           "spam_limit": (0, 20), "spam_seconds": (2, 60), "mention_limit": (0, 20),
           "automod_timeout": (0, 60)}
_INVITE = re.compile(r"(?i)(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite)/[a-z0-9-]+")


def default_database():
    return os.environ.get("REAVE_BOT_DB") or str(Path(__file__).resolve().parent / "data" / "community.sqlite3")


def snowflake(value):
    text = str(value) if value is not None else ""
    if not re.fullmatch(r"[0-9]{1,20}", text) or int(text) <= 0:
        raise ValueError("Invalid Discord ID.")
    return text


def xp_for_level(level):
    level = max(1, int(level))
    return 50 * (level - 1) * level


def level_for_xp(xp):
    xp = max(0, int(xp))
    return (5 + math.isqrt(25 + 2 * xp)) // 10


def progress(xp):
    xp = max(0, int(xp))
    level = level_for_xp(xp)
    current = xp_for_level(level)
    following = xp_for_level(level + 1)
    return {"level": level, "xp": xp, "current": xp - current, "needed": following - current,
            "remaining": following - xp, "percent": min(100, int((xp - current) * 100 / (following - current)))}


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _setting(key, value):
    if key not in DEFAULT_SETTINGS:
        raise ValueError("Unknown setting.")
    if key in _BOOL_KEYS:
        if not isinstance(value, bool):
            raise ValueError(f"{key} must be true or false.")
        return int(value)
    if key in _CHANNEL_KEYS:
        if value is None:
            return None
        return snowflake(value)
    if isinstance(value, bool) or not isinstance(value, int) or not _RANGES[key][0] <= value <= _RANGES[key][1]:
        raise ValueError(f"{key} must be {_RANGES[key][0]}–{_RANGES[key][1]}.")
    return value


def _decode(key, value):
    if key in _BOOL_KEYS:
        return bool(int(value))
    if key in _RANGES:
        return int(value)
    return value


class CommunityStore:
    def __init__(self, path=None):
        self.path = str(path if path is not None else default_database())
        if self.path != ":memory:":
            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            self.path = str(Path(self.path).expanduser())
        self.lock = threading.RLock()
        self.connection = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA busy_timeout=10000")
        self.connection.execute("PRAGMA journal_mode=WAL" if self.path != ":memory:" else "PRAGMA journal_mode=MEMORY")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS settings (
                guild_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT, PRIMARY KEY(guild_id, key));
            CREATE TABLE IF NOT EXISTS levels (
                guild_id TEXT NOT NULL, user_id TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
                xp INTEGER NOT NULL DEFAULT 0, last_xp_at REAL NOT NULL DEFAULT 0,
                PRIMARY KEY(guild_id, user_id));
            CREATE INDEX IF NOT EXISTS levels_ranking ON levels(guild_id, xp DESC, user_id);
            CREATE TABLE IF NOT EXISTS level_roles (
                guild_id TEXT NOT NULL, level INTEGER NOT NULL, role_id TEXT NOT NULL,
                PRIMARY KEY(guild_id, level));
            CREATE TABLE IF NOT EXISTS preset_level_roles (
                guild_id TEXT NOT NULL, level INTEGER NOT NULL, role_id TEXT NOT NULL,
                PRIMARY KEY(guild_id, level));
            CREATE TABLE IF NOT EXISTS mod_cases (
                guild_id TEXT NOT NULL, case_id INTEGER NOT NULL, target_id TEXT NOT NULL,
                moderator_id TEXT NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL,
                created_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
                target_name TEXT NOT NULL DEFAULT '', moderator_name TEXT NOT NULL DEFAULT '',
                PRIMARY KEY(guild_id, case_id));
            CREATE INDEX IF NOT EXISTS mod_cases_target ON mod_cases(guild_id, target_id, active, case_id);
            CREATE TABLE IF NOT EXISTS automod_cases (
                guild_id TEXT NOT NULL, case_id INTEGER NOT NULL, target_id TEXT NOT NULL,
                target_name TEXT NOT NULL DEFAULT '', message_id TEXT, channel_id TEXT,
                message TEXT NOT NULL DEFAULT '', severity TEXT NOT NULL, rule TEXT NOT NULL,
                minutes INTEGER NOT NULL, indefinite INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending', timeout_applied INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL, expires_at REAL, reviewed_by TEXT, reviewed_name TEXT NOT NULL DEFAULT '',
                reviewed_at REAL, last_error TEXT NOT NULL DEFAULT '',
                PRIMARY KEY(guild_id, case_id));
            CREATE INDEX IF NOT EXISTS automod_cases_target ON automod_cases(guild_id, target_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS automod_cases_message ON automod_cases(guild_id, message_id);
        """)
        self.connection.commit()

    def close(self):
        with self.lock:
            self.connection.close()

    def settings(self, guild_id):
        guild_id = snowflake(guild_id)
        with self.lock:
            rows = self.connection.execute("SELECT key, value FROM settings WHERE guild_id = ?", (guild_id,)).fetchall()
        values = dict(DEFAULT_SETTINGS)
        for row in rows:
            if row["key"] in DEFAULT_SETTINGS:
                values[row["key"]] = _decode(row["key"], row["value"])
        return values

    def update_settings(self, guild_id, **updates):
        guild_id = snowflake(guild_id)
        values = self.settings(guild_id)
        encoded = {}
        for key, value in updates.items():
            if key not in DEFAULT_SETTINGS:
                raise ValueError("Unknown setting.")
            encoded[key] = _setting(key, value)
            values[key] = _decode(key, encoded[key])
        if values["xp_min"] > values["xp_max"]:
            raise ValueError("Minimum XP cannot be greater than maximum XP.")
        with self.lock, self.connection:
            for key, value in encoded.items():
                self.connection.execute("INSERT INTO settings(guild_id, key, value) VALUES(?, ?, ?) "
                                        "ON CONFLICT(guild_id, key) DO UPDATE SET value=excluded.value",
                                        (guild_id, key, value))
        return values

    def award_xp(self, guild_id, user_id, name="", *, now=None, rng=None):
        guild_id, user_id = snowflake(guild_id), snowflake(user_id)
        config = self.settings(guild_id)
        if not config["levels_enabled"]:
            return None
        now = time.time() if now is None else float(now)
        with self.lock, self.connection:
            row = self.connection.execute("SELECT xp, last_xp_at FROM levels WHERE guild_id=? AND user_id=?",
                                          (guild_id, user_id)).fetchone()
            xp = int(row["xp"]) if row else 0
            last = float(row["last_xp_at"]) if row else 0
            if row and now - last < config["xp_cooldown"]:
                return None
            amount = (rng if rng is not None else random).randint(config["xp_min"], config["xp_max"])
            new_xp = min(2_000_000_000, xp + amount)
            self.connection.execute("INSERT INTO levels(guild_id, user_id, name, xp, last_xp_at) VALUES(?, ?, ?, ?, ?) "
                                    "ON CONFLICT(guild_id, user_id) DO UPDATE SET name=excluded.name, xp=excluded.xp, last_xp_at=excluded.last_xp_at",
                                    (guild_id, user_id, str(name)[:80], new_xp, now))
        old_level, level = level_for_xp(xp), level_for_xp(new_xp)
        return {"xp": new_xp, "gained": new_xp - xp, "level": level, "old_level": old_level,
                "leveled": level > old_level}

    def rank(self, guild_id, user_id):
        guild_id, user_id = snowflake(guild_id), snowflake(user_id)
        with self.lock:
            row = self.connection.execute("SELECT user_id, name, xp FROM levels WHERE guild_id=? AND user_id=?",
                                          (guild_id, user_id)).fetchone()
            xp = int(row["xp"]) if row else 0
            higher = self.connection.execute("SELECT COUNT(*) FROM levels WHERE guild_id=? AND xp > ?",
                                             (guild_id, xp)).fetchone()[0]
        value = progress(xp)
        value.update({"user_id": user_id, "name": row["name"] if row else "", "rank": higher + 1 if row else None})
        return value

    def leaderboard(self, guild_id, limit=10):
        guild_id = snowflake(guild_id)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 25:
            raise ValueError("Leaderboard limit must be 1–25.")
        with self.lock:
            rows = self.connection.execute("SELECT user_id, name, xp FROM levels WHERE guild_id=? AND xp > 0 "
                                           "ORDER BY xp DESC, user_id ASC LIMIT ?", (guild_id, limit)).fetchall()
        return [{"user_id": row["user_id"], "name": row["name"], **progress(row["xp"])} for row in rows]

    def level_members(self, guild_id):
        guild_id = snowflake(guild_id)
        with self.lock:
            rows = self.connection.execute("SELECT user_id FROM levels WHERE guild_id=? ORDER BY xp DESC, user_id", (guild_id,)).fetchall()
        return [row["user_id"] for row in rows]

    def reset_xp(self, guild_id, user_id):
        guild_id, user_id = snowflake(guild_id), snowflake(user_id)
        with self.lock, self.connection:
            self.connection.execute("DELETE FROM levels WHERE guild_id=? AND user_id=?", (guild_id, user_id))

    def set_level_role(self, guild_id, level, role_id, *, preset=False):
        guild_id, role_id = snowflake(guild_id), snowflake(role_id)
        if isinstance(level, bool) or not isinstance(level, int) or not 1 <= level <= 1000:
            raise ValueError("Level must be 1–1000.")
        with self.lock, self.connection:
            self.connection.execute("INSERT INTO level_roles(guild_id, level, role_id) VALUES(?, ?, ?) "
                                    "ON CONFLICT(guild_id, level) DO UPDATE SET role_id=excluded.role_id",
                                    (guild_id, level, role_id))
            if preset:
                self.connection.execute("INSERT INTO preset_level_roles(guild_id, level, role_id) VALUES(?, ?, ?) "
                                        "ON CONFLICT(guild_id, level) DO UPDATE SET role_id=excluded.role_id",
                                        (guild_id, level, role_id))
            else:
                self.connection.execute("DELETE FROM preset_level_roles WHERE guild_id=? AND level=?", (guild_id, level))

    def remove_level_role(self, guild_id, level):
        guild_id = snowflake(guild_id)
        if isinstance(level, bool) or not isinstance(level, int) or not 1 <= level <= 1000:
            raise ValueError("Level must be 1–1000.")
        with self.lock, self.connection:
            result = self.connection.execute("DELETE FROM level_roles WHERE guild_id=? AND level=?", (guild_id, level))
            self.connection.execute("DELETE FROM preset_level_roles WHERE guild_id=? AND level=?", (guild_id, level))
            return result.rowcount > 0

    def preset_level_roles(self, guild_id):
        guild_id = snowflake(guild_id)
        with self.lock:
            rows = self.connection.execute("SELECT level, role_id FROM preset_level_roles WHERE guild_id=? ORDER BY level", (guild_id,)).fetchall()
        return [(row["level"], row["role_id"]) for row in rows]

    def level_roles(self, guild_id):
        guild_id = snowflake(guild_id)
        with self.lock:
            rows = self.connection.execute("SELECT level, role_id FROM level_roles WHERE guild_id=? ORDER BY level", (guild_id,)).fetchall()
        return [(row["level"], row["role_id"]) for row in rows]

    def clear_level_roles(self, guild_id):
        """Forget legacy reward mappings without deleting Discord roles or member assignments."""
        guild_id = snowflake(guild_id)
        with self.lock, self.connection:
            rewards = self.connection.execute("DELETE FROM level_roles WHERE guild_id=?", (guild_id,)).rowcount
            self.connection.execute("DELETE FROM preset_level_roles WHERE guild_id=?", (guild_id,))
        return rewards

    def save_automod_case(self, guild_id, case_id, target_id, *, target_name="", message_id=None, channel_id=None,
                          message="", severity, rule, minutes, indefinite=False, timeout_applied=False,
                          created_at=None, expires_at=None, last_error=""):
        guild_id, target_id = snowflake(guild_id), snowflake(target_id)
        if isinstance(case_id, bool) or not isinstance(case_id, int) or case_id < 1:
            raise ValueError("Invalid automod case ID.")
        if severity not in {"mild", "severe"} or rule not in {"test", "profanity", "bullying", "harassment"}:
            raise ValueError("Invalid automod severity or rule.")
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 1:
            raise ValueError("Invalid automod timeout.")
        message_id = snowflake(message_id) if message_id is not None else None
        channel_id = snowflake(channel_id) if channel_id is not None else None
        created_at = time.time() if created_at is None else float(created_at)
        with self.lock, self.connection:
            self.connection.execute("INSERT INTO automod_cases(guild_id, case_id, target_id, target_name, message_id, channel_id, message, severity, rule, minutes, indefinite, timeout_applied, created_at, expires_at, last_error) "
                                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                    (guild_id, case_id, target_id, str(target_name)[:80], message_id, channel_id, str(message)[:2000], severity, rule,
                                     minutes, int(indefinite), int(timeout_applied), created_at, expires_at, str(last_error)[:500]))
        return self.automod_case(guild_id, case_id)

    def automod_case(self, guild_id, case_id):
        guild_id = snowflake(guild_id)
        with self.lock:
            row = self.connection.execute("SELECT * FROM automod_cases WHERE guild_id=? AND case_id=?", (guild_id, int(case_id))).fetchone()
        return dict(row) if row else None

    def automod_case_for_message(self, guild_id, message_id):
        guild_id = snowflake(guild_id)
        if message_id is None:
            return None
        message_id = snowflake(message_id)
        with self.lock:
            row = self.connection.execute("SELECT * FROM automod_cases WHERE guild_id=? AND message_id=? ORDER BY case_id DESC LIMIT 1", (guild_id, message_id)).fetchone()
        return dict(row) if row else None

    def automod_cases(self, guild_id=None, *, active_only=False):
        query = "SELECT * FROM automod_cases"
        args = []
        conditions = []
        if guild_id is not None:
            conditions.append("guild_id=?")
            args.append(snowflake(guild_id))
        if active_only:
            conditions.append("status IN ('pending','kept')")
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY created_at DESC, case_id DESC"
        with self.lock:
            rows = self.connection.execute(query, args).fetchall()
        return [dict(row) for row in rows]

    def recent_conduct_cases(self, guild_id, target_id, since):
        guild_id, target_id = snowflake(guild_id), snowflake(target_id)
        with self.lock:
            rows = self.connection.execute("SELECT * FROM automod_cases WHERE guild_id=? AND target_id=? AND created_at>=? "
                                           "AND severity='mild' AND rule IN ('profanity','bullying','harassment') ORDER BY created_at DESC",
                                           (guild_id, target_id, float(since))).fetchall()
        return [dict(row) for row in rows]

    def update_automod_case(self, guild_id, case_id, **updates):
        guild_id = snowflake(guild_id)
        allowed = {"status", "timeout_applied", "expires_at", "reviewed_by", "reviewed_name", "reviewed_at", "last_error"}
        if not updates or set(updates) - allowed:
            raise ValueError("Invalid automod case update.")
        values = dict(updates)
        if "status" in values and values["status"] not in {"pending", "kept", "released", "banned"}:
            raise ValueError("Invalid automod case status.")
        if "reviewed_by" in values and values["reviewed_by"] is not None:
            values["reviewed_by"] = snowflake(values["reviewed_by"])
        if "timeout_applied" in values:
            values["timeout_applied"] = int(bool(values["timeout_applied"]))
        if "reviewed_name" in values:
            values["reviewed_name"] = str(values["reviewed_name"])[:80]
        if "last_error" in values:
            values["last_error"] = str(values["last_error"])[:500]
        assignments = ", ".join(f"{key}=?" for key in values)
        with self.lock, self.connection:
            self.connection.execute(f"UPDATE automod_cases SET {assignments} WHERE guild_id=? AND case_id=?",
                                    (*values.values(), guild_id, int(case_id)))
        return self.automod_case(guild_id, case_id)

    def add_case(self, guild_id, target_id, moderator_id, action, reason, *, target_name="", moderator_name="", now=None):
        guild_id, target_id, moderator_id = snowflake(guild_id), snowflake(target_id), snowflake(moderator_id)
        action = str(action)[:32]
        if not action:
            raise ValueError("Action is required.")
        reason = str(reason or "No reason provided.")[:500]
        timestamp = now if now is not None else utcnow()
        with self.lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            case_id = self.connection.execute("SELECT COALESCE(MAX(case_id), 0) + 1 FROM mod_cases WHERE guild_id=?",
                                              (guild_id,)).fetchone()[0]
            self.connection.execute("INSERT INTO mod_cases(guild_id, case_id, target_id, moderator_id, action, reason, created_at, target_name, moderator_name) "
                                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                    (guild_id, case_id, target_id, moderator_id, action, reason, timestamp, str(target_name)[:80], str(moderator_name)[:80]))
        return case_id

    def warnings(self, guild_id, user_id, include_cleared=False):
        guild_id, user_id = snowflake(guild_id), snowflake(user_id)
        query = "SELECT * FROM mod_cases WHERE guild_id=? AND target_id=? AND action='warn'"
        if not include_cleared:
            query += " AND active=1"
        with self.lock:
            rows = self.connection.execute(query + " ORDER BY case_id DESC LIMIT 25", (guild_id, user_id)).fetchall()
        return [dict(row) for row in rows]

    def clear_warnings(self, guild_id, user_id):
        guild_id, user_id = snowflake(guild_id), snowflake(user_id)
        with self.lock, self.connection:
            result = self.connection.execute("UPDATE mod_cases SET active=0 WHERE guild_id=? AND target_id=? AND action='warn' AND active=1",
                                             (guild_id, user_id))
            return result.rowcount

    def history(self, guild_id, target_id=None, limit=10):
        guild_id = snowflake(guild_id)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 25:
            raise ValueError("History limit must be 1–25.")
        query = "SELECT * FROM mod_cases WHERE guild_id=?"
        args = [guild_id]
        if target_id is not None:
            query += " AND target_id=?"
            args.append(snowflake(target_id))
        with self.lock:
            rows = self.connection.execute(query + " ORDER BY case_id DESC LIMIT ?", (*args, limit)).fetchall()
        return [dict(row) for row in rows]


class SpamGuard:
    """Bounded, process-local burst tracking; moderation cases are persisted separately."""
    def __init__(self, maximum=5000):
        self.maximum = maximum
        self.messages = OrderedDict()
        self.actions = {}

    def evaluate(self, guild_id, user_id, content, *, mentions=0, now=None, config=None):
        config = config or DEFAULT_SETTINGS
        if not config.get("automod_enabled"):
            return None
        now = time.time() if now is None else float(now)
        key = (str(guild_id), str(user_id))
        limit = config.get("spam_limit", 0)
        if limit:
            if key not in self.messages:
                if len(self.messages) >= self.maximum:
                    self.messages.popitem(last=False)
                self.messages[key] = deque(maxlen=50)
            self.messages.move_to_end(key)
            window = self.messages[key]
            window.append(now)
            while window and now - window[0] > config.get("spam_seconds", 8):
                window.popleft()
            if len(window) >= limit:
                return "Message spam detected."
        if config.get("block_invites") and _INVITE.search(str(content or "")):
            return "Discord invite links are disabled."
        mention_limit = config.get("mention_limit", 0)
        if mention_limit and mentions >= mention_limit:
            return "Too many mentions in one message."
        return None

    def should_act(self, guild_id, user_id, now=None):
        now = time.time() if now is None else float(now)
        key = (str(guild_id), str(user_id))
        if now - self.actions.get(key, -1000000) < 30:
            return False
        self.actions[key] = now
        if len(self.actions) > self.maximum:
            self.actions = {key: stamp for key, stamp in self.actions.items() if now - stamp < 60}
        return True
