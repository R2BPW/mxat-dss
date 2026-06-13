"""Ассистент покупки на Playwright (RU-узел).

Когда на целевом показе появляются места, открывает подготовленный ЗАЛОГИНЕННЫЙ браузер
прямо на странице этого показа и выводит окно на передний план — человеку остаётся выбрать
место, пройти проверку «я не робот» и оплатить. Сколько мест свободно и от какой цены —
берётся из публичного JSON схемы (read-only) и кладётся в уведомление.

Сознательно НЕ делает за человека: не выбирает место, не кладёт в корзину, не платит, не
обходит проверку «я не робот». Полностью автоматическая бронь на ProfTicket упирается в
антибот-защиту площадки и не реализуется (ТЗ §2; см. README).
"""

from __future__ import annotations

import logging

from ..notifier import buy_url
from .base import AssistError, BuyTarget, NotLoggedIn, OpenFailed, OpenResult
from .scheme import SchemeClient, free_places

log = logging.getLogger("mxat.assist.browser")

# Маркер незалогиненной сессии на странице показа («Войти»/«Sign In»).
LOGIN_MARKER = "text=/Войти|Sign In/i"


class PlaywrightAssistant:
    """Реализация порта Assistant поверх Playwright. Headed persistent context: владелец
    один раз логинится в профиль руками, дальше окно переиспользуется. Окно НЕ закрывается
    после открытия показа (человек в нём же выбирает и платит)."""

    def __init__(
        self,
        user_data_dir: str,
        base_api_url: str,
        company_id: int,
        contact: str,
        *,
        headed: bool = True,
        nav_timeout_s: float = 30.0,
        require_login: bool = True,
    ) -> None:
        self._user_data_dir = user_data_dir
        self._company_id = company_id
        self._headed = headed
        self._nav_timeout_ms = int(nav_timeout_s * 1000)
        self._require_login = require_login
        self._scheme = SchemeClient(base_api_url, company_id, contact)
        self._pw = None
        self._ctx = None
        self._page = None

    async def _ensure_browser(self):
        if self._page is not None:
            return self._page
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:  # noqa: TRY003
            raise AssistError(
                "playwright не установлен. На RU-узле: pip install -e '.[assist]' && playwright install chromium"
            ) from exc
        self._pw = await async_playwright().start()
        self._ctx = await self._pw.chromium.launch_persistent_context(
            self._user_data_dir, headless=not self._headed
        )
        self._page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
        return self._page

    async def open(self, target: BuyTarget) -> OpenResult:
        page = await self._ensure_browser()
        url = buy_url(self._company_id, target.show_id, target.event_id)
        try:
            await page.goto(url, timeout=self._nav_timeout_ms, wait_until="domcontentloaded")
            await page.wait_for_timeout(4000)  # SPA дорисовывает страницу
        except Exception as exc:  # noqa: BLE001 — навигация сорвалась
            raise OpenFailed(f"не удалось открыть {url}: {exc}") from exc

        if self._require_login and await page.locator(LOGIN_MARKER).count() > 0:
            raise NotLoggedIn("на странице показа виден маркер незалогиненной сессии")

        try:
            await page.bring_to_front()
        except Exception:  # noqa: BLE001 — нет фокуса/headless: не критично
            pass

        # Сводка по свободным местам — чистое чтение публичной схемы.
        free_count, min_price, show_name = 0, 0, ""
        try:
            gid = await self._scheme.global_show_id(target.show_id, target.event_id)
            free = free_places(await self._scheme.places(gid, target.event_id), target.max_price)
            free_count = len(free)
            min_price = min((p.price for p in free), default=0)
        except Exception as exc:  # noqa: BLE001 — сводка необязательна, окно уже открыто
            log.warning("сводка по местам недоступна для %s/%s: %s", target.show_id, target.event_id, exc)

        note = f"свободно {free_count} мест" + (f", от {min_price} ₽" if min_price else "")
        log.info("assist: окно открыто %s/%s (%s)", target.show_id, target.event_id, note)
        return OpenResult(
            show_id=target.show_id, event_id=target.event_id, checkout_url=page.url,
            free_count=free_count, min_price=min_price, show_name=show_name, note=note,
        )

    async def close(self) -> None:
        await self._scheme.close()
        if self._ctx is not None:
            await self._ctx.close()
        if self._pw is not None:
            await self._pw.stop()
        self._ctx = self._pw = self._page = None
