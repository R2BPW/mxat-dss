"""Табличные тесты детектора (ТЗ F6, §8 проверяемость): полный перебор переходов,
последовательности через НЕДОСТУПНО, анти-дребезг."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from mxat_monitor.detector import advance_state, detect
from mxat_monitor.models import EventType, ShowStatus, Snapshot, StoredState

S = ShowStatus
T0 = datetime(2026, 6, 11, 12, 0, 0, tzinfo=timezone.utc)

_FREE = {
    S.OPEN_INTEREST: 5,
    S.OPEN_NO_INTEREST: 3,
    S.OPEN_EMPTY: 0,
    S.NOT_ON_SALE: 0,
    S.UNAVAILABLE: 0,
}


def snap(status: ShowStatus, free: int | None = None) -> Snapshot:
    return Snapshot(
        show_id="384", event_id="8321", status=status,
        free_count=_FREE[status] if free is None else free,
        min_price=0, max_price=0,
    )


def state(status: ShowStatus, free: int | None = None) -> StoredState:
    return StoredState(status=status, free_count=_FREE[status] if free is None else free)


# Ожидаемый тип события для (prev_status, cur_status); отсутствие ключа ⇒ None.
EXPECTED: dict[tuple[ShowStatus, ShowStatus], EventType] = {
    (S.NOT_ON_SALE, S.OPEN_INTEREST): EventType.SALES_OPENED,
    (S.NOT_ON_SALE, S.OPEN_NO_INTEREST): EventType.SALES_OPENED,
    (S.NOT_ON_SALE, S.OPEN_EMPTY): EventType.SALES_OPENED,
    (S.OPEN_EMPTY, S.OPEN_INTEREST): EventType.SEATS_APPEARED,
    (S.OPEN_NO_INTEREST, S.OPEN_INTEREST): EventType.SEATS_APPEARED,
}

ALL = list(S)


@pytest.mark.parametrize("prev_status", ALL)
@pytest.mark.parametrize("cur_status", ALL)
def test_full_transition_matrix(prev_status: ShowStatus, cur_status: ShowStatus) -> None:
    ev = detect(state(prev_status), snap(cur_status), T0)
    expected = EXPECTED.get((prev_status, cur_status))
    # Переходы из НЕДОСТУПНО и в НЕДОСТУПНО не дают пользовательских событий.
    if prev_status == S.UNAVAILABLE or cur_status == S.UNAVAILABLE:
        expected = None
    if expected is None:
        assert ev is None, f"{prev_status.value}→{cur_status.value} должен быть без события"
    else:
        assert ev is not None and ev.type == expected, f"{prev_status.value}→{cur_status.value}"


def test_sales_opened_to_interest_carries_flag_and_absorbs_seats() -> None:
    """НЕ_В_ПРОДАЖЕ→ОТКРЫТО_ЕСТЬ_ИНТЕРЕС: одно событие продажи_открылись с признаком интереса."""
    ev = detect(state(S.NOT_ON_SALE), snap(S.OPEN_INTEREST), T0)
    assert ev is not None
    assert ev.type == EventType.SALES_OPENED
    assert ev.has_interest is True
    assert ev.free_count == 5


def test_sales_opened_to_empty_has_no_interest() -> None:
    ev = detect(state(S.NOT_ON_SALE), snap(S.OPEN_EMPTY), T0)
    assert ev is not None and ev.type == EventType.SALES_OPENED and ev.has_interest is False


@pytest.mark.parametrize("cur_status", ALL)
def test_first_poll_seeds_without_event(cur_status: ShowStatus) -> None:
    assert detect(None, snap(cur_status), T0) is None


def test_sequence_through_unavailable_preserves_baseline() -> None:
    """НЕ_В_ПРОДАЖЕ → НЕДОСТУПНО → ОТКРЫТО_ЕСТЬ_ИНТЕРЕС ⇒ продажи_открылись (поздно, но не теряется)."""
    st = state(S.NOT_ON_SALE)
    # Опрос упал: НЕДОСТУПНО — нет события, базовая линия не трогается.
    cur = snap(S.UNAVAILABLE)
    assert detect(st, cur, T0) is None
    assert advance_state(st, cur, None, T0) is None  # сохранять нечего, prev остаётся НЕ_В_ПРОДАЖЕ
    # Следующий опрос видит открытие — сравнивается всё ещё с НЕ_В_ПРОДАЖЕ.
    cur2 = snap(S.OPEN_INTEREST)
    ev = detect(st, cur2, T0 + timedelta(minutes=1))
    assert ev is not None and ev.type == EventType.SALES_OPENED


def test_seats_threshold_blocks_below_minimum() -> None:
    prev = state(S.OPEN_EMPTY)
    assert detect(prev, snap(S.OPEN_INTEREST, free=1), T0, seats_threshold=2) is None
    ev = detect(prev, snap(S.OPEN_INTEREST, free=2), T0, seats_threshold=2)
    assert ev is not None and ev.type == EventType.SEATS_APPEARED


def test_repeat_debounce_suppresses_within_interval() -> None:
    prev = StoredState(
        status=S.OPEN_EMPTY, free_count=0,
        last_event_type=EventType.SEATS_APPEARED, last_event_at_utc=T0,
    )
    # Через 5 минут (< 10) — подавлено.
    assert detect(prev, snap(S.OPEN_INTEREST), T0 + timedelta(minutes=5), repeat_min_interval_s=600) is None
    # Через 11 минут — разрешено.
    ev = detect(prev, snap(S.OPEN_INTEREST), T0 + timedelta(minutes=11), repeat_min_interval_s=600)
    assert ev is not None and ev.type == EventType.SEATS_APPEARED


def test_seats_reappear_requires_return_to_no_interest() -> None:
    """Повторное «появились_места» — только после возврата в состояние без интереса и нового перехода."""
    # Уже в интересе, остаёмся в интересе → ничего.
    assert detect(state(S.OPEN_INTEREST), snap(S.OPEN_INTEREST), T0) is None
    # Ушли в пусто (не событие) → вернулись в интерес (событие).
    assert detect(state(S.OPEN_INTEREST), snap(S.OPEN_EMPTY), T0) is None
    ev = detect(state(S.OPEN_EMPTY), snap(S.OPEN_INTEREST), T0 + timedelta(hours=1))
    assert ev is not None and ev.type == EventType.SEATS_APPEARED


def test_advance_state_records_event_metadata() -> None:
    prev = state(S.OPEN_EMPTY)
    cur = snap(S.OPEN_INTEREST)
    ev = detect(prev, cur, T0)
    new = advance_state(prev, cur, ev, T0)
    assert new is not None
    assert new.status == S.OPEN_INTEREST
    assert new.last_event_type == EventType.SEATS_APPEARED
    assert new.last_event_at_utc == T0
