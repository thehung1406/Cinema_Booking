"""Two independently scalable processes: event consumer and SMTP dispatcher."""

import argparse
import logging
import time

from sqlalchemy import create_engine

from cinema_platform.broker import EMAIL_QUEUE
from cinema_platform.consume import consume_queue
from .config import Settings
from .delivery import dispatch_one, receive
from .email import send

logger = logging.getLogger("cinema.notification")


def consume(engine, settings):
    consume_queue(engine, settings.amqp_url, EMAIL_QUEUE, receive)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["consume", "dispatch"])
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    settings = Settings()
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    while True:
        try:
            if args.mode == "consume":
                consume(engine, settings)
            elif not dispatch_one(engine, settings, send):
                time.sleep(1)
        except Exception as exc:
            logger.error("notification_worker_failed error_type=%s", type(exc).__name__)
            time.sleep(5)


if __name__ == "__main__":
    main()
