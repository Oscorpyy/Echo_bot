"""Voice channel connection, TTS speech, DM voice routing, and FFmpeg playback for ecobot."""

import asyncio
from collections.abc import Callable
import ctypes.util
import logging
from pathlib import Path
import tempfile
import time
from typing import cast

import discord
from discord import app_commands
from discord.ext import commands
from gtts import gTTS

from ecobot.bot import EcoBot
from ecobot.config import BASE_DIR
from ecobot.utils import resolve_ffmpeg_executable

logger = logging.getLogger("ecobot.voice")

VoiceChannelType = discord.VoiceChannel | discord.StageChannel
MAX_TTS_LENGTH = 500
AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg", ".flac", ".m4a", ".opus", ".webm"}
DEFAULT_TTS_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("fr", "fr — Français"),
    ("en", "en — English"),
    ("es", "es — Español"),
    ("de", "de — Deutsch"),
    ("it", "it — Italiano"),
    ("pt", "pt — Português"),
    ("ja", "ja — 日本語"),
    ("ko", "ko — 한국어"),
    ("ar", "ar — العربية"),
    ("ru", "ru — Русский"),
    ("nl", "nl — Nederlands"),
    ("pl", "pl — Polski"),
    ("zh-CN", "zh-CN — 中文"),
)
DEFAULT_VOICE_SUGGESTIONS: tuple[str, ...] = (
    "bonjour",
    "salut tout le monde",
    "j'arrive",
    "à tout de suite",
)


def _ensure_opus_loaded() -> bool:
    """Ensure libopus is loaded from system libraries or bundled PyAV fallback."""
    if discord.opus.is_loaded():
        return True

    candidates: list[str] = []
    if found := ctypes.util.find_library("opus"):
        candidates.append(found)
    candidates.extend(["libopus.so.0", "libopus.so.1", "libopus.so"])

    try:
        import av

        av_pkg_dir = Path(av.__file__).resolve().parent
        for search_dir in (av_pkg_dir.parent / "av.libs", av_pkg_dir / ".dylibs", av_pkg_dir):
            if search_dir.is_dir():
                candidates.extend(str(p) for p in sorted(search_dir.glob("*opus*")) if p.is_file())
    except Exception:
        pass

    for candidate in candidates:
        try:
            discord.opus.load_opus(candidate)
            if discord.opus.is_loaded():
                return True
        except OSError:
            continue

    logger.warning("Impossible de charger libopus depuis le système ou PyAV.")
    return False


