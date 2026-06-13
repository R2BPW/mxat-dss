"""Точка сборки (ТЗ §9): owner событийного цикла. Бот, планировщик и нотифаер — равноправные
задачи в asyncio.TaskGroup (fail-fast внутри процесса; восстановление — перезапуском systemd).
SIGTERM (systemctl stop) → отмена задач, закрытие клиента и БД."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
import tomllib
from pathlib import Path

from . import watchdog
from .bot import MonitorBot
from .catalog import build_catalog
from .config import load_config, parse_capacity
from .notifier import Notifier
from .scheduler import Poller
from .sources.profticket import ProfTicketSource
from .storage import Storage

log = logging.getLogger("mxat.app")


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )


async def _smoke(config_path: str) -> None:
    """Одноразовый опрос живого каталога (без бота/токена) — проверка адаптера на реальных данных."""
    raw = tomllib.loads(Path(config_path).read_text("utf-8"))
    data = raw["source"]
    cap_scene, cap_default = parse_capacity(raw)
    source = ProfTicketSource(
        base_url=data["base_url"], company_id=int(data["company_id"]),
        contact=data["contact"], timeout_s=float(data.get("request_timeout_s", 15.0)),
    )
    try:
        cat = build_catalog(
            await source.list_catalog(), capacity_by_scene=cap_scene, default_capacity=cap_default
        )
        print(f"Каталог: {len(cat)} спектаклей\n")
        for s in cat[:15]:
            if s.sales_not_open:
                print(f"  ⏳ {s.show_name} — продажи не открыты")
            else:
                print(f"  {round((s.deficit_index or 0)*100):3d}%  {s.show_name}  (показов: {len(s.events)}, свободно {s.free_total})")
    finally:
        await source.close()


async def main() -> None:
    _setup_logging()
    parser = argparse.ArgumentParser(prog="mxat-monitor")
    parser.add_argument("--config", default="config.toml")
    parser.add_argument("--once", action="store_true", help="одноразовый опрос каталога и выход")
    args = parser.parse_args()

    if args.once:
        await _smoke(args.config)
        return

    cfg = load_config(args.config)
    storage = Storage(cfg.db_path)
    await storage.connect()
    source = ProfTicketSource(
        base_url=cfg.source.base_url, company_id=cfg.source.company_id,
        contact=cfg.source.contact, timeout_s=cfg.source.request_timeout_s,
    )
    bot = MonitorBot(
        cfg.telegram.bot_token, cfg.telegram.allowed_chat_ids, source, storage,
        capacity_by_scene=cfg.capacity_by_scene, default_capacity=cfg.default_capacity,
    )
    notifier = Notifier(
        storage, bot.send, cfg.source.company_id, cfg.notifier,
        repeat_window_s=cfg.detector.repeat_min_interval_s,
    )

    async def on_event(event, watch, snap) -> None:
        chat_id = await storage.get_goal_chat_id(watch.goal_id)
        if chat_id is not None:
            await notifier.enqueue_event(event, watch, snap, chat_id)

    async def on_signature_rejected(exc: Exception) -> None:
        for chat_id in cfg.telegram.allowed_chat_ids:
            try:
                await bot.send(
                    chat_id,
                    f"⛔️ ProfTicket отклоняет запросы по подписи клиента: {exc}\n"
                    "Опрос остановлен. Смена подписи — только вручную (ТЗ §2).",
                )
            except Exception:  # noqa: BLE001
                pass

    poller = Poller(
        source, storage, cfg.tempo, cfg.detector, on_event,
        on_signature_rejected=on_signature_rejected,
        heartbeat=watchdog.notify_alive,
    )

    # Алерт о старте/перезапуске шлёт сам процесс (ТЗ §8).
    for chat_id in cfg.telegram.allowed_chat_ids:
        try:
            await bot.send(chat_id, "♻️ Монитор билетов МХТ запущен.")
        except Exception:  # noqa: BLE001
            log.warning("не удалось отправить стартовый алерт в %s", chat_id)

    watchdog.ready()

    async def _run_group() -> None:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(bot.run(), name="bot")
            tg.create_task(poller.run(), name="poller")
            tg.create_task(notifier.run(), name="notifier")

    group_task = asyncio.create_task(_run_group())
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, group_task.cancel)

    try:
        await group_task
    except asyncio.CancelledError:
        log.info("SIGTERM/SIGINT — штатное завершение")
    finally:
        await source.close()
        await bot.close()
        await storage.close()
