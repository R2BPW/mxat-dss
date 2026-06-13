"""Нормализация и каталог на РЕАЛЬНЫХ фикстурах ProfTicket (ТЗ §8 проверяемость, §10.1)."""

from __future__ import annotations

import json
from datetime import timezone
from pathlib import Path

import pytest

from mxat_monitor.catalog import build_catalog
from mxat_monitor.models import ShowStatus
from mxat_monitor.sources.profticket import _iter_events, snapshot_from_event

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def list_snaps():
    resp = json.loads((FIX / "event_list_54.json").read_text("utf-8"))["response"]
    return [snapshot_from_event(ev) for grp in resp["items"] for ev in grp["events"]]


def test_event_list_normalizes_to_open_statuses(list_snaps):
    # В event/list все показы в продаже: либо места есть, либо аншлаг.
    assert list_snaps, "фикстура пуста"
    assert all(s.status.is_open for s in list_snaps)
    statuses = {s.status for s in list_snaps}
    assert ShowStatus.OPEN_INTEREST in statuses
    assert ShowStatus.OPEN_EMPTY in statuses


def test_seats_and_prices_parsed(list_snaps):
    chaika = next(s for s in list_snaps if s.show_name == "Чайка")
    assert chaika.status == ShowStatus.OPEN_INTEREST
    assert chaika.free_count == 65
    assert (chaika.min_price, chaika.max_price) == (8500, 18000)


def test_begin_date_converted_msk_to_utc(list_snaps):
    # 19:00 по Москве (МХТ) → 16:00 UTC.
    chaika = next(s for s in list_snaps if s.show_name == "Чайка")
    assert chaika.begin_date_utc is not None
    assert chaika.begin_date_utc.tzinfo == timezone.utc
    assert (chaika.begin_date_utc.hour, chaika.begin_date_utc.minute) == (16, 0)


def test_event_show_premiere_label_detected():
    resp = json.loads((FIX / "event_show_384_8321.json").read_text("utf-8"))["response"]
    # Премьерность — на уровне show.labels (Гамлет = Премьера).
    from mxat_monitor.sources.profticket import _premiere

    assert _premiere(resp["show"]) is True
    ev = next(e for e in _iter_events(resp["events_groups"]) if str(e["id"]) == "8321")
    snap = snapshot_from_event(ev)
    assert snap.status == ShowStatus.OPEN_EMPTY  # 8321 — аншлаг (0 мест)


def test_catalog_ranks_sold_out_above_available(list_snaps):
    cat = build_catalog(list_snaps)
    assert cat
    # Все индексы определены (в list нет «продажи не открыты»).
    assert all(s.deficit_index is not None for s in cat)
    # Отсортировано по убыванию дефицита.
    indices = [s.deficit_index for s in cat]
    assert indices == sorted(indices, reverse=True)
    # Аншлаговый спектакль (0 мест на всех показах) дефицитнее, чем с большим запасом мест.
    top = cat[0]
    assert top.deficit_index == pytest.approx(1.0, abs=1e-9)


def test_catalog_scene_capacity_gives_meaningful_spread(list_snaps):
    """С нормировкой на онлайн-пул сцены индекс осмысленно разводит ажиотаж и наличие."""
    caps = {"Основная сцена": 250, "Малая сцена": 80, "Новая сцена": 80}
    cat = build_catalog(list_snaps, capacity_by_scene=caps, default_capacity=250)
    by_name = {s.show_name: s.deficit_index for s in cat}
    # Аншлаг — максимум; спектакль с большим запасом мест — заметно ниже.
    assert by_name["ХХ век. Бал"] < 0.2          # 228 свободных мест — не ажиотаж
    assert by_name["Дядя Ваня"] < by_name["Чайка"]  # 132 свободных < 65 свободных по дефициту
    # Разброс есть (не всё схлопнуто в 1.0).
    assert max(by_name.values()) - min(by_name.values()) > 0.5


def test_catalog_premiere_bonus_lifts_index(list_snaps):
    # Сравниваем индекс с/без надбавки на одном наборе.
    no_bonus = {s.show_id: s.deficit_index for s in build_catalog(list_snaps, premiere_bonus=0.0)}
    with_bonus = {s.show_id: s.deficit_index for s in build_catalog(list_snaps, premiere_bonus=0.10)}
    premiere_shows = {s.show_id for s in build_catalog(list_snaps) if s.is_premiere}
    # У премьерных индекс не ниже (надбавка, с насыщением на 1.0).
    for sid in premiere_shows:
        assert with_bonus[sid] >= no_bonus[sid]
