"""MAX long polling and webhook inbox worker."""

import logging
import signal
import threading

from app import create_app
from app.db import database_proxy as db
from app.notifiers.max.poller import poll_max_channels_once, process_max_updates_once
from app.notifiers.max.comments import process_comment_deliveries
from app.services.metrics import record_worker_heartbeat
from app.settings import Config

logger = logging.getLogger("oncall.max")
_shutdown = threading.Event()


def run_poll_cycle(shutdown):
    try:
        with db.connection_context():
            process_max_updates_once()
            process_comment_deliveries()
            # Short polling keeps webhook callbacks responsive even when other
            # bots are configured for polling in the same installation.
            poll_max_channels_once(timeout=0)
            process_max_updates_once()
            if Config.METRICS_ENABLED:
                record_worker_heartbeat("max")
    except Exception:
        logger.exception("MAX worker cycle failed")
    shutdown.wait(1)


def main():
    signal.signal(signal.SIGTERM, lambda *_: _shutdown.set())
    signal.signal(signal.SIGINT, lambda *_: _shutdown.set())
    app = create_app(log_role="max")
    logger.info("MAX worker started")
    with app.app_context():
        while not _shutdown.is_set():
            run_poll_cycle(_shutdown)
    logger.info("MAX worker stopped")


if __name__ == "__main__":
    main()
