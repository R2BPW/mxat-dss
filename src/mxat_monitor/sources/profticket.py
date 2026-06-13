"""Адаптер к публичному API ProfTicket (организатор 54 = МХТ им. Чехова).

Контракт снят с живого API (см. fixtures/). Базовый хост widget.profticket.ru/api —
публичный, без авторизации; ровно то, что дёргает фронт зрителя (ТЗ §3). Канонические
пути — с завершающим слешем (иначе 301). Один httpx-клиент, честный User-Agent (ТЗ §2).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import httpx

from .. import user_agent
from ..config import MSK
from ..models import ShowStatus, Snapshot
from .base import RateLimited, SignatureRejected

log = logging.getLogger("mxat.source.profticket")


def _premiere(raw: dict) -> bool:
    labels = raw.get("labels") or (raw.get("show") or {}).get("labels") or []
    return any((lbl or {}).get("code") == "premiere" for lbl in labels)


def _begin_utc(raw: dict) -> datetime | None:
    s = raw.get("begin_date")
    if not s:
        return None
    try:
        naive = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    # Время показа — местное (Москва); внутри системы храним в UTC (ТЗ §8).
    return naive.replace(tzinfo=MSK).astimezone(timezone.utc)


def classify(free_count: int, interest_met: bool) -> ShowStatus:
    """Чистая классификация показа, который ИДЁТ в продаже (ТЗ F5).

    `interest_met` решает вызывающий по критерию цели; для MVP «любое место» = free>0.
    Статусы НЕ_В_ПРОДАЖЕ и НЕДОСТУПНО присваиваются выше (наличие/отсутствие показа, ошибка).
    """
    if free_count <= 0:
        return ShowStatus.OPEN_EMPTY
    if interest_met:
        return ShowStatus.OPEN_INTEREST
    return ShowStatus.OPEN_NO_INTEREST


def _interest_met(free_count: int, min_price: int, max_price: int, criterion: str) -> bool:
    """Выполнен ли критерий интереса. MVP: «любое место». Прочие критерии — план развития."""
    if criterion == "any":
        return free_count > 0
    # Заготовка под критерии «ценовая категория»/«сектор» — нужен богатый снимок (event/scheme).
    return free_count > 0


def snapshot_from_event(raw: dict, criterion: str = "any") -> Snapshot:
    """Нормализовать сырой объект показа ProfTicket (из event/list или event/show) в снимок."""
    free = int(raw.get("free_places_count") or 0)
    min_price = int(raw.get("min_price") or 0)
    max_price = int(raw.get("max_price") or 0)
    status = classify(free, _interest_met(free, min_price, max_price, criterion))
    return Snapshot(
        show_id=str(raw.get("show_id") or ""),
        event_id=str(raw.get("id") or ""),
        status=status,
        free_count=free,
        min_price=min_price,
        max_price=max_price,
        show_name=str(raw.get("show_name") or (raw.get("show") or {}).get("name") or ""),
        begin_date_utc=_begin_utc(raw),
        is_premiere=_premiere(raw),
        scene=str(raw.get("location_scene") or ""),
    )


def _iter_events(groups: list[dict]):
    for grp in groups or []:
        for ev in grp.get("events", []):
            yield ev


class ProfTicketSource:
    """Реализация порта AvailabilitySource поверх ProfTicket."""

    def __init__(self, base_url: str, company_id: int, contact: str, timeout_s: float = 15.0) -> None:
        self._base = base_url.rstrip("/")
        self._company_id = company_id
        self._client = httpx.AsyncClient(
            timeout=timeout_s,
            headers={"User-Agent": user_agent(contact), "Accept": "application/json"},
            follow_redirects=True,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, **params) -> dict:
        params.setdefault("company_id", self._company_id)
        # Завершающий слеш обязателен — без него ProfTicket отдаёт 301.
        resp = await self._client.get(f"{self._base}/{path}/", params=params)
        if resp.status_code == 429:
            raise RateLimited(f"429 на {path}")
        if resp.status_code == 403:
            # 403 без признаков лимита трактуем как отклонение по подписи клиента (ТЗ §2).
            raise SignatureRejected(f"403 на {path}")
        resp.raise_for_status()
        return resp.json()["response"]

    async def list_catalog(self, max_pages: int = 5) -> list[Snapshot]:
        """Каталог показов организатора (F1). Бежим по страницам, пока приходят items."""
        out: list[Snapshot] = []
        for page in range(1, max_pages + 1):
            resp = await self._get("event/list", page=page)
            items = resp.get("items") or []
            if not items:
                break
            for grp in items:
                for ev in grp.get("events", []):
                    out.append(snapshot_from_event(ev))
            if page >= int(resp.get("page_count") or 1):
                break
        return out

    async def poll_event(self, show_id: str, event_id: str, criterion: str = "any") -> Snapshot:
        """Один запрос наличия по показу (F5). Отсутствие показа в расписании продаж ⇒
        НЕ_В_ПРОДАЖЕ; ошибка запроса ⇒ НЕДОСТУПНО (отличать от «нет мест»)."""
        try:
            resp = await self._get("event/show", show_id=show_id, event_id=event_id)
        except (httpx.HTTPError, KeyError) as exc:
            log.warning("poll_event %s/%s НЕДОСТУПНО: %s", show_id, event_id, exc)
            return Snapshot(
                show_id=str(show_id), event_id=str(event_id),
                status=ShowStatus.UNAVAILABLE, free_count=0, min_price=0, max_price=0,
            )
        for ev in _iter_events(resp.get("events_groups", [])):
            if str(ev.get("id")) == str(event_id):
                return snapshot_from_event(ev, criterion)
        # Показ существует у спектакля, но в продажу не выставлен.
        show = resp.get("show") or {}
        return Snapshot(
            show_id=str(show_id), event_id=str(event_id),
            status=ShowStatus.NOT_ON_SALE, free_count=0, min_price=0, max_price=0,
            show_name=str(show.get("name") or ""), is_premiere=_premiere(show),
        )
