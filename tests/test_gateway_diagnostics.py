"""Safe gateway logging tests; no Discord connection or token is needed."""

import logging
import os
import unittest
from unittest.mock import patch

from discord_bot.gateway_diagnostics import (
    IDENTIFY, INVALIDATED, READY, RESUME, RESUMED, WEBSOCKET, GatewayDiagnostics,
    configure_gateway_logging, diagnostics_enabled,
)


def record(message, *args, level=logging.DEBUG, exc_info=None):
    return logging.LogRecord("discord.gateway", level, "", 0, message, args, exc_info)


class GatewayDiagnosticsTests(unittest.TestCase):
    def test_opt_in_environment_flag(self):
        for value in ("1", "true", "YES", " on "):
            with patch.dict(os.environ, {"REAVE_BOT_GATEWAY_DIAGNOSTICS": value}):
                self.assertTrue(diagnostics_enabled())
        for value in ("", "0", "false", "off", "unexpected"):
            with patch.dict(os.environ, {"REAVE_BOT_GATEWAY_DIAGNOSTICS": value}):
                self.assertFalse(diagnostics_enabled())

    def test_safe_identify_resume_and_close_codes_are_visible_only_in_diagnostics(self):
        normal = GatewayDiagnostics()
        detailed = GatewayDiagnostics(True)
        for message, args, attempt in ((IDENTIFY, (None,), "IDENTIFY"), (RESUME, (None,), "RESUME")):
            item = record(message, *args)
            self.assertFalse(normal.filter(item))
            self.assertTrue(detailed.filter(item))
            self.assertEqual(detailed.last_attempt, attempt)
            self.assertIn(attempt, item.getMessage())
        close = record("Websocket closed with %s, attempting a reconnect.", 1006)
        self.assertFalse(normal.filter(close))
        self.assertTrue(detailed.filter(close))
        self.assertIn("1006", close.getMessage())
        reconnect = record("Received RECONNECT opcode.")
        self.assertTrue(detailed.filter(reconnect))
        self.assertFalse(normal.filter(reconnect))

    def test_raw_payloads_and_gateway_urls_are_never_exposed(self):
        secret = "private-token-or-session"
        for enabled in (False, True):
            diagnostic = GatewayDiagnostics(enabled)
            for message, args in (
                ("For Shard ID %s: WebSocket Event: %s", (None, {"token": secret})),
                ("Received error %s", (secret,)),
                ("Received %s", (secret,)),
                ("Sending \"%s\" to change status", (secret,)),
                ("Updating our voice state to %s.", (secret,)),
                ("Unknown event %s.", (secret,)),
                ("A BaseException was raised while stopping the gateway", ()),
            ):
                item = record(message, *args)
                self.assertFalse(diagnostic.filter(item))
            url = record(WEBSOCKET, "wss://gateway.example/?token=" + secret)
            self.assertEqual(diagnostic.filter(url), enabled)
            if enabled:
                self.assertNotIn(secret, url.getMessage())
                self.assertIn("URL hidden", url.getMessage())

    def test_ready_and_resumed_redact_session_ids_in_both_modes(self):
        for enabled in (False, True):
            diagnostic = GatewayDiagnostics(enabled)
            for message, expected in ((READY, "has connected to Gateway"), (RESUMED, "has successfully RESUMED")):
                item = record(message, None, "private-session", level=logging.INFO)
                self.assertTrue(diagnostic.filter(item))
                self.assertIn(expected, item.getMessage())
                self.assertNotIn("private-session", item.getMessage())
                self.assertIn("[redacted]", item.getMessage())

    def test_invalidations_warn_once_after_three_and_reset_on_success(self):
        diagnostic = GatewayDiagnostics(True)
        with self.assertLogs("discord.gateway.diagnostics", level="WARNING") as captured:
            self.assertTrue(diagnostic.filter(record(IDENTIFY, None)))
            for _ in range(3):
                self.assertTrue(diagnostic.filter(record(INVALIDATED, None, level=logging.INFO)))
            for _ in range(4):
                self.assertTrue(diagnostic.filter(record(INVALIDATED, None, level=logging.INFO)))
            self.assertEqual(len(captured.output), 1)
            self.assertIn("3 times", captured.output[0])
            self.assertIn("IDENTIFY", captured.output[0])
            self.assertIn("another bot instance", captured.output[0])
            self.assertTrue(diagnostic.filter(record(READY, None, "private-session", level=logging.INFO)))
            for _ in range(3):
                self.assertTrue(diagnostic.filter(record(INVALIDATED, None, level=logging.INFO)))
            self.assertEqual(len(captured.output), 2)
            self.assertTrue(diagnostic.filter(record(RESUMED, None, "private-session", level=logging.INFO)))
            for _ in range(3):
                self.assertTrue(diagnostic.filter(record(INVALIDATED, None, level=logging.INFO)))
            self.assertEqual(len(captured.output), 3)
        self.assertNotIn("private-session", " ".join(captured.output))

    def test_warning_without_diagnostics_does_not_claim_a_mode(self):
        diagnostic = GatewayDiagnostics()
        with self.assertLogs("discord.gateway.diagnostics", level="WARNING") as captured:
            for _ in range(3):
                diagnostic.filter(record(INVALIDATED, None, level=logging.INFO))
        self.assertNotIn("Last attempt", captured.output[0])
        self.assertIn("REAVE_BOT_GATEWAY_DIAGNOSTICS=1", captured.output[0])

    def test_configuration_installs_filter_and_restores_previous_level(self):
        logger = logging.getLogger("discord.gateway")
        previous_level, previous_filters = logger.level, list(logger.filters)
        try:
            logger.setLevel(logging.WARNING)
            enabled = configure_gateway_logging(True)
            self.assertEqual(logger.level, logging.DEBUG)
            self.assertIn(enabled, logger.filters)
            normal = configure_gateway_logging(False)
            self.assertEqual(logger.level, logging.WARNING)
            self.assertNotIn(enabled, logger.filters)
            self.assertIn(normal, logger.filters)
            self.assertFalse(normal.enabled)
        finally:
            for current in list(logger.filters):
                if isinstance(current, GatewayDiagnostics):
                    logger.removeFilter(current)
            for original in previous_filters:
                if original not in logger.filters:
                    logger.addFilter(original)
            logger.setLevel(previous_level)

    def test_gateway_logger_propagates_only_safe_diagnostics(self):
        logger = logging.getLogger("discord.gateway")
        previous_level, previous_filters = logger.level, list(logger.filters)
        try:
            configure_gateway_logging(True)
            with self.assertLogs("discord", level="DEBUG") as captured:
                logger.debug(IDENTIFY, None)
                logger.debug("For Shard ID %s: WebSocket Event: %s", None, {"token": "private-token"})
                logger.info(READY, None, "private-session")
            output = "\n".join(captured.output)
            self.assertIn("IDENTIFY", output)
            self.assertIn("has connected to Gateway", output)
            self.assertNotIn("private-token", output)
            self.assertNotIn("private-session", output)
            self.assertNotIn("WebSocket Event", output)
        finally:
            for current in list(logger.filters):
                if isinstance(current, GatewayDiagnostics):
                    logger.removeFilter(current)
            for original in previous_filters:
                if original not in logger.filters:
                    logger.addFilter(original)
            logger.setLevel(previous_level)


if __name__ == "__main__":
    unittest.main()
