"""Configuration loading, Discord intents, and required permissions for ecobot."""

from dataclasses import dataclass
import os
from pathlib import Path

import discord
import dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = BASE_DIR / ".env"

PLACEHOLDER_TOKENS = {
    "",
    "your_discord_token_here",
    "votre_token_discord_ici",
}

REQUIRED_PERMISSIONS = discord.Permissions(
    view_channel=True,
    send_messages=True,
    embed_links=True,
    read_message_history=True,
    connect=True,
    speak=True,
    use_voice_activation=True,
    use_soundboard=True,
    use_external_sounds=True,
)


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    discord_token: str
    command_prefix: str = "!"
    log_level: str = "INFO"
    guild_id: int | None = None
    ffmpeg_path: str = "ffmpeg"
    voice_idle_timeout: int = 300
    tts_lang: str = "fr"
    voice_announce: bool = False


def _parse_optional_int(raw_value: str | None, var_name: str) -> int | None:
    if not raw_value or not raw_value.strip():
        return None
    try:
        return int(raw_value.strip())
    except ValueError as exc:
        raise ValueError(f"La variable {var_name} doit être un entier valide (reçu: {raw_value!r}).") from exc


def _parse_non_negative_int(raw_value: str | None, default: int, var_name: str) -> int:
    if not raw_value or not raw_value.strip():
        return default
    try:
        value = int(raw_value.strip())
    except ValueError as exc:
        raise ValueError(f"La variable {var_name} doit être un entier valide (reçu: {raw_value!r}).") from exc
    if value < 0:
        raise ValueError(f"La variable {var_name} ne peut pas être négative (reçu: {value}).")
    return value


def load_settings(*, require_token: bool = True) -> Settings:
    """Load configuration from `.env` and environment variables."""
    dotenv.load_dotenv(dotenv_path=ENV_PATH)

    token = (os.getenv("DISCORD_TOKEN") or "").strip()
    if require_token and token in PLACEHOLDER_TOKENS:
        raise ValueError(
            "La variable DISCORD_TOKEN n'est pas renseignée ou contient la valeur par défaut dans .env."
        )

    command_prefix = (os.getenv("COMMAND_PREFIX") or "!").strip() or "!"
    log_level = (os.getenv("LOG_LEVEL") or "INFO").strip().upper()
    guild_id = _parse_optional_int(os.getenv("GUILD_ID"), "GUILD_ID")
    ffmpeg_path = (os.getenv("FFMPEG_PATH") or "ffmpeg").strip() or "ffmpeg"
    voice_idle_timeout = _parse_non_negative_int(
        os.getenv("VOICE_IDLE_TIMEOUT"),
        default=300,
        var_name="VOICE_IDLE_TIMEOUT",
    )
    tts_lang = (os.getenv("TTS_LANG") or "fr").strip().lower() or "fr"
    voice_announce = (os.getenv("VOICE_ANNOUNCE") or "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "oui",
        "on",
    }

    return Settings(
        discord_token=token,
        command_prefix=command_prefix,
        log_level=log_level,
        guild_id=guild_id,
        ffmpeg_path=ffmpeg_path,
        voice_idle_timeout=voice_idle_timeout,
        tts_lang=tts_lang,
        voice_announce=voice_announce,
    )


def build_intents() -> discord.Intents:
    """Build Discord Gateway intents for text commands, message content, and voice."""
    intents = discord.Intents.default()
    intents.guilds = True
    intents.message_content = True
    intents.voice_states = True
    return intents
