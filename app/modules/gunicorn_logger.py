import logging

from gunicorn.glogging import Logger

from app.modules.redaction import redact_string


class _RedactingFormatter(logging.Formatter):
    def __init__(self, original):
        super().__init__()
        self.original = original or logging.Formatter()

    def format(self, record):
        return redact_string(self.original.format(record))


class WebhookSafeLogger(Logger):
    """Redact secret URLs after Gunicorn formats the message and traceback."""

    def setup(self, cfg):
        super().setup(cfg)
        for logger in (self.access_log, self.error_log):
            for handler in logger.handlers:
                if not isinstance(handler.formatter, _RedactingFormatter):
                    handler.setFormatter(_RedactingFormatter(handler.formatter))
