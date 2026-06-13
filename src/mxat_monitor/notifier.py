"""Уведомление через исходящую очередь (ТЗ F7, §8).

Событие сначала записывается в очередь (с дедупом по ключу), затем доставляется с повтором
до подтверждения Telegram и лишь потом помечается доставленным. Недоступность Telegram
задерживает уведомление, но не теряет; перезапуск процесса очередь переживает.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from .config import NotifierConfig, to_msk
from .models import Event, EventType, Snapshot, Watch
from .storage import Storage

log = logging.getLogger("mxat.notifier")

# send(chat_id, text) — доставка одного сообщения; бросает исключение при неудаче.
SendFn = Callable[[int, str], Awaitable[None]]


def buy_url(company_id: int, show_id: str, event_id: str) -> str:
    return f"https://spa.profticket.ru/customer/{company_id}/shows/{show_id}/{event_id}/"


class Notifier:
    def __init__(
        self,
        storage: Storage,
        send: SendFn,
        company_id: int,
        cfg: NotifierConfig,
        *,
        repeat_window_s: float = 600.0,
        tick_s: float = 2.0,
    ) -> None:
        self._storage = storage
        self._send = send
        self._company_id = company_id
        self._cfg = cfg
        self._repeat_window_s = repeat_window_s
        self._tick = tick_s
        self._fails = 0
        self._stopped = False

    def _dedup_key(self, event: Event, watch: Watch, now: datetime) -> str:
        """Ключ {цель, показ, тип, окно}. Окно — корзина времени; одно событие на окно."""
        if event.type == EventType.SALES_OPENED:
            window = "open"  # открытие — одноразовый переход
        else:
            window = str(int(now.timestamp() // self._repeat_window_s))
        return f"{watch.goal_id}:{event.event_id}:{event.type.value}:{window}"

    def _format(self, event: Event, watch: Watch, snap: Snapshot) -> str:
        when = snap.begin_date_utc or watch.begin_date_utc
        when_str = to_msk(when).strftime("%d.%m.%Y %H:%M (МСК)") if when else "дата уточняется"
        head = (
            "🟢 Продажи открылись" if event.type == EventType.SALES_OPENED else "🎟 Появились места"
        )
        lines = [
            f"{head}: {snap.show_name or watch.show_id}",
            f"Показ: {when_str}",
            f"Свободно мест: {event.free_count}",
        ]
        if snap.min_price or snap.max_price:
            lines.append(f"Цены: {snap.min_price}–{snap.max_price} ₽")
        if event.type == EventType.SALES_OPENED and not event.has_interest:
            lines.append("(мест по вашему критерию пока нет — но продажи стартовали)")
        lines.append(buy_url(self._company_id, watch.show_id, event.event_id))
        return "\n".join(lines)

    async def enqueue_event(
        self, event: Event, watch: Watch, snap: Snapshot, chat_id: int, now: datetime | None = None
    ) -> bool:
        """Поставить уведомление в очередь. Дедуп при постановке: повтор с тем же ключом игнорируется."""
        now = now or datetime.now(timezone.utc)
        key = self._dedup_key(event, watch, now)
        text = self._format(event, watch, snap)
        queued = await self._storage.enqueue(key, chat_id, text)
        if not queued:
            log.info("дубль уведомления %s — игнор", key)
        return queued

    async def drain_once(self) -> bool:
        """Один проход доставки. True, если все ожидающие отправлены (или их нет)."""
        pending = await self._storage.pending_outbox()
        for item in pending:
            try:
                await self._send(item.chat_id, item.text)
            except Exception as exc:  # noqa: BLE001 — любая ошибка доставки = повтор позже
                self._fails += 1
                await self._storage.bump_attempts(item.id)
                log.warning("доставка #%s не удалась (попытка %s): %s", item.id, item.attempts + 1, exc)
                return False  # отступаем и повторяем весь хвост на следующем проходе
            await self._storage.mark_delivered(item.id)
            self._fails = 0
        return True

    async def run(self) -> None:
        """Цикл доставки — задача в TaskGroup. Повтор с экспоненциальным отступлением."""
        while not self._stopped:
            ok = await self.drain_once()
            if ok:
                await asyncio.sleep(self._tick)
            else:
                delay = min(self._cfg.send_backoff_base_s * (2 ** (self._fails - 1)), self._cfg.send_backoff_max_s)
                await asyncio.sleep(delay)
