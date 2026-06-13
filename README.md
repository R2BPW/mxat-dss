# mxat-monitor

Монитор билетов МХТ им. Чехова: следит за наличием через публичный API ProfTicket
(организатор `54`) и уведомляет владельца в Telegram. **Покупку человек завершает сам** —
это инструмент «не проспать окно», а не бот-покупатель.

## Цель

Поймать переходы «продажи открылись» и «появились места» (возвраты на аншлагах) и сразу
прислать уведомление со ссылкой. Опрос — в консервативном темпе, честный `User-Agent`, без
имитации браузера и обхода очереди.

## Архитектура

```
sources/profticket → detector → scheduler → notifier → Telegram (bot)
                                     │
                                  storage (SQLite, очередь уведомлений)
```

- **sources/** — адаптер публичного API ProfTicket (порт `base.py`, фейк для тестов).
- **detector** — чистая классификация статусов показа и переходов.
- **scheduler** — темп опроса (фон / окно вокруг старта продаж / финальная фаза, backoff на 429).
- **notifier + storage** — доставка через исходящую очередь с дедупом, переживает рестарт.
- **bot** — Telegram-интерфейс (только для `allowed_chat_ids`).
- **assist/** _(опционально, RU-узел)_ — при появлении мест открывает залогиненный браузер на
  странице показа и шлёт сводку «свободно N мест»; выбор места, проверку «я не робот» и оплату
  делает человек. Полная авто-бронь не реализуется — упирается в антибот площадки.

Два узла (опционально): EU — монитор/уведомления, RU — `assist` (карта/сессия там же).

## Как запускать

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -e .
cp config.example.toml config.toml        # bot_token, allowed_chat_ids, contact

python -m mxat_monitor --once --config config.toml   # разовая проверка без бота
python -m mxat_monitor --config config.toml          # монитор + бот
```

systemd (EU-узел):

```bash
sudo cp deploy/mxat-monitor.service deploy/mxat-monitor-alert@.service /etc/systemd/system/
cp deploy/alert.env.example alert.env && chmod 600 alert.env   # BOT_TOKEN, CHAT_ID
sudo systemctl daemon-reload && sudo systemctl enable --now mxat-monitor
```

Ассистент (RU-узел, опционально):

```bash
pip install -e '.[assist]' && playwright install chromium
# config.toml: [assist] enabled=true, show_id/event_id; разовый логин в профиль user_data_dir
python assist_run.py --config config.toml
```

Тесты:

```bash
pip install -e '.[dev]' && pytest -q
```
