"""Планировщик опроса (ТЗ F4). Чистый расчёт интервала `compute_interval` (табличные тесты)
+ асинхронный цикл опроса с потолком темпа и разносом показов во времени."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from .config import DetectorConfig, TempoConfig
from .detector import advance_state, detect
from .models import Event, Snapshot, Watch
from .sources.base import AvailabilitySource, RateLimited, SignatureRejected
from .storage import Storage

log = logging.getLogger("mxat.scheduler")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def compute_interval(
    now: datetime,
    *,
    t0_utc: datetime | None,
    begin_date_utc: datetime | None,
    tempo: TempoConfig,
    consecutive_429: int = 0,
) -> float:
    """Интервал dt (сек) до следующего опроса показа.

    Фон (dt_bg) вне окон; учащение до dt_min в окне открытия [T0−Δ, T0+W] (сценарий а) и в
    финальной фазе перед датой показа (сценарий б, возвраты). На 429 — экспоненциальный рост dt
    (отступление), не распараллеливание.
    """
    ts = now.timestamp()
    in_open_window = (
        t0_utc is not None
        and (t0_utc.timestamp() - tempo.pre_window_s) <= ts <= (t0_utc.timestamp() + tempo.post_window_s)
    )
    in_final_phase = (
        begin_date_utc is not None
        and (begin_date_utc.timestamp() - tempo.final_phase_s) <= ts <= begin_date_utc.timestamp()
    )
    base = tempo.dt_min_s if (in_open_window or in_final_phase) else tempo.dt_bg_s

    if consecutive_429 > 0:
        return min(base * (tempo.backoff_factor ** consecutive_429), tempo.backoff_max_s)
    return base


class RateLimiter:
    """Потолок темпа с одного адреса: минимальный зазор между запросами (ТЗ §7)."""

    def __init__(self, rate_cap_per_min: float) -> None:
        self._min_spacing = 60.0 / rate_cap_per_min if rate_cap_per_min > 0 else 0.0
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def acquire(self) -> None:
        async with self._lock:
            loop = asyncio.get_running_loop()
            wait = self._last + self._min_spacing - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = loop.time()


# on_event(event, watch, snapshot) — обычно постановка уведомления в очередь.
OnEvent = Callable[[Event, Watch, Snapshot], Awaitable[None]]


class Poller:
    """Опросчик + цикл планировщика. Один логический поток опроса; параллелизм против лимита
    площадки не наращивается (ТЗ F5/F4)."""

    def __init__(
        self,
        source: AvailabilitySource,
        storage: Storage,
        tempo: TempoConfig,
        detector_cfg: DetectorConfig,
        on_event: OnEvent,
        *,
        on_signature_rejected: Callable[[Exception], Awaitable[None]] | None = None,
        on_rate_limited: Callable[[Watch, int], Awaitable[None]] | None = None,
        heartbeat: Callable[[], None] | None = None,
        tick_s: float = 1.0,
    ) -> None:
        self._source = source
        self._storage = storage
        self._tempo = tempo
        self._cfg = detector_cfg
        self._on_event = on_event
        self._on_sig = on_signature_rejected
        self._on_429 = on_rate_limited
        self._heartbeat = heartbeat
        self._tick = tick_s
        self._limiter = RateLimiter(tempo.rate_cap_per_min)
        self._next_due: dict[str, float] = {}
        self._cons429: dict[str, int] = {}
        self._stopped = False

    async def poll_watch(self, w: Watch, now: datetime | None = None) -> Event | None:
        """Опросить один показ, обновить состояние (ДО события, ТЗ §8), вернуть событие или None.

        Поднимает RateLimited/SignatureRejected наверх — реакцией ведает вызывающий цикл."""
        now = now or _utcnow()
        await self._limiter.acquire()
        snap = await self._source.poll_event(w.show_id, w.event_id, "any")

        prev = await self._storage.get_state(w.event_id)
        event = detect(
            prev, snap, now,
            seats_threshold=self._cfg.seats_threshold,
            repeat_min_interval_s=self._cfg.repeat_min_interval_s,
        )
        # Персистентность на КАЖДОМ опросе, до генерации события (ТЗ §8).
        new_state = advance_state(prev, snap, event, now)
        if new_state is not None:
            await self._storage.save_state(w.event_id, w.show_id, new_state)
        log.info(
            "poll show=%s event=%s status=%s free=%s -> %s",
            w.show_id, w.event_id, snap.status.value, snap.free_count,
            event.type.value if event else "—",
        )
        if event is not None:
            await self._on_event(event, w, snap)
        return event

    async def sweep(self, now: datetime | None = None) -> None:
        """Один проход: опросить все показы, у которых наступил срок. Разнос — через лимитер."""
        now = now or _utcnow()
        watches = await self._storage.list_active_watches()
        for w in watches:
            if now.timestamp() < self._next_due.get(w.event_id, 0.0):
                continue
            try:
                await self.poll_watch(w, now)
                self._cons429[w.event_id] = 0
            except RateLimited:
                n = self._cons429.get(w.event_id, 0) + 1
                self._cons429[w.event_id] = n
                log.warning("429 show=%s event=%s, отступление #%s", w.show_id, w.event_id, n)
                if self._on_429:
                    await self._on_429(w, n)
            except SignatureRejected as exc:
                log.error("Отклонение по подписи клиента: %s — останавливаю опрос (ТЗ §2)", exc)
                if self._on_sig:
                    await self._on_sig(exc)
                self._stopped = True
                return
            finally:
                if self._heartbeat:
                    self._heartbeat()
            dt = compute_interval(
                now, t0_utc=w.t0_utc, begin_date_utc=w.begin_date_utc,
                tempo=self._tempo, consecutive_429=self._cons429.get(w.event_id, 0),
            )
            self._next_due[w.event_id] = now.timestamp() + dt

    async def run(self) -> None:
        """Бесконечный цикл планировщика — задача в TaskGroup (ТЗ §9).

        Сигнал «жив» systemd-сторожу шлётся на КАЖДОМ тике, а не только при опросе: в фоновой
        фазе показ опрашивается раз в 5–15 мин, что заведомо больше WatchdogSec."""
        while not self._stopped:
            if self._heartbeat:
                self._heartbeat()
            await self.sweep()
            await asyncio.sleep(self._tick)
