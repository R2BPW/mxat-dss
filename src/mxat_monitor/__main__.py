"""Запуск: `python -m mxat_monitor`. Owner событийного цикла — собственный main() (ТЗ §9)."""

from __future__ import annotations

import asyncio

from .app import main


def run() -> None:
    asyncio.run(main())


if __name__ == "__main__":
    run()
