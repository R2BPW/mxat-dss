"""Сквозной прогон на подменном источнике за тем же портом (ТЗ §8 проверяемость):
цель → опрос → событие → очередь → уведомление. Без обращений к площадке."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from mxat_monitor.config import DetectorConfig, NotifierConfig, TempoConfig
from mxat_monitor.models import EventType, ShowStatus, Watch
from mxat_monitor.notifier import Notifier
from mxat_monitor.scheduler import Poller
from mxat_monitor.sources.fake import FakeSource
from mxat_monitor.storage import Storage

S = ShowStatus
CHAT = 555

TEMPO = TempoConfig(
    dt_bg_s=600, dt_min_s=25, pre_window_s=600, post_window_s=1800, final_phase_s=172800,
    rate_cap_per_min=100000, backoff_factor=2.0, backoff_max_s=3600,
)
DET = DetectorConfig(seats_threshold=1, repeat_min_interval_s=600)
NOTIF = NotifierConfig(send_backoff_base_s=0.001, send_backoff_max_s=0.001)


async def _setup(tmp_path, storage_factory):
    storage = await storage_factory(str(tmp_path / "t.db"))
    source = FakeSource()
    sent: list[tuple[int, str]] = []

    async def send(chat_id, text):
        sent.append((chat_id, text))

    notifier = Notifier(storage, send, company_id=54, cfg=NOTIF, repeat_window_s=600)

    async def on_event(event, watch, snap):
        chat_id = await storage.get_goal_chat_id(watch.goal_id)
        await notifier.enqueue_event(event, watch, snap, chat_id)

    poller = Poller(source, storage, TEMPO, DET, on_event)
    return storage, source, notifier, poller, sent


async def _make_goal(storage: Storage, show_id="384", event_id="8321") -> Watch:
    gid = await storage.add_goal(CHAT, show_id, "Гамлет")
    w = Watch(goal_id=gid, show_id=show_id, event_id=event_id,
              begin_date_utc=datetime(2026, 6, 20, 16, 0, tzinfo=timezone.utc))
    await storage.add_watch(w)
    return w


@pytest.mark.asyncio
async def test_sales_opened_flows_to_notification(tmp_path, storage_factory):
    storage, source, notifier, poller, sent = await _setup(tmp_path, storage_factory)
    w = await _make_goal(storage)
    source.script("384", "8321", [(S.NOT_ON_SALE, 0), (S.OPEN_INTEREST, 10)])

    # Первый опрос — засев, без события.
    assert await poller.poll_watch(w) is None
    # Второй — открытие продаж.
    ev = await poller.poll_watch(w)
    assert ev is not None and ev.type == EventType.SALES_OPENED

    await notifier.drain_once()
    assert len(sent) == 1
    chat_id, text = sent[0]
    assert chat_id == CHAT
    assert "Продажи открылись" in text
    assert "spa.profticket.ru/customer/54/shows/384/8321/" in text


@pytest.mark.asyncio
async def test_returns_flow_seats_appeared(tmp_path, storage_factory):
    storage, source, notifier, poller, sent = await _setup(tmp_path, storage_factory)
    w = await _make_goal(storage)
    source.script("384", "8321", [(S.OPEN_EMPTY, 0), (S.OPEN_INTEREST, 3)])

    assert await poller.poll_watch(w) is None  # засев аншлага
    ev = await poller.poll_watch(w)            # возврат мест
    assert ev is not None and ev.type == EventType.SEATS_APPEARED
    await notifier.drain_once()
    assert len(sent) == 1 and "Появились места" in sent[0][1]


@pytest.mark.asyncio
async def test_dedup_blocks_double_enqueue(tmp_path, storage_factory):
    storage, source, notifier, poller, sent = await _setup(tmp_path, storage_factory)
    w = await _make_goal(storage)
    source.script("384", "8321", [(S.OPEN_EMPTY, 0), (S.OPEN_INTEREST, 3)])
    await poller.poll_watch(w)
    ev = await poller.poll_watch(w)
    # Повторная постановка того же события в том же окне — игнор.
    assert await notifier.enqueue_event(ev, w, await source.poll_event("384", "8321"), CHAT) is False
    await notifier.drain_once()
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_telegram_outage_delays_not_loses(tmp_path, storage_factory):
    storage = await storage_factory(str(tmp_path / "t.db"))
    source = FakeSource()
    state = {"fail": True}
    sent: list[tuple[int, str]] = []

    async def flaky_send(chat_id, text):
        if state["fail"]:
            raise RuntimeError("Telegram недоступен")
        sent.append((chat_id, text))

    notifier = Notifier(storage, flaky_send, 54, NOTIF, repeat_window_s=600)

    async def on_event(event, watch, snap):
        cid = await storage.get_goal_chat_id(watch.goal_id)
        await notifier.enqueue_event(event, watch, snap, cid)

    poller = Poller(source, storage, TEMPO, DET, on_event)
    w = await _make_goal(storage)
    source.script("384", "8321", [(S.NOT_ON_SALE, 0), (S.OPEN_INTEREST, 5)])
    await poller.poll_watch(w)
    await poller.poll_watch(w)

    # Telegram лежит — доставки нет, но запись в очереди жива.
    assert await notifier.drain_once() is False
    assert sent == []
    assert len(await storage.pending_outbox()) == 1

    # Telegram поднялся — то же уведомление доставлено (не потеряно).
    state["fail"] = False
    assert await notifier.drain_once() is True
    assert len(sent) == 1
    assert await storage.pending_outbox() == []


@pytest.mark.asyncio
async def test_state_persists_across_restart(tmp_path, storage_factory):
    """Базовая линия переживает перезапуск: переход через рестарт обнаруживается (ТЗ §8)."""
    db = str(tmp_path / "t.db")
    storage = await storage_factory(db)
    source = FakeSource()

    async def on_event(*a):  # не важно
        pass

    poller = Poller(source, storage, TEMPO, DET, on_event)
    w = await _make_goal(storage)
    source.script("384", "8321", [(S.NOT_ON_SALE, 0)])
    await poller.poll_watch(w)  # засеяли НЕ_В_ПРОДАЖЕ
    await storage.close()

    # «Перезапуск»: новое соединение, новое состояние процесса, та же БД.
    storage2 = await storage_factory(db)
    captured = []

    async def on_event2(event, watch, snap):
        captured.append(event)

    source2 = FakeSource()
    source2.script("384", "8321", [(S.OPEN_INTEREST, 8)])  # пока «лежали», открылись продажи
    poller2 = Poller(source2, storage2, TEMPO, DET, on_event2)
    await poller2.poll_watch(w)
    assert len(captured) == 1 and captured[0].type == EventType.SALES_OPENED
    await storage2.close()
