"""Чтение схемы зала ProfTicket для подсказки ассистента «сколько мест свободно».

Зал на сайте рендерится картинкой-схемой (canvas), но состав мест с доступностью и ценами
отдаёт публичный JSON `event/scheme` — его и читаем (без авторизации, как зритель). Это
чисто read-операция: ассистент НЕ выбирает и НЕ держит место, только показывает сводку.

Цепочка id: в ссылке показа есть show_id/event_id, но scheme хочет `global_show_id`
(= event.show.id из schedule-item, он НЕ равен show_id). SchemeClient это скрывает.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from .. import user_agent
from .base import AssistError

log = logging.getLogger("mxat.assist.scheme")


@dataclass(frozen=True)
class Place:
    """Одно место схемы (для подсчёта свободных и минимальной цены)."""

    cod_sec: str
    row: str
    seat: str
    price: int
    name_sec: str
    avail: bool


def parse_places(scheme_response: dict) -> list[Place]:
    """Из `response` ответа event/scheme — список мест (object_type == 'Place')."""
    out: list[Place] = []
    for o in scheme_response.get("items", []):
        if o.get("object_type") != "Place":
            continue
        price = int(o["price"]) if o.get("price") else 0
        out.append(Place(
            cod_sec=str(o.get("cod_sec") or ""), row=str(o.get("row") or ""),
            seat=str(o.get("seat") or ""), price=price,
            name_sec=str(o.get("name_sec") or ""), avail=bool(o.get("avail")),
        ))
    return out


def free_places(places: list[Place], max_price: int = 0) -> list[Place]:
    """Свободные места (с ценой), при необходимости — в рамках max_price."""
    free = [p for p in places if p.avail and p.price > 0]
    if max_price:
        free = [p for p in free if p.price <= max_price]
    return free


class SchemeClient:
    """Чтение схемы зала за публичным API ProfTicket (без авторизации). Один httpx-клиент,
    честный User-Agent (ТЗ §2)."""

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
        params.setdefault("language", "ru-RU")
        resp = await self._client.get(f"{self._base}/{path}/", params=params)
        resp.raise_for_status()
        return resp.json()["response"]

    async def global_show_id(self, show_id: str, event_id: str) -> str:
        """event.show.id — отдельный id, который хочет scheme (≠ show_id)."""
        resp = await self._get("event/schedule-item", show_id=show_id, event_id=event_id)
        gid = ((resp.get("event") or {}).get("show") or {}).get("id")
        if not gid:
            raise AssistError(f"global_show_id не найден для show={show_id} event={event_id}")
        return str(gid)

    async def places(self, global_show_id: str, event_id: str) -> list[Place]:
        resp = await self._get("event/scheme", global_show_id=global_show_id, event_id=event_id)
        return parse_places(resp)
