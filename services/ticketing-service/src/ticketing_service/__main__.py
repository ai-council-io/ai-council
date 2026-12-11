from __future__ import annotations

import asyncio
import logging

from ticketing_service.main import main


def run() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())


if __name__ == "__main__":
    run()
