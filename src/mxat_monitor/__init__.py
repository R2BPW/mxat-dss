"""Монитор-уведомитель билетов МХТ им. Чехова (ProfTicket → Telegram)."""

__version__ = "0.1.0"


def user_agent(contact: str) -> str:
    """Самоидентифицирующий User-Agent (ТЗ §2). Без браузерной маскировки."""
    return f"mxat-monitor/{__version__} (+{contact})"
