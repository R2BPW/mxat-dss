"""Наблюдатель ассистента (RU-узел). Опрашивает один целевой показ в консервативном темпе;
как только под критерий появляются места — открывает подготовленный браузер на странице
показа через `Assistant` и зовёт `on_open` (человек выбирает место и платит). Бот не
выбирает, не бронирует и не платит (§2).

Исходы:
  • окно открыто  → on_open(result), стоп (цель достигнута);
  • OpenFailed    → повтор в пределах окна (навигация сорвалась);
  • NotLoggedIn   → on_alert, стоп (сессия не залогинена — вход вручную, §2).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from ..sources.base import AvailabilitySource
from .base import Assistant, BuyTarget, NotLoggedIn, OpenFailed, OpenResult

log = logging.getLogger("mxat.assist")

OpenedFn = Callable[[OpenResult], Awaitable[None]]
AlertFn = Callable[[str], Awaitable[None]]


def format_open_message(res: OpenResult) -> str:
    """Текст уведомления: окно открыто на странице показа, дальше — человек."""
    lines = [
        f"🖥 Окно открыто: {res.show_name or res.show_id}",
        "Места появились — выбери место и оплати в открытом браузере.",
    ]
    if res.note:
        lines.append(res.note)
    lines.append(res.checkout_url)
    return "\n".join(lines)


async def _noop_sleep(_seconds: float) -> None:
    return None


class AssistWatcher:
    def __init__(
        self,
        source: AvailabilitySource,
        assistant: Assistant,
        target: BuyTarget,
        *,
        on_open: OpenedFn,
        on_alert: AlertFn,
        threshold: int = 1,
        poll_s: float = 20.0,
        window_s: float = 1800.0,
        sleep: Callable[[float], Awaitable[None]] = None,
    ) -> None:
        self._source = source
        self._assistant = assistant
        self._target = target
        self._on_open = on_open
        self._on_alert = on_alert
        self._threshold = threshold
        self._poll_s = poll_s
        self._window_s = window_s
        # sleep инъектируется в тестах (мгновенная перемотка); в проде — asyncio.sleep.
        self._sleep = sleep or _noop_sleep

    async def run(self) -> OpenResult | None:
        """Цикл до открытия окна, исчерпания окна или фатального исхода. Возвращает результат
        при успехе, иначе None."""
        t = self._target
        elapsed = 0.0
        while elapsed <= self._window_s:
            snap = await self._source.poll_event(t.show_id, t.event_id, t.criterion)
            if snap.free_count >= self._threshold:
                done = await self._try_open(snap)
                if done is not None:
                    return done if isinstance(done, OpenResult) else None
            else:
                log.info("assist %s/%s: мест нет (free=%s), ждём", t.show_id, t.event_id, snap.free_count)
            await self._sleep(self._poll_s)
            elapsed += self._poll_s
        log.info("assist %s/%s: окно %.0fс истекло без открытия", t.show_id, t.event_id, self._window_s)
        return None

    async def _try_open(self, snap):
        """Одна попытка открыть окно. Возвращает OpenResult (успех, стоп), False (фатальный
        стоп) или None (продолжать опрос)."""
        t = self._target
        try:
            res = await self._assistant.open(t)
        except OpenFailed as exc:
            log.warning("assist %s/%s: открыть не вышло (%s) — повторим", t.show_id, t.event_id, exc)
            return None
        except NotLoggedIn as exc:
            log.error("assist %s/%s: сессия не залогинена (%s) — стоп, вход вручную (§2)",
                      t.show_id, t.event_id, exc)
            await self._on_alert(
                f"⛔️ Ассистент остановлен: сессия ProfTicket не залогинена ({exc}).\n"
                "Зайди в подготовленный браузер на RU-узле и авторизуйся."
            )
            return False
        log.info("assist %s/%s: окно открыто (free=%s)", t.show_id, t.event_id, snap.free_count)
        await self._on_open(res)
        return res
