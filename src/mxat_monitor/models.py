"""Доменные модели. Все datetime — в UTC (ТЗ §8); конвертация в Europe/Moscow — на границе I/O."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class ShowStatus(str, Enum):
    """Компактный статус показа (ТЗ F5). Значение = имя статуса из ТЗ."""

    NOT_ON_SALE = "НЕ_В_ПРОДАЖЕ"          # продажи на показ ещё не открыты
    OPEN_INTEREST = "ОТКРЫТО_ЕСТЬ_ИНТЕРЕС"  # идут продажи, есть места по критерию
    OPEN_NO_INTEREST = "ОТКРЫТО_НЕТ_ИНТЕРЕС"  # идут, мест по критерию нет, но другие есть
    OPEN_EMPTY = "ОТКРЫТО_ПУСТО"          # идут, мест нет вообще (аншлаг) — ждём возвратов
    UNAVAILABLE = "НЕДОСТУПНО"            # запрос наличия не ответил (ошибка)

    @property
    def is_open(self) -> bool:
        return self in (
            ShowStatus.OPEN_INTEREST,
            ShowStatus.OPEN_NO_INTEREST,
            ShowStatus.OPEN_EMPTY,
        )


class EventType(str, Enum):
    """Тип события детектора (ТЗ F6)."""

    SALES_OPENED = "продажи_открылись"
    SEATS_APPEARED = "появились_места"


@dataclass(frozen=True)
class Snapshot:
    """Снимок наличия одного показа на момент опроса (ТЗ F2/F5)."""

    show_id: str
    event_id: str
    status: ShowStatus
    free_count: int
    min_price: int
    max_price: int
    show_name: str = ""
    begin_date_utc: datetime | None = None
    is_premiere: bool = False
    scene: str = ""


@dataclass(frozen=True)
class Event:
    """Событие детектора — то, из чего рождается уведомление (ТЗ F6/F7)."""

    type: EventType
    show_id: str
    event_id: str
    free_count: int
    has_interest: bool  # переход НЕ_В_ПРОДАЖЕ→ОТКРЫТО_ЕСТЬ_ИНТЕРЕС несёт этот признак


@dataclass
class Goal:
    """Цель/подписка пользователя (ТЗ F3)."""

    id: int
    chat_id: int
    show_id: str
    show_name: str
    criterion: str = "any"  # MVP: «любое место»
    active: bool = True


@dataclass
class Watch:
    """Наблюдаемая единица: показ в рамках цели (ТЗ F4). T0 — момент старта продаж, может быть null."""

    goal_id: int
    show_id: str
    event_id: str
    begin_date_utc: datetime | None = None
    t0_utc: datetime | None = None


@dataclass
class StoredState:
    """Последний сохранённый снимок/статус показа + состояние анти-дребезга (ТЗ §8)."""

    status: ShowStatus
    free_count: int
    last_event_type: EventType | None = None
    last_event_at_utc: datetime | None = None


@dataclass
class OutboxItem:
    """Запись исходящей очереди уведомлений (ТЗ F7)."""

    id: int
    dedup_key: str
    chat_id: int
    text: str
    created_at_utc: datetime
    attempts: int = 0
    delivered_at_utc: datetime | None = None
