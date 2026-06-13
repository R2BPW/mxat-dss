"""Чтение схемы зала для подсказки ассистента (read-only). Парсинг на реальной фикстуре."""

from __future__ import annotations

import json
from pathlib import Path

from mxat_monitor.assist.scheme import free_places, parse_places

FIX = Path(__file__).parent / "fixtures" / "event_scheme_378_8353.json"


def _scheme_response() -> dict:
    return json.loads(FIX.read_text("utf-8"))["response"]


def test_parse_places_reads_avail_and_price():
    places = parse_places(_scheme_response())
    assert places
    assert any(p.avail for p in places) and any(not p.avail for p in places)
    p = next(p for p in places if p.avail)
    assert p.name_sec and p.seat and p.price > 0


def test_free_places_filters_busy_and_cap():
    places = parse_places(_scheme_response())
    free = free_places(places)
    assert free and all(p.avail and p.price > 0 for p in free)

    cheapest = min(p.price for p in free)
    assert free_places(places, max_price=cheapest - 1) == []
    assert all(p.price <= cheapest for p in free_places(places, max_price=cheapest))
