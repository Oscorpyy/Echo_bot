"""Shared logging, formatting, and environment helpers for ecobot."""

import logging
from pathlib import Path
import shutil


def setup_logging(level_name: str = "INFO") -> logging.Logger:
    """Configure application-wide logging and return the ecobot logger."""
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    return logging.getLogger("ecobot")


def split_message(text: str, max_length: int = 1900) -> list[str]:
    """Split text into chunks of at most `max_length` characters on clean boundaries."""
    if not text:
        return []
    if len(text) <= max_length:
        return [text]

    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= max_length:
            chunks.append(remaining)
            break

        split_idx = remaining.rfind("\n", 0, max_length)
        if split_idx == -1 or split_idx < max_length // 2:
            split_idx = remaining.rfind(" ", 0, max_length)
        if split_idx == -1 or split_idx < max_length // 2:
            split_idx = max_length

        chunk = remaining[:split_idx].rstrip()
        if chunk:
            chunks.append(chunk)
        remaining = remaining[split_idx:].lstrip()

    return chunks


def format_duration(total_seconds: float) -> str:
    """Format a duration in seconds as a human-readable string."""
    seconds_int = max(0, int(total_seconds))
    hours, remainder = divmod(seconds_int, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours > 0:
        return f"{hours}h {minutes}m {seconds}s"
    if minutes > 0:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def resolve_ffmpeg_executable(configured_path: str) -> str | None:
    """Return a usable ffmpeg executable path (system or bundled imageio-ffmpeg)."""
    candidate = Path(configured_path)
    if candidate.is_file():
        return str(candidate)

    system_ffmpeg = shutil.which(configured_path)
    if system_ffmpeg:
        return system_ffmpeg

    if configured_path == "ffmpeg":
        try:
            import imageio_ffmpeg

            bundled = imageio_ffmpeg.get_ffmpeg_exe()
            if bundled and Path(bundled).is_file():
                return bundled
        except Exception:
            return None

    return None