def _synthesize_tts_file(text: str, lang: str) -> Path:
    """Generate a temporary MP3 file for the given text using gTTS."""
    with tempfile.NamedTemporaryFile(prefix="ecobot_tts_", suffix=".mp3", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        gTTS(text=text, lang=lang).save(str(tmp_path))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


class VoiceCog(commands.Cog):
    """Manage voice channel lifecycle, TTS speech (/voice & DMs), and FFmpeg playback."""

    def __init__(self, bot: EcoBot) -> None:
        self.bot = bot
        self._idle_tasks: dict[int, asyncio.Task[None]] = {}
        self._playback_gen: dict[int, int] = {}
        self._default_sounds_cache: list[discord.SoundboardDefaultSound] | None = None
        self._recent_tts: list[str] = []

    def _record_tts(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned or len(cleaned) > 100:
            return
        if cleaned in self._recent_tts:
            self._recent_tts.remove(cleaned)
        self._recent_tts.insert(0, cleaned)
        del self._recent_tts[15:]

    @staticmethod
    def _discover_local_audio_files() -> list[str]:
        candidates: list[str] = []
        seen: set[Path] = set()
        for folder in (BASE_DIR / "sounds", BASE_DIR / "audio", BASE_DIR):
            if not folder.is_dir():
                continue
            for entry in sorted(folder.iterdir()):
                if entry.is_file() and entry.suffix.lower() in AUDIO_EXTENSIONS:
                    resolved = entry.resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        candidates.append(str(entry.relative_to(BASE_DIR)))
        return candidates

    async def cog_unload(self) -> None:
        for task in self._idle_tasks.values():
            task.cancel()
        self._idle_tasks.clear()

    def _cancel_idle_timer(self, guild_id: int) -> None:
        task = self._idle_tasks.pop(guild_id, None)
        if task is not None and not task.done():
            task.cancel()

    def _schedule_idle_disconnect(self, guild_id: int) -> None:
        timeout = self.bot.settings.voice_idle_timeout
        if timeout <= 0:
            return
        self._cancel_idle_timer(guild_id)

        async def _idle_worker() -> None:
            try:
                await asyncio.sleep(timeout)
                guild = self.bot.get_guild(guild_id)
                if guild is None:
                    return
                vc = cast(discord.VoiceClient | None, guild.voice_client)
                if vc is None or not vc.is_connected():
                    return
                if vc.is_playing() or vc.is_paused():
                    return
                await vc.disconnect(force=False)
                logger.info(
                    "Déconnexion automatique après %ss d'inactivité (serveur %s).",
                    timeout,
                    guild.name,
                )
            except asyncio.CancelledError:
                pass
            finally:
                self._idle_tasks.pop(guild_id, None)

        self._idle_tasks[guild_id] = asyncio.create_task(_idle_worker())

    @staticmethod
    def _find_voice_channel_in_guild(
        guild: discord.Guild,
        user_id: int,
    ) -> VoiceChannelType | None:
        member = guild.get_member(user_id)
        if member is not None and member.voice is not None and member.voice.channel is not None:
            return member.voice.channel

        # Fallback to channel.voice_states so DMs work even without Server Members Intent.
        for channel in (*guild.voice_channels, *guild.stage_channels):
            if user_id in channel.voice_states:
                return channel
        return None

    def _resolve_target_guild_and_channel(
        self,
        caller: discord.User | discord.Member,
        guild: discord.Guild | None,
    ) -> tuple[discord.Guild | None, VoiceChannelType | None]:
        """Resolve the caller's voice guild & channel, supporting DM invocations."""
        if guild is not None:
            if isinstance(caller, discord.Member) and caller.voice is not None and caller.voice.channel is not None:
                return guild, caller.voice.channel
            return guild, self._find_voice_channel_in_guild(guild, caller.id)

        for candidate_guild in self.bot.guilds:
            channel = self._find_voice_channel_in_guild(candidate_guild, caller.id)
            if channel is not None:
                return candidate_guild, channel
        return None, None

    def _resolve_active_guild(
        self,
        caller: discord.User | discord.Member,
        guild: discord.Guild | None,
    ) -> discord.Guild | None:
        """Resolve a guild for leave/stop/status commands, including from DMs."""
        if guild is not None:
            return guild

        target_guild, _ = self._resolve_target_guild_and_channel(caller, None)
        if target_guild is not None:
            return target_guild

        if len(self.bot.voice_clients) == 1:
            return self.bot.voice_clients[0].guild
        return None

    @staticmethod
    def _check_channel_permissions(channel: VoiceChannelType, guild: discord.Guild) -> str | None:
        perms = channel.permissions_for(guild.me)
        missing: list[str] = []
        if not perms.view_channel:
            missing.append("View Channel")
        if not perms.connect:
            missing.append("Connect")
        if not perms.speak:
            missing.append("Speak")
        if missing:
            return f"Permissions manquantes dans {channel.mention} : `{', '.join(missing)}`."
        return None

    @staticmethod
    async def _wait_until_voice_ready(vc: discord.VoiceClient, timeout: float = 5.0) -> None:
        """Wait for DAVE E2EE handshake completion so Discord does not drop initial audio."""
        conn = getattr(vc, "_connection", None)
        started = time.monotonic()

        if conn is not None:
            while vc.is_connected() and (time.monotonic() - started) < timeout:
                dave_version = getattr(conn, "dave_protocol_version", 0)
                can_encrypt = getattr(conn, "can_encrypt", False)
                if dave_version == 0 or can_encrypt:
                    break
                await asyncio.sleep(0.05)

            await asyncio.sleep(0.35)
            dave_sess = getattr(conn, "dave_session", None)
            logger.info(
                "Flux vocal prêt (DAVE v%s, chiffrement=%s, status=%s, epoch=%s, attente=%.2fs).",
                getattr(conn, "dave_protocol_version", 0),
                getattr(conn, "can_encrypt", False),
                getattr(dave_sess, "status", None),
                getattr(dave_sess, "epoch", None),
                time.monotonic() - started,
            )

    async def _ensure_connected_voice_client(
        self,
        guild: discord.Guild | None,
        caller: discord.User | discord.Member,
        *,
        move_to_caller: bool = False,
    ) -> tuple[discord.Guild | None, discord.VoiceClient | None, str | None]:
        """Return `(guild, VoiceClient, None)` in the caller's channel, or `(None, None, error)`."""
        if not _ensure_opus_loaded():
            return None, None, "❌ La bibliothèque système `libopus` est introuvable pour l'encodage vocal."

        target_guild, target_channel = self._resolve_target_guild_and_channel(caller, guild)
        if target_guild is None:
            return None, None, "Rejoignez d'abord un salon vocal sur un serveur où je suis présent."

        vc = cast(discord.VoiceClient | None, target_guild.voice_client)

        if vc is not None and vc.is_connected():
            if move_to_caller and target_channel is not None and vc.channel != target_channel:
                perm_error = self._check_channel_permissions(target_channel, target_guild)
                if perm_error:
                    return target_guild, None, perm_error
                await vc.move_to(target_channel)
                logger.info("Déplacé vers le salon vocal '%s' (%s).", target_channel.name, target_guild.name)
                await self._wait_until_voice_ready(vc)
            elif vc.channel is not None:
                perm_error = self._check_channel_permissions(vc.channel, target_guild)
                if perm_error:
                    return target_guild, None, perm_error
            return target_guild, vc, None

        if target_channel is None:
            return target_guild, None, "Rejoignez d'abord un salon vocal."

        perm_error = self._check_channel_permissions(target_channel, target_guild)
        if perm_error:
            return target_guild, None, perm_error

        try:
            vc = await target_channel.connect(timeout=15.0)
        except (asyncio.TimeoutError, discord.ClientException) as exc:
            logger.error(
                "Impossible de rejoindre '%s' (%s) : %s",
                target_channel.name,
                target_guild.name,
                exc,
            )
            return target_guild, None, f"❌ Impossible de rejoindre {target_channel.mention} : `{exc}`."

        logger.info("Connecté au salon vocal '%s' (%s).", target_channel.name, target_guild.name)
        await self._wait_until_voice_ready(vc)
        return target_guild, vc, None

    def _on_playback_finished(self, guild_id: int, generation: int, auto_disconnect: bool) -> None:
        if self._playback_gen.get(guild_id) != generation:
            return
        if auto_disconnect:
            asyncio.create_task(self._disconnect_after_playback(guild_id, generation))
        else:
            self._schedule_idle_disconnect(guild_id)

    async def _disconnect_after_playback(
        self,
        guild_id: int,
        generation: int,
        delay: float = 0.8,
    ) -> None:
        await asyncio.sleep(delay)
        if self._playback_gen.get(guild_id) != generation:
            return
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return
        vc = cast(discord.VoiceClient | None, guild.voice_client)
        if vc is None or not vc.is_connected():
            return
        if vc.is_playing() or vc.is_paused():
            return
        await vc.disconnect(force=False)
        logger.info("Déconnexion automatique après lecture vocale (serveur %s).", guild.name)

    def _start_playback(
        self,
        guild: discord.Guild,
        vc: discord.VoiceClient,
        audio_source: discord.AudioSource,
        cleanup: Callable[[], None] | None = None,
        *,
        auto_disconnect: bool = False,
    ) -> None:
        """Stop active playback if needed and start playing `audio_source`."""
        self._cancel_idle_timer(guild.id)
        generation = self._playback_gen.get(guild.id, 0) + 1
        self._playback_gen[guild.id] = generation

        if vc.is_playing() or vc.is_paused():
            vc.stop()

        def _after_playback(error: Exception | None) -> None:
            if cleanup is not None:
                try:
                    cleanup()
                except Exception as cleanup_exc:
                    logger.warning("Erreur de nettoyage audio : %s", cleanup_exc)
            if error is not None:
                logger.error("Erreur lors de la lecture audio (%s) : %s", guild.name, error)
            self.bot.loop.call_soon_threadsafe(
                self._on_playback_finished,
                guild.id,
                generation,
                auto_disconnect,
            )

        try:
            vc.play(audio_source, after=_after_playback)
        except Exception:
            if cleanup is not None:
                cleanup()
            raise

    async def _join_voice(
        self,
        guild: discord.Guild | None,
        caller: discord.User | discord.Member,
    ) -> str:
        target_guild, target_channel = self._resolve_target_guild_and_channel(caller, guild)
        if target_guild is None or target_channel is None:
            return "Rejoignez d'abord un salon vocal sur un serveur où je suis présent."

        existing = cast(discord.VoiceClient | None, target_guild.voice_client)
        was_connected_elsewhere = (
            existing is not None and existing.is_connected() and existing.channel != target_channel
        )
        was_same_channel = (
            existing is not None and existing.is_connected() and existing.channel == target_channel
        )

        self._cancel_idle_timer(target_guild.id)
        _, vc, error = await self._ensure_connected_voice_client(
            target_guild,
            caller,
            move_to_caller=True,
        )
        if error or vc is None:
            return error or "❌ Connexion vocale impossible."

        if not vc.is_playing() and not vc.is_paused():
            self._schedule_idle_disconnect(target_guild.id)

        if was_same_channel:
            return f"Je suis déjà connecté dans {target_channel.mention}."
        if was_connected_elsewhere:
            return f"🔀 Déplacé vers {target_channel.mention}."
        return f"🔊 Connecté à {target_channel.mention}."

    async def _leave_voice(
        self,
        guild: discord.Guild | None,
        caller: discord.User | discord.Member,
    ) -> str:
        target_guild = self._resolve_active_guild(caller, guild)
        if target_guild is None:
            return "Je ne suis connecté à aucun salon vocal."

        self._cancel_idle_timer(target_guild.id)
        vc = cast(discord.VoiceClient | None, target_guild.voice_client)
        if vc is None or not vc.is_connected():
            return "Je ne suis connecté à aucun salon vocal."

        channel_name = vc.channel.name if vc.channel else "inconnu"
        self._playback_gen[target_guild.id] = self._playback_gen.get(target_guild.id, 0) + 1
        if vc.is_playing() or vc.is_paused():
            vc.stop()
        await vc.disconnect(force=False)
        logger.info("Déconnecté du salon vocal '%s' (%s).", channel_name, target_guild.name)
        return f"👋 Déconnecté de **{channel_name}**."

    async def _speak_text(
        self,
        guild: discord.Guild | None,
        caller: discord.User | discord.Member,
        text: str,
        lang: str | None = None,
    ) -> tuple[bool, str]:
        ffmpeg_exe = resolve_ffmpeg_executable(self.bot.settings.ffmpeg_path)
        if ffmpeg_exe is None:
            return (
                False,
                "❌ `ffmpeg` est introuvable. Installez `ffmpeg` ou configurez `FFMPEG_PATH` dans `.env`.",
            )

        cleaned_text = text.strip()
        if not cleaned_text:
            return False, "Veuillez indiquer un texte à prononcer."
        if len(cleaned_text) > MAX_TTS_LENGTH:
            return (
                False,
                f"⚠️ Le texte est trop long ({len(cleaned_text)} caractères, maximum {MAX_TTS_LENGTH}).",
            )

        target_guild, vc, error = await self._ensure_connected_voice_client(
            guild,
            caller,
            move_to_caller=True,
        )
        if error or vc is None or target_guild is None:
            return False, error or "❌ Connexion vocale impossible."

        tts_lang = (lang or self.bot.settings.tts_lang).strip().lower() or "fr"
        try:
            tmp_path = await asyncio.to_thread(_synthesize_tts_file, cleaned_text, tts_lang)
        except Exception as exc:
            logger.error("Erreur de synthèse TTS (lang=%s) : %s", tts_lang, exc)
            return False, f"❌ Impossible de générer la voix (`{tts_lang}`) : `{exc}`."

        audio_source = discord.FFmpegPCMAudio(str(tmp_path), executable=ffmpeg_exe)
        self._start_playback(
            target_guild,
            vc,
            audio_source,
            cleanup=lambda: tmp_path.unlink(missing_ok=True),
            auto_disconnect=True,
        )
        self._record_tts(cleaned_text)
        channel_mention = vc.channel.mention if vc.channel else "le salon vocal"
        logger.info("TTS (%s) lu dans %s : %r", tts_lang, target_guild.name, cleaned_text)
        return True, f'🗣️ Je dis dans {channel_mention} : "{cleaned_text}"'

    async def _collect_available_sounds(
        self,
        preferred_guild: discord.Guild | None,
    ) -> list[discord.SoundboardSound | discord.SoundboardDefaultSound]:
        """Collect server soundboard sounds (prioritizing `preferred_guild`) and default sounds."""
        seen_ids: set[int] = set()
        collected: list[discord.SoundboardSound | discord.SoundboardDefaultSound] = []

        guilds: list[discord.Guild] = []
        if preferred_guild is not None:
            guilds.append(preferred_guild)
        for g in self.bot.guilds:
            if g not in guilds:
                guilds.append(g)

        for g in guilds:
            guild_sounds = list(g.soundboard_sounds)
            if not guild_sounds:
                try:
                    guild_sounds = await g.fetch_soundboard_sounds()
                except discord.HTTPException:
                    guild_sounds = []
            for sound in guild_sounds:
                if sound.available and sound.id not in seen_ids:
                    seen_ids.add(sound.id)
                    collected.append(sound)

        if self._default_sounds_cache is None:
            try:
                self._default_sounds_cache = await self.bot.fetch_soundboard_default_sounds()
            except discord.HTTPException as exc:
                logger.warning("Impossible de charger les sons soundboard par défaut : %s", exc)
                self._default_sounds_cache = []

        for sound in self._default_sounds_cache:
            if sound.id not in seen_ids:
                seen_ids.add(sound.id)
                collected.append(sound)

        return collected

    @staticmethod
    def _find_sound_by_name(
        sounds: list[discord.SoundboardSound | discord.SoundboardDefaultSound],
        query: str,
    ) -> discord.SoundboardSound | discord.SoundboardDefaultSound | None:
        normalized = query.strip().lower()
        if not normalized:
            return None
        for matcher in (
            lambda s: s.name.lower() == normalized,
            lambda s: s.name.lower().startswith(normalized),
            lambda s: normalized in s.name.lower(),
        ):
            for sound in sounds:
                if matcher(sound):
                    return sound
        return None

    async def _format_soundboard_list(
        self,
        guild: discord.Guild | None,
        caller: discord.User | discord.Member,
    ) -> str:
        target_guild = self._resolve_active_guild(caller, guild)
        sounds = await self._collect_available_sounds(target_guild)
        if not sounds:
            return "Aucun son soundboard disponible."

        names = [f"`{s.name}`" for s in sounds[:30]]
        suffix = f"\n*… et {len(sounds) - 30} autre(s).*" if len(sounds) > 30 else ""
        return (
            "🎛️ **Sons soundboard disponibles :**\n"
            + ", ".join(names)
            + suffix
            + "\n💡 *Utilisation : `/soundboard nom:<nom>`*"
        )

    async def _play_soundboard(
        self,
        guild: discord.Guild | None,
        caller: discord.User | discord.Member,
        name: str,
    ) -> tuple[bool, str]:
        cleaned_name = name.strip()
        if not cleaned_name:
            return False, "Veuillez indiquer le nom du soundboard à lancer."

        target_guild, target_channel = self._resolve_target_guild_and_channel(caller, guild)
        if target_guild is None or target_channel is None:
            return False, "Rejoignez d'abord un salon vocal sur un serveur où je suis présent."

        sounds = await self._collect_available_sounds(target_guild)
        sound = self._find_sound_by_name(sounds, cleaned_name)
        if sound is None:
            sample = ", ".join(f"`{s.name}`" for s in sounds[:12])
            hint = f"\nSons disponibles : {sample}" if sample else ""
            return False, f"❌ Soundboard introuvable : `{cleaned_name}`.{hint}"

        target_guild, vc, error = await self._ensure_connected_voice_client(
            target_guild,
            caller,
            move_to_caller=True,
        )
        if error or vc is None or target_guild is None:
            return False, error or "❌ Connexion vocale impossible."

        played_native = False
        if isinstance(vc.channel, discord.VoiceChannel):
            perms = vc.channel.permissions_for(target_guild.me)
            is_external = (
                not isinstance(sound, discord.SoundboardDefaultSound)
                and sound.guild.id != target_guild.id
            )
            if perms.use_soundboard and (not is_external or perms.use_external_sounds):
                try:
                    self._cancel_idle_timer(target_guild.id)
                    generation = self._playback_gen.get(target_guild.id, 0) + 1
                    self._playback_gen[target_guild.id] = generation
                    await vc.channel.send_sound(sound)
                    asyncio.create_task(
                        self._disconnect_after_playback(target_guild.id, generation, delay=3.0)
                    )
                    played_native = True
                except discord.HTTPException as exc:
                    logger.warning(
                        "Échec send_sound('%s'), bascule sur lecture FFmpeg : %s",
                        sound.name,
                        exc,
                    )

        if not played_native:
            ffmpeg_exe = resolve_ffmpeg_executable(self.bot.settings.ffmpeg_path)
            if ffmpeg_exe is None:
                return (
                    False,
                    "❌ Permission `Utiliser le soundboard` manquante et `ffmpeg` est introuvable.",
                )
            audio_source = discord.FFmpegPCMAudio(
                sound.url,
                executable=ffmpeg_exe,
                before_options="-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
            )
            self._start_playback(target_guild, vc, audio_source, auto_disconnect=True)

        channel_mention = vc.channel.mention if vc.channel else "le salon vocal"
        logger.info(
            "Soundboard '%s' lancé dans %s (natif=%s).",
            sound.name,
            target_guild.name,
            played_native,
        )
        return True, f"🎛️ Soundboard lancé dans {channel_mention} : **{sound.name}**"

    async def _play_audio(
        self,
        guild: discord.Guild | None,
        caller: discord.User | discord.Member,
        source: str,
    ) -> tuple[bool, str]:
        ffmpeg_exe = resolve_ffmpeg_executable(self.bot.settings.ffmpeg_path)
        if ffmpeg_exe is None:
            return (
                False,
                "❌ `ffmpeg` est introuvable. Installez `ffmpeg` ou configurez `FFMPEG_PATH` dans `.env`.",
            )

        cleaned_source = source.strip()
        if not cleaned_source:
            return False, "Veuillez indiquer un chemin de fichier audio ou une URL de flux."

        is_url = cleaned_source.startswith(("http://", "https://"))
        resolved_path = Path(cleaned_source)
        if not is_url and not resolved_path.is_file():
            rel_candidate = BASE_DIR / cleaned_source
            if rel_candidate.is_file():
                cleaned_source = str(rel_candidate)
            else:
                return False, f"❌ Fichier audio introuvable : `{cleaned_source}`."

        target_guild, vc, error = await self._ensure_connected_voice_client(
            guild,
            caller,
            move_to_caller=False,
        )
        if error or vc is None or target_guild is None:
            return False, error or "❌ Connexion vocale impossible."

        before_options = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5" if is_url else None
        audio_source = discord.FFmpegPCMAudio(
            cleaned_source,
            executable=ffmpeg_exe,
            before_options=before_options,
        )
        self._start_playback(target_guild, vc, audio_source)
        display_name = cleaned_source if is_url else Path(cleaned_source).name
        return True, f"▶️ Lecture en cours : `{display_name}`"

    def _format_local_audio_list(self) -> str:
        files = self._discover_local_audio_files()
        if not files:
            return (
                "Aucun fichier audio local trouvé (dans `sounds/`, `audio/` ou à la racine).\n"
                "💡 *Utilisation : `/play source:<chemin_ou_url>`*"
            )
        listed = ", ".join(f"`{f}`" for f in files[:25])
        return f"🎵 **Fichiers audio disponibles :**\n{listed}\n💡 *Utilisation : `/play source:<fichier_ou_url>`*"

    def _stop_audio(
        self,
        guild: discord.Guild | None,
        caller: discord.User | discord.Member,
    ) -> str:
        target_guild = self._resolve_active_guild(caller, guild)
        if target_guild is None:
            return "Je ne suis connecté à aucun salon vocal."
        vc = cast(discord.VoiceClient | None, target_guild.voice_client)
        if vc is None or not vc.is_connected():
            return "Je ne suis connecté à aucun salon vocal."
        if not vc.is_playing() and not vc.is_paused():
            return "Aucune lecture audio en cours."
        self._playback_gen[target_guild.id] = self._playback_gen.get(target_guild.id, 0) + 1
        vc.stop()
        self._schedule_idle_disconnect(target_guild.id)
        return "⏹️ Lecture arrêtée."

    def _voice_status(
        self,
        guild: discord.Guild | None,
        caller: discord.User | discord.Member,
    ) -> str:
        ffmpeg_ok = resolve_ffmpeg_executable(self.bot.settings.ffmpeg_path) is not None
        opus_ok = _ensure_opus_loaded()
        target_guild = self._resolve_active_guild(caller, guild)
        vc = cast(discord.VoiceClient | None, target_guild.voice_client) if target_guild else None
        if vc is None or not vc.is_connected():
            return (
                "🔇 **Statut vocal :** Déconnecté\n"
                f"• FFmpeg : `{'Disponible' if ffmpeg_ok else 'Introuvable'}` | "
                f"Opus : `{'Chargé' if opus_ok else 'Introuvable'}`\n"
                "💡 *Pour me faire parler : `/voice message:bonjour` ou envoyez un MP.*"
            )

        state = "En lecture" if vc.is_playing() else ("En pause" if vc.is_paused() else "En attente")
        channel_label = vc.channel.mention if vc.channel else "Inconnu"
        return (
            f"🔊 **Statut vocal :** Connecté à {channel_label}\n"
            f"• État audio : `{state}`\n"
            f"• Latence vocale : `{round(vc.latency * 1000)} ms`\n"
            f"• FFmpeg : `{'Disponible' if ffmpeg_ok else 'Introuvable'}` | "
            f"Opus : `{'Chargé' if opus_ok else 'Introuvable'}`"
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Speak plain DM messages directly in the user's active voice channel."""
        if message.author.bot:
            return

        is_dm = message.guild is None or isinstance(message.channel, discord.DMChannel)
        if not is_dm:
            return

        ctx = await self.bot.get_context(message)
        if ctx.valid:
            return

        text = message.content.strip()
        if not text:
            return

        ok, reply = await self._speak_text(None, message.author, text)
        if not ok or self.bot.settings.voice_announce:
            await message.reply(reply, mention_author=False)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if self.bot.user is not None and member.id == self.bot.user.id:
            if after.channel is None:
                self._cancel_idle_timer(member.guild.id)
            return

        vc = cast(discord.VoiceClient | None, member.guild.voice_client)
        if vc is None or not vc.is_connected() or vc.channel is None:
            return

        if before.channel == vc.channel and after.channel != vc.channel:
            bot_id = self.bot.user.id if self.bot.user else None
            humans_remaining = [
                uid
                for uid in vc.channel.voice_states
                if uid != bot_id
                and not ((m := member.guild.get_member(uid)) is not None and m.bot)
            ]
            if not humans_remaining and not vc.is_playing():
                self._schedule_idle_disconnect(member.guild.id)

    @app_commands.command(name="join", description="Rejoindre votre salon vocal actuel")
    async def slash_join(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        message = await self._join_voice(interaction.guild, interaction.user)
        await interaction.followup.send(message)

    @commands.command(name="join", help="Rejoindre votre salon vocal actuel")
    async def prefix_join(self, ctx: commands.Context) -> None:
        message = await self._join_voice(ctx.guild, ctx.author)
        await ctx.reply(message, mention_author=False)

    @app_commands.command(name="leave", description="Quitter le salon vocal actuel")
    async def slash_leave(self, interaction: discord.Interaction) -> None:
        message = await self._leave_voice(interaction.guild, interaction.user)
        await interaction.response.send_message(message)

    @commands.command(name="leave", help="Quitter le salon vocal actuel")
    async def prefix_leave(self, ctx: commands.Context) -> None:
        message = await self._leave_voice(ctx.guild, ctx.author)
        await ctx.reply(message, mention_author=False)

    @app_commands.command(name="play", description="Lire un fichier audio local ou une URL dans le salon vocal")
    @app_commands.describe(source="Chemin vers un fichier audio ou URL de flux audio")
    async def slash_play(
        self,
        interaction: discord.Interaction,
        source: str | None = None,
    ) -> None:
        if source is None:
            await interaction.response.send_message(self._format_local_audio_list(), ephemeral=True)
            return

        await interaction.response.defer()
        ok, reply = await self._play_audio(interaction.guild, interaction.user, source)
        await self._finish_silent_slash(interaction, ok, reply)

    @slash_play.autocomplete("source")
    async def play_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        files = self._discover_local_audio_files()
        query = current.strip().lower()
        matches = [path for path in files if not query or query in path.lower()][:25]
        return [app_commands.Choice(name=path[:100], value=path[:100]) for path in matches]

    @commands.command(
        name="play",
        aliases=["p"],
        help="Lire un fichier audio local ou une URL dans le salon vocal",
    )
    async def prefix_play(self, ctx: commands.Context, *, source: str | None = None) -> None:
        if source is None:
            await ctx.reply(self._format_local_audio_list(), mention_author=False)
            return

        ok, reply = await self._play_audio(ctx.guild, ctx.author, source)
        if not ok or self.bot.settings.voice_announce:
            await ctx.reply(reply, mention_author=False)

    @app_commands.command(name="stop", description="Arrêter la lecture audio en cours")
    async def slash_stop(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(self._stop_audio(interaction.guild, interaction.user))

    @commands.command(name="stop", help="Arrêter la lecture audio en cours")
    async def prefix_stop(self, ctx: commands.Context) -> None:
        await ctx.reply(self._stop_audio(ctx.guild, ctx.author), mention_author=False)

    async def _finish_silent_slash(
        self,
        interaction: discord.Interaction,
        ok: bool,
        reply: str,
    ) -> None:
        if not ok or self.bot.settings.voice_announce:
            await interaction.followup.send(reply, ephemeral=not ok)
            return
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass

    @app_commands.command(
        name="voice",
        description="Faire parler le bot en vocal (TTS) ou afficher le statut vocal",
    )
    @app_commands.describe(
        message="Texte que le bot doit prononcer dans votre salon vocal",
        langue="Code langue TTS optionnel (ex: fr, en, es)",
    )
    async def slash_voice(
        self,
        interaction: discord.Interaction,
        message: str | None = None,
        langue: str | None = None,
    ) -> None:
        if message is None:
            await interaction.response.send_message(
                self._voice_status(interaction.guild, interaction.user),
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        ok, reply = await self._speak_text(interaction.guild, interaction.user, message, lang=langue)
        await self._finish_silent_slash(interaction, ok, reply)

    @slash_voice.autocomplete("message")
    async def voice_message_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        candidates = list(dict.fromkeys([*self._recent_tts, *DEFAULT_VOICE_SUGGESTIONS]))
        query = current.strip().lower()
        matches = [item for item in candidates if not query or query in item.lower()][:25]
        return [app_commands.Choice(name=item[:100], value=item[:100]) for item in matches]

    @slash_voice.autocomplete("langue")
    async def voice_language_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        query = current.strip().lower()
        matches = [
            (code, label)
            for code, label in DEFAULT_TTS_LANGUAGES
            if not query or query in code.lower() or query in label.lower()
        ][:25]
        return [app_commands.Choice(name=label, value=code) for code, label in matches]

    @commands.command(
        name="voice",
        aliases=["v", "tts", "say"],
        help="Faire parler le bot en vocal (ou voir le statut)",
    )
    async def prefix_voice(self, ctx: commands.Context, *, message: str | None = None) -> None:
        if message is None:
            await ctx.reply(self._voice_status(ctx.guild, ctx.author), mention_author=False)
            return

        ok, reply = await self._speak_text(ctx.guild, ctx.author, message)
        if not ok or self.bot.settings.voice_announce:
            await ctx.reply(reply, mention_author=False)

    @app_commands.command(
        name="soundboard",
        description="Lancer un son du soundboard Discord par son nom (ou lister les sons)",
    )
    @app_commands.describe(nom="Nom du soundboard à lancer")
    async def slash_soundboard(
        self,
        interaction: discord.Interaction,
        nom: str | None = None,
    ) -> None:
        if nom is None:
            await interaction.response.defer(ephemeral=True)
            listing = await self._format_soundboard_list(interaction.guild, interaction.user)
            await interaction.followup.send(listing, ephemeral=True)
            return

        await interaction.response.defer()
        ok, reply = await self._play_soundboard(interaction.guild, interaction.user, nom)
        await self._finish_silent_slash(interaction, ok, reply)

    @slash_soundboard.autocomplete("nom")
    async def soundboard_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        target_guild = self._resolve_active_guild(interaction.user, interaction.guild)
        sounds = await self._collect_available_sounds(target_guild)
        query = current.strip().lower()
        matches = [
            s for s in sounds if not query or query in s.name.lower()
        ][:25]
        return [app_commands.Choice(name=s.name[:100], value=s.name[:100]) for s in matches]

    @commands.command(
        name="soundboard",
        aliases=["soundbord", "sb"],
        help="Lancer un son du soundboard par son nom (ou lister les sons)",
    )
    async def prefix_soundboard(self, ctx: commands.Context, *, nom: str | None = None) -> None:
        if nom is None:
            listing = await self._format_soundboard_list(ctx.guild, ctx.author)
            await ctx.reply(listing, mention_author=False)
            return

        ok, reply = await self._play_soundboard(ctx.guild, ctx.author, nom)
        if not ok or self.bot.settings.voice_announce:
            await ctx.reply(reply, mention_author=False)


async def setup(bot: EcoBot) -> None:
    """Register VoiceCog with EcoBot."""
    await bot.add_cog(VoiceCog(bot))
