"""Общие фикстуры. Гарантируем закрытие aiosqlite-соединений после каждого теста,
иначе фоновый поток aiosqlite переживает закрытие петли и виснет на выходе процесса."""

from __future__ import annotations

import pytest_asyncio

from mxat_monitor.storage import Storage


@pytest_asyncio.fixture
async def storage_factory():
    created: list[Storage] = []

    async def make(db_path: str) -> Storage:
        st = Storage(db_path)
        await st.connect()
        created.append(st)
        return st

    yield make

    for st in created:
        await st.close()
