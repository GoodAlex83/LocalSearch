"""Human-readable duration helpers."""

from __future__ import annotations


def format_duration(seconds: float | int | None) -> str:
    """Ukrainian-friendly short duration, e.g. '3 хв 20 с', '~1 год 5 хв'."""
    if seconds is None:
        return "—"
    try:
        total = int(max(0, float(seconds)))
    except (TypeError, ValueError):
        return "—"

    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        if minutes:
            return f"{hours} год {minutes} хв"
        return f"{hours} год"
    if minutes > 0:
        if minutes >= 10 or secs == 0:
            return f"{minutes} хв"
        return f"{minutes} хв {secs} с"
    return f"{secs} с"


def format_rate(files_per_sec: float | None) -> str:
    if files_per_sec is None or files_per_sec <= 0:
        return "—"
    if files_per_sec >= 100:
        return f"{files_per_sec:.0f} файл/с"
    if files_per_sec >= 10:
        return f"{files_per_sec:.1f} файл/с"
    return f"{files_per_sec:.2f} файл/с"
