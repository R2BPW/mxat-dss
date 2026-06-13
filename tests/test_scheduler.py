"""Табличные тесты расчёта интервала (ТЗ F4, §8): фазы, границы вокруг T0, отступление на 429."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from mxat_monitor.config import TempoConfig
from mxat_monitor.scheduler import compute_interval

TEMPO = TempoConfig(
    dt_bg_s=600.0,
    dt_min_s=25.0,
    pre_window_s=600.0,    # Δ = 10 мин
    post_window_s=1800.0,  # W = 30 мин
    final_phase_s=172800.0,  # 2 суток
    rate_cap_per_min=12.0,
    backoff_factor=2.0,
    backoff_max_s=3600.0,
)

T0 = datetime(2026, 6, 11, 12, 0, 0, tzinfo=timezone.utc)
BEGIN = datetime(2026, 6, 20, 16, 0, 0, tzinfo=timezone.utc)


def ci(now: datetime, *, t0=None, begin=None, c429=0) -> float:
    return compute_interval(now, t0_utc=t0, begin_date_utc=begin, tempo=TEMPO, consecutive_429=c429)


# ---- Сценарий (а): T0 известен ----
@pytest.mark.parametrize(
    "offset_s, expected",
    [
        (-3600, 600.0),   # за час до окна — фон
        (-601, 600.0),    # на секунду раньше предокна — ещё фон
        (-600, 25.0),     # ровно T0−Δ — окно началось (граница включительно)
        (0, 25.0),        # ровно T0 — окно
        (1800, 25.0),     # ровно T0+W — последняя секунда окна
        (1801, 600.0),    # на секунду позже постокна — снова фон
    ],
)
def test_open_window_boundaries(offset_s: int, expected: float) -> None:
    assert ci(T0 + timedelta(seconds=offset_s), t0=T0) == expected


def test_t0_null_is_background() -> None:
    assert ci(T0, t0=None) == 600.0


# ---- Сценарий (б): финальная фаза перед датой показа ----
@pytest.mark.parametrize(
    "delta, expected",
    [
        (timedelta(days=3), 600.0),       # за 3 суток — фон
        (timedelta(seconds=172801), 600.0),  # на секунду раньше финальной фазы — фон
        (timedelta(seconds=172800), 25.0),   # ровно граница финальной фазы — учащение
        (timedelta(hours=12), 25.0),      # внутри финальной фазы
        (timedelta(0), 25.0),             # ровно момент показа — последняя секунда фазы
    ],
)
def test_final_phase_boundaries(delta: timedelta, expected: float) -> None:
    assert ci(BEGIN - delta, begin=BEGIN) == expected


def test_after_show_is_background() -> None:
    assert ci(BEGIN + timedelta(seconds=1), begin=BEGIN) == 600.0


# ---- 429: экспоненциальное отступление, не параллелизм ----
@pytest.mark.parametrize(
    "c429, expected",
    [
        (1, 1200.0),   # 600 * 2^1
        (2, 2400.0),   # 600 * 2^2
        (3, 3600.0),   # 600 * 2^3 = 4800 → капнуто backoff_max
        (10, 3600.0),  # давно капнуто
    ],
)
def test_backoff_grows_and_caps(c429: int, expected: float) -> None:
    # Вне окон базой служит фон 600.
    assert ci(T0 - timedelta(hours=2), t0=T0, c429=c429) == expected


def test_backoff_applies_to_window_base_too() -> None:
    # В окне открытия база dt_min=25, отступление умножает её.
    assert ci(T0, t0=T0, c429=1) == 50.0
