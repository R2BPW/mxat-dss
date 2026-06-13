"""Telegram-бот (ТЗ §4) — единый интерфейс управления и уведомлений (aiogram v3).

Доступ только для разрешённых chat_id (ТЗ §4): прочие игнорируются. Команды: /top, /celi,
/status; выбор показов кнопками-флажками и включение автозапроса.
"""

from __future__ import annotations

import logging

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import BaseFilter, Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from .catalog import CatalogShow, build_catalog
from .config import to_msk
from .models import ShowStatus, Watch
from .sources.base import AvailabilitySource
from .storage import Storage

log = logging.getLogger("mxat.bot")

_STATUS_EMOJI = {
    ShowStatus.OPEN_INTEREST: "🟢",
    ShowStatus.OPEN_NO_INTEREST: "🟡",
    ShowStatus.OPEN_EMPTY: "🔴",
    ShowStatus.NOT_ON_SALE: "⏳",
    ShowStatus.UNAVAILABLE: "⚠️",
}


class Allowlist(BaseFilter):
    """Пропускает только владельца (ТЗ §4)."""

    def __init__(self, allowed: tuple[int, ...]) -> None:
        self._allowed = set(allowed)

    async def __call__(self, event: Message | CallbackQuery) -> bool:
        chat_id = event.chat.id if isinstance(event, Message) else event.message.chat.id
        return chat_id in self._allowed


