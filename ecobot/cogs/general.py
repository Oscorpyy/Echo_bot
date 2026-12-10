"""Starter general-purpose slash and prefix commands for ecobot."""

from datetime import datetime, timezone
import logging

import discord
from discord import app_commands
from discord.ext import commands

from ecobot import __version__
from ecobot.bot import EcoBot
from ecobot.config import REQUIRED_PERMISSIONS
from ecobot.utils import format_duration, resolve_ffmpeg_executable

logger = logging.getLogger("ecobot.general")


class GeneralCog(commands.Cog):
    """Basic health-check, info, and command-sync commands."""

    def __init__(self, bot: EcoBot) -> None:
        self.bot = bot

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
