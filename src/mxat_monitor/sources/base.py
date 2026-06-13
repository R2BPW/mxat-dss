"""Порт источника наличия. Внешний контракт неизвестен заранее и может меняться —
изолируем его в одной точке (ТЗ §5). Все адаптеры реализуют этот интерфейс."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..models import Snapshot


class RateLimited(Exception):
    """Площадка ответила 429 / сигналом лимита. Ответ — отступление и рост dt, НЕ параллелизм (ТЗ F4)."""


class SignatureRejected(Exception):
    """403/блок без признаков лимита при соблюдаемом темпе — фильтр по подписи клиента (ТЗ §2).
    Реакция: остановить опрос источника и алертить владельца; смена подписи — только вручную."""


@runtime_checkable
class AvailabilitySource(Protocol):
    async def list_catalog(self) -> list[Snapshot]:
        """Каталог показов организатора (питает F1). Один снимок на показ."""
        ...

    async def poll_event(self, show_id: str, event_id: str, criterion: str = "any") -> Snapshot:
        """Один запрос наличия по показу, нормализованный в снимок (питает F5/F2)."""
        ...

    async def close(self) -> None:
        ...
