"""Run the monitor continuously on this machine.

One full cycle (Telegram poll + every watchlist product) starts every
CHECK_INTERVAL seconds. If a cycle takes longer than the interval, the next
one starts immediately instead of overlapping.

Intended to be managed by systemd; see README.md.
"""
from __future__ import annotations

import time

from app.config import CHECK_INTERVAL
from app.logger import get_logger
from monitor import run_once

logger = get_logger(__name__)


def main() -> None:
    interval = max(1, CHECK_INTERVAL)
    logger.info("Local monitor starting: one cycle every %s seconds", interval)

    while True:
        started = time.monotonic()
        try:
            run_once()
        except Exception:
            logger.exception("Unhandled error in monitor run; continuing")

        elapsed = time.monotonic() - started
        delay = max(0.0, interval - elapsed)
        logger.info("Cycle finished in %.1fs; next check in %.1fs", elapsed, delay)
        try:
            time.sleep(delay)
        except KeyboardInterrupt:
            logger.info("Local monitor stopped")
            return


if __name__ == "__main__":
    main()
