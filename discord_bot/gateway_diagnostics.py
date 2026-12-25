"""Safe Discord gateway diagnostics; never emit raw payloads or session IDs."""

import logging
import os


INVALIDATED = "Shard ID %s session has been invalidated."
READY = "Shard ID %s has connected to Gateway (Session ID: %s)."
RESUMED = "Shard ID %s has successfully RESUMED session %s."
IDENTIFY = "Shard ID %s has sent the IDENTIFY payload."
RESUME = "Shard ID %s has sent the RESUME payload."
WEBSOCKET = "Created websocket connected to %s"
SAFE_DEBUG = {
    WEBSOCKET,
    "Received RECONNECT opcode.",
    "Timed out receiving packet. Attempting a reconnect.",
    "Websocket closed with %s, attempting a reconnect.",
    "Websocket closed with %s, cannot reconnect.",
}


def diagnostics_enabled():
    return os.environ.get("REAVE_BOT_GATEWAY_DIAGNOSTICS", "").strip().casefold() in {"1", "true", "yes", "on"}


class GatewayDiagnostics(logging.Filter):
    def __init__(self, enabled=False, previous_level=logging.NOTSET):
        super().__init__()
        self.enabled = enabled
        self.previous_level = previous_level
        self.invalidations = 0
        self.last_attempt = None
        self.warned = False

    def filter(self, record):
        message = record.msg
        if not isinstance(message, str):
            return not self.enabled and record.levelno >= logging.INFO
        if message in (IDENTIFY, RESUME):
            self.last_attempt = "IDENTIFY" if message == IDENTIFY else "RESUME"
            return self.enabled
        if message == INVALIDATED:
            self.invalidations += 1
            if self.invalidations >= 3 and not self.warned:
                self.warned = True
                attempt = f" Last attempt: {self.last_attempt}." if self.last_attempt else ""
                logging.getLogger("discord.gateway.diagnostics").warning(
                    "Discord invalidated the gateway session %s times without a successful READY/RESUMED.%s "
                    "Check for another bot instance using the same token (another Termux session, PC, or host). "
                    "Set REAVE_BOT_GATEWAY_DIAGNOSTICS=1 for safe IDENTIFY/RESUME details.",
                    self.invalidations, attempt,
                )
            return True
        if message in (READY, RESUMED):
            self.invalidations = 0
            self.last_attempt = None
            self.warned = False
            shard = record.args[0] if isinstance(record.args, tuple) and record.args else None
            record.args = (shard,)
            record.msg = ("Shard ID %s has connected to Gateway (Session ID: [redacted])." if message == READY
                          else "Shard ID %s has successfully RESUMED session [redacted].")
            return True
        if message == WEBSOCKET:
            if self.enabled:
                record.msg = "Created websocket connected to Discord gateway (URL hidden)."
                record.args = ()
            return self.enabled
        if record.levelno < logging.INFO:
            return self.enabled and message in SAFE_DEBUG
        if self.enabled:
            # The library's gateway stop error can carry an exception; don't expose arbitrary payloads in diagnostics.
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


def configure_gateway_logging(enabled=False):
    logger = logging.getLogger("discord.gateway")
    previous_level = logger.level
    for current in list(logger.filters):
        if isinstance(current, GatewayDiagnostics):
            if current.enabled:
                previous_level = current.previous_level
            logger.removeFilter(current)
    diagnostic_filter = GatewayDiagnostics(enabled, previous_level)
    logger.addFilter(diagnostic_filter)
    if enabled:
        logger.setLevel(logging.DEBUG)
    else:
        logger.setLevel(previous_level)
    return diagnostic_filter
