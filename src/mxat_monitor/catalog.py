"""Каталог и обнаружение ажиотажа (ТЗ F1).

Строит список спектаклей из снимков показов и оценивает дефицит. Индекс по умолчанию —
`1 − free/вместимость`, агрегированный по показам В ПРОДАЖЕ, с надбавкой за премьеру.
Область индекса — только показы ОТКРЫТО_* (ТЗ §6, v1.1): показ НЕ_В_ПРОДАЖЕ в формулу не
входит. Спектакль без открытых продаж попадает в выдачу с флагом «продажи не открыты».

Вместимость нормирует индекс и берётся по СЦЕНЕ показа (онлайн-пул мест, а не физический зал:
event/list выставляет онлайн лишь часть мест). Источник — `capacity_by_scene` из конфига; при
отсутствии — грубый прокси (макс. свободных по каталогу). Стратегия ранжирования вынесена за
интерфейс и заменяема (по актёру/режиссёру/ручной список — ТЗ §10.2).
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import Snapshot

PREMIERE_BONUS = 0.10


@dataclass
class CatalogShow:
    show_id: str
    show_name: str
    is_premiere: bool
    events: list[Snapshot]
    deficit_index: float | None  # None ⇒ нет показов в продаже
    sales_not_open: bool

    @property
    def free_total(self) -> int:
        return sum(e.free_count for e in self.events if e.status.is_open)


def _estimate_capacity(snaps: list[Snapshot]) -> int:
    """Прокси вместимости: максимум свободных мест по каталогу (≥1)."""
    return max((s.free_count for s in snaps), default=1) or 1


def build_catalog(
    snapshots: list[Snapshot],
    *,
    capacity_by_scene: dict[str, int] | None = None,
    default_capacity: int | None = None,
    premiere_bonus: float = PREMIERE_BONUS,
) -> list[CatalogShow]:
    """Сгруппировать показы по спектаклю, посчитать индекс дефицита, отсортировать по убыванию.

    Вместимость берётся по сцене показа (`capacity_by_scene`), иначе `default_capacity`,
    иначе грубый прокси (макс. свободных по каталогу). Спектакли с неоткрытыми продажами идут
    с `sales_not_open=True` и `deficit_index=None` — самостоятельный сигнал, а не индекс 1.
    """
    cap_map = capacity_by_scene or {}
    fallback = default_capacity if default_capacity and default_capacity > 0 else _estimate_capacity(snapshots)

    def cap_for(scene: str) -> int:
        return cap_map.get(scene, fallback) or fallback

    by_show: dict[str, list[Snapshot]] = {}
    for s in snapshots:
        by_show.setdefault(s.show_id, []).append(s)

    shows: list[CatalogShow] = []
    for show_id, events in by_show.items():
        in_sale = [e for e in events if e.status.is_open]
        is_premiere = any(e.is_premiere for e in events)
        name = next((e.show_name for e in events if e.show_name), show_id)

        if not in_sale:
            shows.append(CatalogShow(show_id, name, is_premiere, events, None, sales_not_open=True))
            continue

        per_event = [max(0.0, 1.0 - e.free_count / cap_for(e.scene)) for e in in_sale]
        deficit = sum(per_event) / len(per_event)
        if is_premiere:
            deficit = min(1.0, deficit + premiere_bonus)
        shows.append(CatalogShow(show_id, name, is_premiere, events, deficit, sales_not_open=False))

    # Сортировка: сперва с открытыми продажами по убыванию дефицита; «продажи не открыты» —
    # отдельным хвостом (самостоятельный сигнал, не участвует в числовом ранжировании).
    shows.sort(key=lambda s: (s.sales_not_open, -(s.deficit_index or 0.0), s.show_name))
    return shows
