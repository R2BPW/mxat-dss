"""Подменный ассистент за тем же портом — для тестов наблюдателя (ТЗ §8). Без браузера.

Сценарий задаётся списком исходов: OpenResult (успех) или исключение порта. Каждый вызов
open() отдаёт следующий исход (последний повторяется), фиксируя число попыток.
"""

from __future__ import annotations

from .base import Assistant, BuyTarget, OpenResult


class FakeAssistant(Assistant):
    def __init__(self, outcomes: list) -> None:
        # outcomes: list[OpenResult | BaseException]; следующий по каждому open().
        self._outcomes = list(outcomes)
        self.calls: list[BuyTarget] = []
        self.closed = False

    async def open(self, target: BuyTarget) -> OpenResult:
        self.calls.append(target)
        i = min(len(self.calls) - 1, len(self._outcomes) - 1)
        outcome = self._outcomes[i]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def close(self) -> None:
        self.closed = True
