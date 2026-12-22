"""Community relay Discord event tests; no external Discord connection."""

import asyncio
import json
import logging
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from reave_server import CommunityServer, EventLogHandler, EventSink, PROTOCOL, encode, safe_event_text


class CaptureSink:
    enabled = True

    def __init__(self):
        self.events = []

    def emit(self, event):
        self.events.append(event)

    async def start(self):
        pass

    async def close(self):
        pass


class ServerEventTests(unittest.IsolatedAsyncioTestCase):
    async def test_client_diagnostics_are_whitelisted_and_peer_bound(self):
        sink = CaptureSink()
        server = CommunityServer(host="127.0.0.1", port=0, events=sink, online_interval=0)
        await server.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
        await reader.readline()
        writer.write(encode({"type": "join", "protocol": PROTOCOL, "name": "Jay", "room": "lobby"})); await writer.drain()
        self.assertTrue(json.loads(await reader.readline())["events"])
        writer.write(encode({"type": "event", "event": {"type": "game_log", "source": "client", "level": "error", "message": "Trace ID: -826143806_639385065486252530_0 token=hidden", "trace_id": "-826143806_639385065486252530_0", "name": "spoof", "room": "wrong", "player_id": 999}})); await writer.drain()
        writer.write(encode({"type": "event", "event": {"type": "online", "online": 99}})); await writer.drain()
        writer.write(encode({"type": "event", "event": {"type": [], "message": "invalid"}})); await writer.drain()
        writer.write(encode({"type": "ping"})); await writer.drain()
        self.assertEqual(json.loads(await reader.readline())["type"], "pong")
        events = [event for event in sink.events if event["type"] == "game_log"]
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["name"], events[0]["room"], events[0]["player_id"]), ("Jay", "lobby", 1))
        self.assertEqual(events[0]["trace_id"], "-826143806_639385065486252530_0")
        self.assertNotIn("hidden", events[0]["message"])
        self.assertFalse(any(event["type"] == "online" and event["online"] == 99 for event in sink.events))
        writer.close(); await writer.wait_closed(); await server.close()

    async def test_diagnostic_rate_limit_does_not_disconnect_gameplay(self):
        sink = CaptureSink()
        server = CommunityServer(host="127.0.0.1", port=0, events=sink, online_interval=0)
        await server.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
        await reader.readline()
        writer.write(encode({"type": "join", "protocol": PROTOCOL, "name": "Jay"})); await writer.drain()
        await reader.readline()
        with self.assertLogs("reave.community", "WARNING"):
            for index in range(20):
                writer.write(encode({"type": "event", "event": {"type": "game_log", "message": "line " + str(index)}}))
            writer.write(encode({"type": "ping"})); await writer.drain()
            self.assertEqual(json.loads(await reader.readline())["type"], "pong")
        self.assertEqual(len([event for event in sink.events if event["type"] == "game_log"]), 15)
        writer.close(); await writer.wait_closed(); await server.close()

    async def test_join_leave_and_online_snapshots(self):
        sink = CaptureSink()
        server = CommunityServer(host="127.0.0.1", port=0, events=sink, online_interval=0)
        await server.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
        await reader.readline()
        writer.write(encode({"type": "join", "protocol": PROTOCOL, "name": "Jay", "room": "lobby"}))
        await writer.drain()
        welcome = json.loads(await reader.readline())
        self.assertEqual(welcome["type"], "welcome")
        writer.write(encode({"type": "leave"}))
        await writer.drain()
        await asyncio.wait_for(reader.readline(), 2)
        await asyncio.sleep(0.05)
        writer.close(); await writer.wait_closed()
        await server.close()
        kinds = [event["type"] for event in sink.events]
        for kind in ("server_start", "join", "leave", "server_stop"):
            self.assertIn(kind, kinds)
        join = next(event for event in sink.events if event["type"] == "join")
        self.assertEqual((join["name"], join["room"], join["online"]), ("Jay", "lobby", 1))
        leave = next(event for event in sink.events if event["type"] == "leave")
        self.assertEqual((leave["name"], leave["reason"], leave["online"]), ("Jay", "left", 0))
        self.assertNotIn("remote", join)
        self.assertEqual(sink.events[-2]["online"], 0)

    async def test_protocol_errors_are_structured(self):
        sink = CaptureSink()
        server = CommunityServer(host="127.0.0.1", port=0, events=sink, online_interval=0)
        await server.start()
        reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
        await reader.readline()
        writer.write(encode({"type": "join", "protocol": 99, "name": "Jay", "room": "lobby"}))
        await writer.drain()
        self.assertEqual(json.loads(await reader.readline())["reason"], "protocol_mismatch")
        await asyncio.sleep(0.05)
        writer.close(); await writer.wait_closed()
        await server.close()
        self.assertTrue(any(event["type"] == "error" and event["reason"] == "protocol_mismatch" for event in sink.events))


class EventSinkTests(unittest.TestCase):
    def test_local_events_default_on_remote_requires_token(self):
        self.assertTrue(EventSink("http://127.0.0.1:8787/events", "").enabled)
        self.assertTrue(EventSink("http://[::1]:8787/events", "").enabled)
        with self.assertLogs("reave.community.events", "WARNING"):
            self.assertFalse(EventSink("https://example.test/events", "", enabled=True).enabled)
        self.assertTrue(EventSink("https://example.test/events", "secret").enabled)
        self.assertFalse(EventSink("http://127.0.0.1:8787/events", "", enabled=False).enabled)

    def test_http_event_sender_authenticates(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append((self.path, self.headers.get("Authorization"), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(202); self.end_headers()

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            sink = EventSink(f"http://127.0.0.1:{server.server_port}/events", "private-event-token")
            sink.post({"type": "join", "name": "Jay"})
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)
        self.assertEqual(received[0][0], "/events")
        self.assertEqual(received[0][1], "Bearer private-event-token")
        self.assertEqual(received[0][2]["name"], "Jay")
        self.assertNotIn("private-event-token", json.dumps(received[0][2]))

    def test_log_handler_redacts_sensitive_values(self):
        sink = CaptureSink()
        handler = EventLogHandler(sink)
        record = logging.LogRecord("reave.community", logging.INFO, "", 0, "from 203.0.113.2 token=hidden", (), None)
        handler.emit(record)
        self.assertEqual(sink.events[0]["type"], "server_log")
        self.assertIn("[IP]", sink.events[0]["message"])
        self.assertIn("token=[REDACTED]", sink.events[0]["message"])
        self.assertNotIn("hidden", sink.events[0]["message"])
        self.assertIn("127.0.0.1", safe_event_text("127.0.0.1:7777"))


if __name__ == "__main__":
    unittest.main()
