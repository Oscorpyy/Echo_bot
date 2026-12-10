"""Core Discord bot class, lifecycle hooks, and error handling for ecobot."""

from datetime import datetime, timezone
import logging
import sys

import discord
from discord import app_commands
from discord.ext import commands

from ecobot.config import Settings, build_intents, load_settings
from ecobot.utils import setup_logging

COGS: tuple[str, ...] = (
    "ecobot.cogs.general",
    "ecobot.cogs.voice",
)

logger = logging.getLogger("ecobot")


class EcoBot(commands.Bot):
    """Modular Discord bot supporting slash/prefix commands and voice channels."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(
            command_prefix=commands.when_mentioned_or(settings.command_prefix),
            intents=build_intents(),
        )
        self.settings = settings
        self.started_at = datetime.now(timezone.utc)
        self._commands_synced = False

    async def setup_hook(self) -> None:
        """Load all cogs and attach global app-command error handling before connect."""
        self.tree.on_error = self.on_app_command_error
        for extension in COGS:
            await self.load_extension(extension)
            logger.info("Extension chargée : %s", extension)

    async def sync_commands(self) -> None:
        """Synchronize application commands cleanly without global/guild duplicates."""
        if self.settings.guild_id is not None:
            guild_obj = discord.Object(id=self.settings.guild_id)
            self.tree.copy_global_to(guild=guild_obj)
            synced = await self.tree.sync(guild=guild_obj)
            logger.info(
                "Commandes slash synchronisées sur le serveur cible %s (%d commandes).",
                self.settings.guild_id,
                len(synced),
            )
            return

        # Clear stale guild-specific duplicates so only canonical global commands exist.
        for guild in self.guilds:
            existing_guild_cmds = await self.tree.fetch_commands(guild=guild)
            if existing_guild_cmds:
                self.tree.clear_commands(guild=guild)
                await self.tree.sync(guild=guild)
                logger.info(
                    "Doublons slash supprimés sur '%s' (%d commandes).",
                    guild.name,
                    len(existing_guild_cmds),
                )

        synced_global = await self.tree.sync()
        logger.info("Arbre global synchronisé (%d commandes).", len(synced_global))

    async def on_ready(self) -> None:
        """Log connection metadata and sync slash commands once ready."""
        if self.user is None:
            return
        logger.info("Connecté en tant que %s (ID: %s)", self.user, self.user.id)
        logger.info(
            "Préfixe actif : '%s' | Serveurs : %d",
            self.settings.command_prefix,
            len(self.guilds),
        )
        if not self._commands_synced:
            try:
                await self.sync_commands()
                self._commands_synced = True
            except Exception as exc:
                logger.error("Erreur lors de la synchronisation slash : %s", exc, exc_info=True)

    async def on_message(self, message: discord.Message) -> None:
        """Ignore bot messages and dispatch prefix commands."""
        if message.author.bot:
            return
        await self.process_commands(message)

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        """Handle errors raised by prefix commands consistently."""
        original = getattr(error, "original", error)

        if isinstance(error, commands.CommandNotFound):
            return
        if isinstance(error, commands.NoPrivateMessage):
            await ctx.reply("Cette commande doit être utilisée sur un serveur.", mention_author=False)
            return
        if isinstance(error, commands.MissingRequiredArgument):
            await ctx.reply(
                f"Argument manquant : `{error.param.name}`.",
                mention_author=False,
            )
            return
        if isinstance(error, commands.BadArgument):
            await ctx.reply(f"Argument invalide : {error}", mention_author=False)
            return
        if isinstance(error, commands.MissingPermissions):
            missing = ", ".join(error.missing_permissions)
            await ctx.reply(
                f"Permissions insuffisantes pour exécuter cette commande : `{missing}`.",
                mention_author=False,
            )
            return
        if isinstance(error, commands.BotMissingPermissions):
            missing = ", ".join(error.missing_permissions)
            await ctx.reply(
                f"Il me manque des permissions Discord : `{missing}`.",
                mention_author=False,
            )
            return
        if isinstance(error, commands.CheckFailure):
            await ctx.reply("Vous ne pouvez pas utiliser cette commande ici.", mention_author=False)
            return

        logger.error(
            "Erreur dans la commande '%s' : %s",
            ctx.command,
            original,
            exc_info=original,
        )
        await ctx.reply(
            f"❌ Une erreur est survenue : `{original}`",
            mention_author=False,
        )

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        """Handle errors raised by slash commands consistently."""
        original = getattr(error, "original", error)

        if isinstance(original, discord.HTTPException) and original.code in (10062, 40060):
            logger.warning(
                "Interaction expirée ou déjà acquittée (code %s) — vérifiez qu'une seule instance du bot est lancée.",
                original.code,
            )
            return

        if isinstance(error, app_commands.MissingPermissions):
            missing = ", ".join(error.missing_permissions)
            message = f"Permissions insuffisantes : `{missing}`."
        elif isinstance(error, app_commands.BotMissingPermissions):
            missing = ", ".join(error.missing_permissions)
            message = f"Il me manque des permissions Discord : `{missing}`."
        elif isinstance(error, app_commands.CheckFailure):
            message = "Cette commande ne peut pas être utilisée dans ce contexte."
        else:
            cmd_name = interaction.command.name if interaction.command else "unknown"
            logger.error("Erreur dans /%s : %s", cmd_name, original, exc_info=original)
            message = f"❌ Une erreur est survenue : `{original}`"

        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass


def create_bot(settings: Settings) -> EcoBot:
    """Instantiate EcoBot with the provided settings."""
    return EcoBot(settings=settings)


def main() -> None:
    """Load configuration, validate credentials, and start EcoBot."""
    try:
        settings = load_settings(require_token=True)
    except ValueError as exc:
        setup_logging("ERROR").error("%s", exc)
        sys.exit(1)

    app_logger = setup_logging(settings.log_level)
    bot = create_bot(settings)

    app_logger.info("Démarrage d'ecobot...")
    try:
        bot.run(settings.discord_token, log_handler=None)
    except discord.LoginFailure:
        app_logger.error("Échec de connexion : DISCORD_TOKEN invalide dans .env.")
        sys.exit(1)
    except Exception as exc:
        app_logger.error("Erreur fatale lors de l'exécution d'ecobot : %s", exc, exc_info=True)
        sys.exit(1)
