"""Подменный источник наличия за тем же портом — для табличных и сквозных тестов (ТЗ §8).

Никаких сетевых обращений к площадке. Каждому показу можно задать сценарий статусов;
poll_event отдаёт следующий шаг сценария (последний повторяется).
"""

from __future__ import annotations

from ..models import ShowStatus, Snapshot


def _snap(show_id: str, event_id: str, status: ShowStatus, free: int) -> Snapshot:
    return Snapshot(
        show_id=show_id, event_id=event_id, status=status, free_count=free,
        min_price=0, max_price=0, show_name=f"show-{show_id}",
    )


class FakeSource:
    def __init__(self) -> None:
        self._scripts: dict[str, list[Snapshot]] = {}
        self._cursor: dict[str, int] = {}
        self._catalog: list[Snapshot] = []

    def set_catalog(self, snaps: list[Snapshot]) -> None:
        self._catalog = list(snaps)

    def script(self, show_id: str, event_id: str, steps: list[tuple[ShowStatus, int]]) -> None:
        """Задать последовательность (статус, free) для показа."""
        self._scripts[event_id] = [_snap(show_id, event_id, st, free) for st, free in steps]
        self._cursor[event_id] = 0

    async def list_catalog(self) -> list[Snapshot]:
        return list(self._catalog)

    async def poll_event(self, show_id: str, event_id: str, criterion: str = "any") -> Snapshot:
        steps = self._scripts.get(event_id)
        if not steps:
            return _snap(show_id, event_id, ShowStatus.NOT_ON_SALE, 0)
        i = min(self._cursor[event_id], len(steps) - 1)
        self._cursor[event_id] = i + 1
        return steps[i]

    async def close(self) -> None:  # noqa: D401 - порт требует close()
        return None
