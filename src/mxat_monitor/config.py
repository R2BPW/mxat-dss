"""Загрузка и валидация конфигурации. Все параметры темпа — из файла, не из кода (ТЗ §7)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")


def to_utc(dt_msk_naive: datetime) -> datetime:
    """Момент, введённый в Europe/Moscow (наивный) → UTC (ТЗ §8, конвертация на границе)."""
    return dt_msk_naive.replace(tzinfo=MSK).astimezone(timezone.utc)


def to_msk(dt_utc: datetime) -> datetime:
    """UTC → Europe/Moscow для отображения."""
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    return dt_utc.astimezone(MSK)


@dataclass(frozen=True)
class SourceConfig:
    base_url: str
    company_id: int
    contact: str
    request_timeout_s: float


@dataclass(frozen=True)
class TelegramConfig:
    bot_token: str
    allowed_chat_ids: tuple[int, ...]


@dataclass(frozen=True)
class TempoConfig:
    dt_bg_s: float
    dt_min_s: float
    pre_window_s: float
    post_window_s: float
    final_phase_s: float
    rate_cap_per_min: float
    backoff_factor: float
    backoff_max_s: float


@dataclass(frozen=True)
class DetectorConfig:
    seats_threshold: int
    repeat_min_interval_s: float


@dataclass(frozen=True)
class NotifierConfig:
    send_backoff_base_s: float
    send_backoff_max_s: float


@dataclass(frozen=True)
class Config:
    source: SourceConfig
    telegram: TelegramConfig
    tempo: TempoConfig
    detector: DetectorConfig
    notifier: NotifierConfig
    db_path: str
    readiness_lead_s: float
    capacity_by_scene: dict[str, int]
    default_capacity: int


def parse_capacity(data: dict) -> tuple[dict[str, int], int]:
    """Из секции [capacity]: per-scene карта вместимостей и default (для индекса дефицита F1)."""
    cap = dict(data.get("capacity", {}))
    default = int(cap.pop("default", 740))
    by_scene = {str(k): int(v) for k, v in cap.items()}
    return by_scene, default


def load_config(path: str | Path) -> Config:
    """Прочитать config.toml и провалидировать обязательные поля."""
    data = tomllib.loads(Path(path).read_text("utf-8"))

    tg = data["telegram"]
    if not tg.get("bot_token") or tg["bot_token"] == "PUT_BOT_TOKEN_HERE":
        raise ValueError("telegram.bot_token не задан в конфиге")
    if not tg.get("allowed_chat_ids"):
        raise ValueError("telegram.allowed_chat_ids пуст — бот должен быть только для владельца (ТЗ §4)")

    src = data["source"]
    tempo = data["tempo"]
    det = data["detector"]
    notif = data["notifier"]
    cap_scene, cap_default = parse_capacity(data)

    return Config(
        source=SourceConfig(
            base_url=src["base_url"].rstrip("/"),
            company_id=int(src["company_id"]),
            contact=src["contact"],
            request_timeout_s=float(src.get("request_timeout_s", 15.0)),
        ),
        telegram=TelegramConfig(
            bot_token=tg["bot_token"],
            allowed_chat_ids=tuple(int(c) for c in tg["allowed_chat_ids"]),
        ),
        tempo=TempoConfig(
            dt_bg_s=float(tempo["dt_bg_s"]),
            dt_min_s=float(tempo["dt_min_s"]),
            pre_window_s=float(tempo["pre_window_s"]),
            post_window_s=float(tempo["post_window_s"]),
            final_phase_s=float(tempo["final_phase_s"]),
            rate_cap_per_min=float(tempo["rate_cap_per_min"]),
            backoff_factor=float(tempo["backoff_factor"]),
            backoff_max_s=float(tempo["backoff_max_s"]),
        ),
        detector=DetectorConfig(
            seats_threshold=int(det["seats_threshold"]),
            repeat_min_interval_s=float(det["repeat_min_interval_s"]),
        ),
        notifier=NotifierConfig(
            send_backoff_base_s=float(notif["send_backoff_base_s"]),
            send_backoff_max_s=float(notif["send_backoff_max_s"]),
        ),
        db_path=data["storage"]["db_path"],
        readiness_lead_s=float(data.get("reminder", {}).get("readiness_lead_s", 1800)),
        capacity_by_scene=cap_scene,
        default_capacity=cap_default,
    )
