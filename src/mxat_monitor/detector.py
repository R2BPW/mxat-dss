"""Детектор перехода (ТЗ F6). Чистые функции — без I/O, без памяти процесса.

Сравнивает текущий снимок с последним СОХРАНЁННЫМ состоянием показа (восстановленным
из хранилища), генерирует событие на нужных переходах. Покрывается табличными тестами.

Переходы (ТЗ F6):
  НЕ_В_ПРОДАЖЕ → ОТКРЫТО_* (кроме НЕДОСТУПНО)              ⇒ продажи_открылись
      переход сразу в ОТКРЫТО_ЕСТЬ_ИНТЕРЕС несёт признак интереса и поглощает
      «появились_места» (один переход — одно событие).
  {ОТКРЫТО_ПУСТО, ОТКРЫТО_НЕТ_ИНТЕРЕС} → ОТКРЫТО_ЕСТЬ_ИНТЕРЕС ⇒ появились_места
  НЕДОСТУПНО — не событие для пользователя (сторож/лог), и НЕ сбрасывает базовую линию.
"""

from __future__ import annotations

from datetime import datetime

from .models import Event, EventType, ShowStatus, Snapshot, StoredState

_NO_INTEREST = (ShowStatus.OPEN_EMPTY, ShowStatus.OPEN_NO_INTEREST)


def detect(
    prev: StoredState | None,
    cur: Snapshot,
    now: datetime,
    *,
    seats_threshold: int = 1,
    repeat_min_interval_s: float = 600.0,
) -> Event | None:
    """Вернуть событие перехода или None.

    `prev` — последнее сохранённое состояние показа (None, если показ ещё не наблюдался).
    Первый опрос только засевает состояние и события не даёт (текущее наличие пользователь
    уже видел при создании цели). Анти-дребезг: порог мест и минимальный интервал между
    повторными событиями одного типа.
    """
    # Ошибка запроса — не информация о наличии: ни события, ни сравнения.
    if cur.status == ShowStatus.UNAVAILABLE:
        return None
    # Нет базовой линии (новый показ или прошлый снимок был НЕДОСТУПНО) — только засев.
    if prev is None or prev.status == ShowStatus.UNAVAILABLE:
        return None
    if prev.status == cur.status:
        return None

    candidate: Event | None = None

    if prev.status == ShowStatus.NOT_ON_SALE and cur.status.is_open:
        has_interest = cur.status == ShowStatus.OPEN_INTEREST
        candidate = Event(
            type=EventType.SALES_OPENED,
            show_id=cur.show_id,
            event_id=cur.event_id,
            free_count=cur.free_count,
            has_interest=has_interest,
        )
    elif prev.status in _NO_INTEREST and cur.status == ShowStatus.OPEN_INTEREST:
        if cur.free_count < seats_threshold:
            return None
        candidate = Event(
            type=EventType.SEATS_APPEARED,
            show_id=cur.show_id,
            event_id=cur.event_id,
            free_count=cur.free_count,
            has_interest=True,
        )

    if candidate is None:
        return None

    # Гашение мигания: повтор события того же типа не раньше repeat_min_interval_s.
    if (
        prev.last_event_type == candidate.type
        and prev.last_event_at_utc is not None
        and (now - prev.last_event_at_utc).total_seconds() < repeat_min_interval_s
    ):
        return None

    return candidate


def advance_state(
    prev: StoredState | None,
    cur: Snapshot,
    event: Event | None,
    now: datetime,
) -> StoredState | None:
    """Состояние, которое надо сохранить после опроса. None ⇒ базовую линию не трогать.

    НЕДОСТУПНО не перетирает последний реальный статус — иначе теряется база для перехода
    через ошибку (ТЗ §8: последовательность ...→НЕДОСТУПНО→... обнаруживается, не теряется).
    """
    if cur.status == ShowStatus.UNAVAILABLE:
        return None
    new = StoredState(
        status=cur.status,
        free_count=cur.free_count,
        last_event_type=prev.last_event_type if prev else None,
        last_event_at_utc=prev.last_event_at_utc if prev else None,
    )
    if event is not None:
        new.last_event_type = event.type
        new.last_event_at_utc = now
    return new
