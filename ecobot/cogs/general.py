"""Starter general-purpose slash and prefix commands for ecobot."""

from datetime import datetime, timezone
import logging

import discord
from discord import app_commands
from discord.ext import commands

from ecobot import __version__
from ecobot.bot import EcoBot
from ecobot.config import REQUIRED_PERMISSIONS
from ecobot.utils import format_duration, resolve_ffmpeg_executable, split_message

logger = logging.getLogger("ecobot.general")


class GeneralCog(commands.Cog):
    """Basic health-check, info, echo, and command-sync commands."""

    def __init__(self, bot: EcoBot) -> None:
        self.bot = bot
        self._recent_echoes: list[str] = []

    def _record_echo(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned or len(cleaned) > 100:
            return
        if cleaned in self._recent_echoes:
            self._recent_echoes.remove(cleaned)
        self._recent_echoes.insert(0, cleaned)
        del self._recent_echoes[15:]

    def _build_info_embed(self) -> discord.Embed:
        uptime = format_duration((datetime.now(timezone.utc) - self.bot.started_at).total_seconds())
        latency_ms = round(self.bot.latency * 1000)
        ffmpeg_available = resolve_ffmpeg_executable(self.bot.settings.ffmpeg_path) is not None

        embed = discord.Embed(
            title="🤖 EcoBot — Statut & Configuration",
            description="Bot Discord modulaire prêt pour les commandes texte, slash et vocales.",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="Version", value=f"`{__version__}`", inline=True)
        embed.add_field(name="Latence", value=f"`{latency_ms} ms`", inline=True)
        embed.add_field(name="Uptime", value=f"`{uptime}`", inline=True)
        embed.add_field(
            name="Préfixe",
            value=f"`{self.bot.settings.command_prefix}`",
            inline=True,
        )
        embed.add_field(name="Serveurs", value=f"`{len(self.bot.guilds)}`", inline=True)
        embed.add_field(
            name="Connexions vocales",
            value=f"`{len(self.bot.voice_clients)}`",
            inline=True,
        )
        embed.add_field(
            name="Modules chargés",
            value=", ".join(f"`{name}`" for name in self.bot.cogs) or "*Aucun*",
            inline=False,
        )
        embed.add_field(
            name="FFmpeg",
            value="`Disponible`" if ffmpeg_available else "`Introuvable`",
            inline=True,
        )

        if self.bot.user is not None:
            invite_url = discord.utils.oauth_url(
                self.bot.user.id,
                permissions=REQUIRED_PERMISSIONS,
                scopes=("bot", "applications.commands"),
            )
            embed.add_field(
                name="Lien d'invitation",
                value=f"[Inviter avec permissions texte + vocal]({invite_url})",
                inline=False,
            )

        embed.timestamp = datetime.now(timezone.utc)
        return embed

    @app_commands.command(name="ping", description="Vérifier la latence du bot")
    async def slash_ping(self, interaction: discord.Interaction) -> None:
        latency_ms = round(self.bot.latency * 1000)
        await interaction.response.send_message(f"🏓 Pong ! Latence : **{latency_ms} ms**")

    @commands.command(name="ping", help="Vérifier la latence du bot")
    async def prefix_ping(self, ctx: commands.Context) -> None:
        latency_ms = round(self.bot.latency * 1000)
        await ctx.reply(f"🏓 Pong ! Latence : **{latency_ms} ms**", mention_author=False)

    @app_commands.command(name="info", description="Afficher les informations et le statut du bot")
    async def slash_info(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=self._build_info_embed())

    @commands.command(name="info", help="Afficher les informations et le statut du bot")
    async def prefix_info(self, ctx: commands.Context) -> None:
        await ctx.reply(embed=self._build_info_embed(), mention_author=False)

    @app_commands.command(name="echo", description="Répéter un message dans le salon")
    @app_commands.describe(message="Texte à renvoyer")
    async def slash_echo(self, interaction: discord.Interaction, message: str) -> None:
        chunks = split_message(message, max_length=1900)
        if not chunks:
            await interaction.response.send_message("Le message est vide.", ephemeral=True)
            return

        self._record_echo(message)
        allowed = discord.AllowedMentions.none()
        await interaction.response.send_message(chunks[0], allowed_mentions=allowed)
        for chunk in chunks[1:]:
            await interaction.followup.send(chunk, allowed_mentions=allowed)

    @slash_echo.autocomplete("message")
    async def echo_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        candidates = self._recent_echoes or ["bonjour", "test"]
        query = current.strip().lower()
        matches = [item for item in candidates if not query or query in item.lower()][:25]
        return [app_commands.Choice(name=item[:100], value=item[:100]) for item in matches]

    @commands.command(name="echo", aliases=["e", "rep"], help="Répéter un message dans le salon")
    async def prefix_echo(self, ctx: commands.Context, *, message: str) -> None:
        chunks = split_message(message, max_length=1900)
        if not chunks:
            await ctx.reply("Le message est vide.", mention_author=False)
            return

        self._record_echo(message)

        allowed = discord.AllowedMentions.none()
        await ctx.reply(chunks[0], mention_author=False, allowed_mentions=allowed)
        for chunk in chunks[1:]:
            await ctx.send(chunk, allowed_mentions=allowed)

    @commands.command(name="sync", help="Synchroniser immédiatement les commandes slash sur ce serveur")
    @commands.guild_only()
    async def prefix_sync(self, ctx: commands.Context) -> None:
        if ctx.guild is None:
            await ctx.reply("Cette commande doit être exécutée sur un serveur.", mention_author=False)
            return
        self.bot.tree.copy_global_to(guild=ctx.guild)
        synced = await self.bot.tree.sync(guild=ctx.guild)
        logger.info("Commandes slash synchronisées sur '%s' (%d).", ctx.guild.name, len(synced))
        await ctx.reply(
            f"✅ **{len(synced)} commandes slash synchronisées sur ce serveur.**",
            mention_author=False,
        )


async def setup(bot: EcoBot) -> None:
    """Register GeneralCog with EcoBot."""
    await bot.add_cog(GeneralCog(bot))
