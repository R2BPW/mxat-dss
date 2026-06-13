"""Раннер ассистента покупки для РОССИЙСКОГО узла.

Опрашивает один целевой показ; как только под критерий появляются места — открывает
подготовленный залогиненный браузер на странице показа и шлёт в Telegram «окно открыто,
свободно N мест». Выбор места, проверку «я не робот» и оплату делает человек сам (§2).

ВКЛЮЧЕНО только при [assist].enabled = true в config.toml. Перед боем — разовый ручной
логин в профиль user_data_dir.

  python assist_run.py --config config.toml
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import tomllib
from pathlib import Path

import httpx

from mxat_monitor.assist.base import BuyTarget
from mxat_monitor.assist.browser import PlaywrightAssistant
from mxat_monitor.assist.watcher import AssistWatcher, format_open_message
from mxat_monitor.sources.profticket import ProfTicketSource

log = logging.getLogger("mxat.assist.run")


def _telegram_sender(token: str, chat_id: int):
    async def send(text: str) -> None:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": text, "disable_web_page_preview": False},
            )
            resp.raise_for_status()
    return send


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.toml")
    args = ap.parse_args()

    data = tomllib.loads(Path(args.config).read_text("utf-8"))
    a = data.get("assist", {})
    if not a.get("enabled"):
        raise SystemExit("assist.enabled = false — ассистент выключен в конфиге.")
    if not a.get("show_id") or not a.get("event_id"):
        raise SystemExit("assist.show_id / assist.event_id не заданы — нет цели.")

    src_cfg = data["source"]
    tg_cfg = data["telegram"]
    token = os.environ.get("BOT_TOKEN") or tg_cfg["bot_token"]
    chat_id = int(os.environ.get("CHAT_ID") or tg_cfg["allowed_chat_ids"][0])
    company_id = int(src_cfg["company_id"])
    # scheme — на v1-API с company в пути: .../api/v1/company/<id>/...
    v1_base = f"{src_cfg['base_url'].rstrip('/')}/v1/company/{company_id}"

    target = BuyTarget(
        show_id=str(a["show_id"]), event_id=str(a["event_id"]), chat_id=chat_id,
        criterion=str(a.get("criterion", "any")), max_price=int(a.get("max_price", 0)),
    )
    source = ProfTicketSource(src_cfg["base_url"], company_id, src_cfg["contact"])
    assistant = PlaywrightAssistant(
        os.path.expanduser(str(a.get("user_data_dir", "~/.mxat-profile"))),
        base_api_url=v1_base, company_id=company_id, contact=src_cfg["contact"],
        headed=bool(a.get("headed", True)),
    )
    send = _telegram_sender(token, chat_id)
    watcher = AssistWatcher(
        source, assistant, target,
        on_open=lambda res: send(format_open_message(res)),
        on_alert=send,
        poll_s=float(a.get("poll_s", 20)), window_s=float(a.get("window_s", 1800)),
        sleep=asyncio.sleep,
    )

    try:
        res = await watcher.run()
    finally:
        await source.close()

    if res is None:
        log.info("ассистент завершён без открытия (окно истекло или стоп).")
        await assistant.close()
        return

    # Окно открыто — браузер ДОЛЖЕН остаться для выбора места и оплаты человеком. Держим
    # процесс живым (иначе драйвер Playwright закроет окно). Выход — Ctrl-C после покупки.
    log.info("окно открыто — выбирай место и плати. Ctrl-C после покупки, чтобы закрыть.")
    try:
        await asyncio.Event().wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await assistant.close()


if __name__ == "__main__":
    asyncio.run(main())
