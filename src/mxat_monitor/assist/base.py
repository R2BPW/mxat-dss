"""Порт ассистента покупки и его доменные типы.

Этот режим НЕ покупает и НЕ бронирует за человека (ТЗ §2): он лишь открывает
подготовленный браузер на странице нужного показа и сообщает, сколько мест свободно.
Выбор места, прохождение проверки «я не робот» и оплату делает человек сам в реальном
браузере. Полностью автоматическая бронь на ProfTicket упирается в антибот-защиту площадки
и сознательно не реализуется (см. README, раздел «Ассистент покупки»).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class AssistError(Exception):
    """Базовая ошибка ассистента."""


class NotLoggedIn(AssistError):
    """Сессия браузера не залогинена. Аналог отклонения по подписи у источника: ассистент
    останавливается и алертит владельца; вход в кабинет — только вручную (ТЗ §2)."""


class OpenFailed(AssistError):
    """Не удалось открыть страницу показа (навигация/таймаут). Нефатально — можно повторить."""


@dataclass(frozen=True)
class BuyTarget:
    """Целевой показ ассистента (ТЗ F3, расширение)."""

    show_id: str
    event_id: str
    chat_id: int
    criterion: str = "any"   # MVP: «любое место»
    max_price: int = 0       # 0 = без ограничения (используется в подсказке по цене)


@dataclass(frozen=True)
class OpenResult:
    """Итог работы ассистента: окно открыто на странице показа, сводка по свободным местам.
    `checkout_url` — куда смотрит браузер; место/оплату дальше делает человек."""

    show_id: str
    event_id: str
    checkout_url: str
    free_count: int = 0
    min_price: int = 0
    show_name: str = ""
    note: str = ""


@runtime_checkable
class Assistant(Protocol):
    async def open(self, target: BuyTarget) -> OpenResult:
        """Открыть подготовленный браузер на странице показа и вернуть сводку по местам.

        Бросает: NotLoggedIn — сессия не готова (стоп+алерт); OpenFailed — навигация сорвалась."""
        ...

    async def close(self) -> None:
        ...