class MonitorBot:
    def __init__(
        self,
        token: str,
        allowed_chat_ids: tuple[int, ...],
        source: AvailabilitySource,
        storage: Storage,
        *,
        capacity_by_scene: dict[str, int] | None = None,
        default_capacity: int | None = None,
    ) -> None:
        self.bot = Bot(token)
        self._dp = Dispatcher()
        self._source = source
        self._storage = storage
        self._cap_scene = capacity_by_scene or {}
        self._cap_default = default_capacity
        self._catalog: list[CatalogShow] = []
        # chat_id -> show_id -> set(event_id) — транзиентный выбор показов перед автозапросом.
        self._selection: dict[int, dict[str, set[str]]] = {}

        router = Router()
        router.message.filter(Allowlist(allowed_chat_ids))
        router.callback_query.filter(Allowlist(allowed_chat_ids))
        self._wire(router)
        self._dp.include_router(router)

    # ---- запуск ----------------------------------------------------------
    async def run(self) -> None:
        """Длинные опросы getUpdates — задача в TaskGroup (ТЗ §9)."""
        await self.bot.delete_webhook(drop_pending_updates=True)
        await self._dp.start_polling(self.bot, handle_signals=False)

    async def send(self, chat_id: int, text: str) -> None:
        """Доставка одного сообщения — используется нотифаером (бросает при неудаче)."""
        await self.bot.send_message(chat_id, text, disable_web_page_preview=False)

    # ---- каталог ---------------------------------------------------------
    async def _refresh_catalog(self) -> list[CatalogShow]:
        self._catalog = build_catalog(
            await self._source.list_catalog(),
            capacity_by_scene=self._cap_scene,
            default_capacity=self._cap_default,
        )
        return self._catalog

    def _find_show(self, show_id: str) -> CatalogShow | None:
        return next((s for s in self._catalog if s.show_id == show_id), None)

    # ---- хендлеры --------------------------------------------------------
    def _wire(self, r: Router) -> None:
        @r.message(Command("start", "help"))
        async def _help(m: Message) -> None:
            await m.answer(
                "Монитор билетов МХТ.\n"
                "/top — ажиотажные спектакли\n"
                "/celi — активные цели\n"
                "Выберите спектакль → отметьте показы → включите автозапрос."
            )

        @r.message(Command("top"))
        async def _top(m: Message) -> None:
            await m.answer("Обновляю каталог…")
            cat = await self._refresh_catalog()
            await m.answer("Ажиотажные спектакли (по дефициту):", reply_markup=self._top_kb(cat))

        @r.callback_query(F.data == "top")
        async def _top_cb(c: CallbackQuery) -> None:
            cat = await self._refresh_catalog()
            await c.message.edit_text("Ажиотажные спектакли (по дефициту):", reply_markup=self._top_kb(cat))
            await c.answer()

        @r.callback_query(F.data.startswith("show:"))
        async def _show(c: CallbackQuery) -> None:
            show_id = c.data.split(":", 1)[1]
            if not self._find_show(show_id):
                await self._refresh_catalog()
            await c.message.edit_text(self._show_text(show_id), reply_markup=self._show_kb(c.message.chat.id, show_id))
            await c.answer()

        @r.callback_query(F.data.startswith("tog:"))
        async def _toggle(c: CallbackQuery) -> None:
            _, show_id, event_id = c.data.split(":", 2)
            sel = self._selection.setdefault(c.message.chat.id, {}).setdefault(show_id, set())
            sel.symmetric_difference_update({event_id})
            await c.message.edit_reply_markup(reply_markup=self._show_kb(c.message.chat.id, show_id))
            await c.answer("Отмечено" if event_id in sel else "Снято")

        @r.callback_query(F.data.startswith("arm:"))
        async def _arm(c: CallbackQuery) -> None:
            show_id = c.data.split(":", 1)[1]
            chat_id = c.message.chat.id
            sel = self._selection.get(chat_id, {}).get(show_id, set())
            if not sel:
                await c.answer("Сначала отметьте показы", show_alert=True)
                return
            n = await self._create_goal(chat_id, show_id, sel)
            sel.clear()
            await c.message.edit_text(f"Автозапрос включён по {n} показам. /celi — управление.")
            await c.answer("Автозапрос включён")

        @r.message(Command("celi"))
        async def _goals(m: Message) -> None:
            goals = await self._storage.list_goals(m.chat.id)
            if not goals:
                await m.answer("Активных целей нет. /top — выбрать спектакль.")
                return
            for g in goals:
                watches = [w for w in await self._storage.list_active_watches() if w.goal_id == g.id]
                state = "активна" if g.active else "на паузе"
                await m.answer(
                    f"Цель #{g.id}: {g.show_name} — {len(watches)} показов ({state})",
                    reply_markup=self._goal_kb(g.id, g.active),
                )

        @r.callback_query(F.data.startswith("gpause:"))
        async def _pause(c: CallbackQuery) -> None:
            gid = int(c.data.split(":", 1)[1])
            goals = {g.id: g for g in await self._storage.list_goals(c.message.chat.id)}
            g = goals.get(gid)
            if g:
                await self._storage.set_goal_active(gid, not g.active)
                await c.answer("Пауза" if g.active else "Возобновлено")
                await c.message.edit_reply_markup(reply_markup=self._goal_kb(gid, not g.active))

        @r.callback_query(F.data.startswith("gdel:"))
        async def _del(c: CallbackQuery) -> None:
            gid = int(c.data.split(":", 1)[1])
            await self._storage.delete_goal(gid)
            await c.message.edit_text(f"Цель #{gid} удалена.")
            await c.answer("Удалено")

        @r.callback_query(F.data.startswith("gstat:"))
        async def _gstat(c: CallbackQuery) -> None:
            gid = int(c.data.split(":", 1)[1])
            watches = [w for w in await self._storage.list_active_watches() if w.goal_id == gid]
            lines = [f"Статус цели #{gid} (свежий снимок):"]
            for w in watches:
                snap = await self._source.poll_event(w.show_id, w.event_id)
                when = to_msk(snap.begin_date_utc).strftime("%d.%m %H:%M") if snap.begin_date_utc else "—"
                lines.append(f"{_STATUS_EMOJI.get(snap.status, '•')} {when}: {snap.status.value}, мест {snap.free_count}")
            await c.message.answer("\n".join(lines))
            await c.answer()

    # ---- создание цели ---------------------------------------------------
    async def _create_goal(self, chat_id: int, show_id: str, event_ids: set[str]) -> int:
        show = self._find_show(show_id)
        name = show.show_name if show else show_id
        goal_id = await self._storage.add_goal(chat_id, show_id, name, criterion="any")
        events = {e.event_id: e for e in (show.events if show else [])}
        for eid in event_ids:
            ev = events.get(eid)
            await self._storage.add_watch(
                Watch(goal_id=goal_id, show_id=show_id, event_id=eid,
                      begin_date_utc=ev.begin_date_utc if ev else None, t0_utc=None)
            )
        return len(event_ids)

    # ---- клавиатуры/тексты ----------------------------------------------
    def _top_kb(self, cat: list[CatalogShow]) -> InlineKeyboardMarkup:
        rows = []
        for s in cat[:20]:
            if s.sales_not_open:
                label = f"⏳ {s.show_name} — продажи не открыты"
            else:
                star = "⭐️" if s.is_premiere else ""
                label = f"{star}{s.show_name} — дефицит {round((s.deficit_index or 0) * 100)}%"
            rows.append([InlineKeyboardButton(text=label, callback_data=f"show:{s.show_id}")])
        rows.append([InlineKeyboardButton(text="🔄 Обновить", callback_data="top")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def _show_text(self, show_id: str) -> str:
        s = self._find_show(show_id)
        if not s:
            return "Спектакль не найден, обновите /top."
        head = f"{s.show_name}" + (" ⭐️ Премьера" if s.is_premiere else "")
        return f"{head}\nОтметьте показы и включите автозапрос:"

    def _show_kb(self, chat_id: int, show_id: str) -> InlineKeyboardMarkup:
        s = self._find_show(show_id)
        sel = self._selection.get(chat_id, {}).get(show_id, set())
        rows = []
        for ev in sorted(s.events if s else [], key=lambda e: e.begin_date_utc or to_msk_min()):
            when = to_msk(ev.begin_date_utc).strftime("%d.%m %H:%M") if ev.begin_date_utc else "—"
            check = "✅" if ev.event_id in sel else "⬜️"
            emoji = _STATUS_EMOJI.get(ev.status, "•")
            label = f"{check} {emoji} {when} · мест {ev.free_count}"
            rows.append([InlineKeyboardButton(text=label, callback_data=f"tog:{show_id}:{ev.event_id}")])
        rows.append([InlineKeyboardButton(text="▶️ Включить автозапрос", callback_data=f"arm:{show_id}")])
        rows.append([InlineKeyboardButton(text="⬅️ К списку", callback_data="top")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    def _goal_kb(self, goal_id: int, active: bool) -> InlineKeyboardMarkup:
        toggle = "⏸ Пауза" if active else "▶️ Возобновить"
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="📊 Статус", callback_data=f"gstat:{goal_id}"),
            InlineKeyboardButton(text=toggle, callback_data=f"gpause:{goal_id}"),
            InlineKeyboardButton(text="🗑 Удалить", callback_data=f"gdel:{goal_id}"),
        ]])

    async def close(self) -> None:
        await self.bot.session.close()


def to_msk_min():
    from datetime import datetime, timezone
    return datetime.min.replace(tzinfo=timezone.utc)
