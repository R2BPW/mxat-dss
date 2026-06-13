"""Оркестрация ассистента на подменных источнике и ассистенте (ТЗ §8): цель → опрос →
открытие окна / алерт. Без браузера и без обращений к площадке. sleep — мгновенная перемотка."""

from __future__ import annotations

import pytest

from mxat_monitor.assist.base import BuyTarget, NotLoggedIn, OpenFailed, OpenResult
from mxat_monitor.assist.fake import FakeAssistant
from mxat_monitor.assist.watcher import AssistWatcher, format_open_message
from mxat_monitor.models import ShowStatus
from mxat_monitor.sources.fake import FakeSource

S = ShowStatus
TARGET = BuyTarget(show_id="170", event_id="8349", chat_id=555, criterion="any")


async def _instant(_s: float) -> None:
    return None


def _result() -> OpenResult:
    return OpenResult(show_id="170", event_id="8349",
                      checkout_url="https://spa.profticket.ru/customer/54/shows/170/8349/",
                      free_count=3, min_price=1000, show_name="Серёжа", note="свободно 3 мест, от 1000 ₽")


def _watcher(source, assistant, **kw):
    opened: list[OpenResult] = []
    alerts: list[str] = []

    async def on_open(res):
        opened.append(res)

    async def on_alert(msg):
        alerts.append(msg)

    w = AssistWatcher(source, assistant, TARGET, on_open=on_open, on_alert=on_alert,
                      poll_s=20, window_s=kw.get("window_s", 60), sleep=_instant)
    return w, opened, alerts


@pytest.mark.asyncio
async def test_seats_appear_then_open_and_notify():
    source = FakeSource()
    source.script("170", "8349", [(S.OPEN_EMPTY, 0), (S.OPEN_INTEREST, 3)])
    assistant = FakeAssistant([_result()])
    w, opened, alerts = _watcher(source, assistant)

    res = await w.run()
    assert res is not None and res.free_count == 3
    assert len(opened) == 1 and opened[0] is res
    assert alerts == []
    assert len(assistant.calls) == 1  # окно открыто только когда места появились


@pytest.mark.asyncio
async def test_empty_window_makes_no_attempt():
    source = FakeSource()
    source.script("170", "8349", [(S.OPEN_EMPTY, 0)])
    assistant = FakeAssistant([_result()])
    w, opened, alerts = _watcher(source, assistant, window_s=40)

    assert await w.run() is None
    assert assistant.calls == [] and opened == [] and alerts == []


@pytest.mark.asyncio
async def test_open_failed_retries_within_window():
    source = FakeSource()
    source.script("170", "8349", [(S.OPEN_INTEREST, 2)])
    assistant = FakeAssistant([OpenFailed("навигация"), _result()])
    w, opened, alerts = _watcher(source, assistant)

    res = await w.run()
    assert res is not None and len(assistant.calls) == 2 and len(opened) == 1


@pytest.mark.asyncio
async def test_not_logged_in_stops_and_alerts():
    source = FakeSource()
    source.script("170", "8349", [(S.OPEN_INTEREST, 2)])
    assistant = FakeAssistant([NotLoggedIn("нет сессии")])
    w, opened, alerts = _watcher(source, assistant)

    res = await w.run()
    assert res is None and opened == []
    assert len(alerts) == 1 and "не залогинена" in alerts[0]
    assert len(assistant.calls) == 1  # после фатального исхода не долбим дальше


def test_format_open_message_contains_essentials():
    msg = format_open_message(_result())
    assert "🖥 Окно открыто: Серёжа" in msg
    assert "выбери место" in msg.lower()
    assert "свободно 3 мест" in msg
    assert "spa.profticket.ru/customer/54/shows/170/8349/" in msg
