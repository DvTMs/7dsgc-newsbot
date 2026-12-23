from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

import discord
import httpx
from discord import app_commands
from discord.ext import commands, tasks

from gc_bot.config import Settings
from gc_bot.formatter import build_notification, normalize_ping_target
from gc_bot.models import ForumPost, ProviderAuthError, ProviderError, RateLimitError
from gc_bot.providers import create_providers
from gc_bot.state import StateStore
from gc_bot.text_utils import EN_NEWS_COLOR
from gc_bot.translator import Translator
from gc_bot.watcher import ForumWatcher, PollResult

logger = logging.getLogger(__name__)


class GrandCrossGroup(app_commands.Group):
    """Slash command group for managing 7DS: Grand Cross EN & JP forum alerts."""

    def __init__(self, bot: GrandCrossStalkBot) -> None:
        super().__init__(
            name="7dsgc",
            description="Configure and monitor 7DS: Grand Cross EN & JP forum alerts",
            default_permissions=discord.Permissions(manage_guild=True),
        )
        self.bot = bot

    @app_commands.command(name="status", description="Show current tracker status and settings")
    async def status(self, interaction: discord.Interaction) -> None:
        state = self.bot.state
        settings = self.bot.settings
        channel_id = state.effective_channel_id(settings.discord_channel_id)
        ping_target = normalize_ping_target(state.effective_ping_target(settings.ping_target))
        en_news = state.effective_enable_en_news(settings.enable_en_news)
        en_dev = state.effective_enable_en_dev_notes(settings.enable_en_dev_notes)
        jp_forum = state.effective_enable_jp_forum(settings.enable_jp_forum)
        auto_tr = state.effective_auto_translate(settings.auto_translate)

        channel_display = f"<#{channel_id}> (`{channel_id}`)" if channel_id else "Not configured"
        ping_display = f"`{ping_target}`" if ping_target else "Disabled (`none`)"

        embed = discord.Embed(
            title="7DSGC Stalkbot Status",
            color=EN_NEWS_COLOR,
        )
        embed.add_field(
            name="State",
            value="Paused" if state.paused else "Active",
            inline=True,
        )
        embed.add_field(name="Alert Channel", value=channel_display, inline=True)
        embed.add_field(name="Ping Target", value=ping_display, inline=True)
        embed.add_field(
            name="Sources",
            value=(
                f"EN News: `{'on' if en_news else 'off'}` | "
                f"EN Dev Notes: `{'on' if en_dev else 'off'}` | "
                f"JP Forum: `{'on' if jp_forum else 'off'}`"
            ),
            inline=False,
        )
        embed.add_field(
            name="Auto-Translate (JP → EN)",
            value=f"`{'on' if auto_tr else 'off'}` (provider: `{settings.translate_provider}`)",
            inline=True,
        )
        embed.add_field(
            name="Poll Interval",
            value=f"{settings.poll_interval_seconds}s",
            inline=True,
        )

        seen_lines = []
        for key in ("en_news", "en_dev_notes", "jp_notice"):
            src = state.get_source_state(key)
            status_txt = "seeded" if src.initialized else "unseeded"
            seen_lines.append(f"`{key}`: {status_txt}, {len(src.seen_ids)} seen")
        embed.add_field(name="Tracking", value="\n".join(seen_lines), inline=False)

        if state.last_error:
            embed.add_field(
                name="Last Error",
                value=f"```{state.last_error[:900]}```",
                inline=False,
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="channel", description="Set the Discord channel for alerts")
    async def channel(
        self,
        interaction: discord.Interaction,
        target: discord.TextChannel,
    ) -> None:
        self.bot.state.channel_id = target.id
        self.bot.state.save()

        warning = ""
        if interaction.guild and interaction.guild.me:
            perms = target.permissions_for(interaction.guild.me)
            missing = [
                label
                for ok, label in (
                    (perms.view_channel, "View Channel"),
                    (perms.send_messages, "Send Messages"),
                    (perms.embed_links, "Embed Links"),
                    (perms.mention_everyone, "Mention Everyone/Roles"),
                )
                if not ok
            ]
            if missing:
                warning = "\nWarning — missing permissions: " + ", ".join(missing)

        await interaction.response.send_message(
            f"Alerts will be posted in {target.mention}.{warning}",
            ephemeral=True,
        )

    @app_commands.command(name="ping", description="Configure the role or target to ping")
    async def ping(
        self,
        interaction: discord.Interaction,
        role: discord.Role | None = None,
        target: str | None = None,
    ) -> None:
        raw = f"<@&{role.id}>" if role is not None else (target or "none")
        normalized = normalize_ping_target(raw)
        stored = normalized if normalized else "none"
        self.bot.state.ping_target = stored
        self.bot.state.save()
        display = f"`{normalized}`" if normalized else "Disabled (`none`)"
        await interaction.response.send_message(
            f"Ping target updated to {display}.",
            ephemeral=True,
        )

    @app_commands.command(name="sources", description="Enable or disable EN and JP forum sources")
    async def sources(
        self,
        interaction: discord.Interaction,
        en_news: bool | None = None,
        en_dev_notes: bool | None = None,
        jp_forum: bool | None = None,
    ) -> None:
        if en_news is not None:
            self.bot.state.data.enable_en_news = en_news
        if en_dev_notes is not None:
            self.bot.state.data.enable_en_dev_notes = en_dev_notes
        if jp_forum is not None:
            self.bot.state.data.enable_jp_forum = jp_forum

        effective_en_news = self.bot.state.effective_enable_en_news(
            self.bot.settings.enable_en_news
        )
        effective_en_dev = self.bot.state.effective_enable_en_dev_notes(
            self.bot.settings.enable_en_dev_notes
        )
        effective_jp = self.bot.state.effective_enable_jp_forum(
            self.bot.settings.enable_jp_forum
        )
        if not (effective_en_news or effective_en_dev or effective_jp):
            await interaction.response.send_message(
                "At least one forum source must remain enabled.",
                ephemeral=True,
            )
            return

        self.bot.state.save()
        await interaction.response.send_message(
            f"Sources updated — EN News: `{effective_en_news}`, "
            f"EN Dev Notes: `{effective_en_dev}`, JP Forum: `{effective_jp}`.",
            ephemeral=True,
        )

    @app_commands.command(
        name="translate",
        description="Toggle automatic JP → EN translation for Japanese forum notices",
    )
    async def translate(self, interaction: discord.Interaction, enabled: bool) -> None:
        self.bot.state.data.auto_translate = enabled
        self.bot.state.save()
        await interaction.response.send_message(
            f"Auto-translation (JP → EN) set to `{enabled}`.",
            ephemeral=True,
        )

    @app_commands.command(name="pause", description="Pause automatic forum polling")
    async def pause(self, interaction: discord.Interaction) -> None:
        self.bot.state.paused = True
        self.bot.state.save()
        await interaction.response.send_message("Forum polling paused.", ephemeral=True)

    @app_commands.command(name="resume", description="Resume automatic forum polling")
    async def resume(self, interaction: discord.Interaction) -> None:
        self.bot.state.paused = False
        self.bot.state.save()
        await interaction.response.send_message("Forum polling resumed.", ephemeral=True)

    @app_commands.command(name="check", description="Force an immediate forum poll right now")
    async def check(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            result = await self.bot.run_poll_cycle(force=True)
        except ProviderError as exc:
            await interaction.followup.send(f"Poll failed: `{exc}`", ephemeral=True)
            return
        msg = (
            f"Poll complete — sent `{len(result.posts_to_send)}` post(s), "
            f"seeded `{len(result.seeded_sources)}` source(s), "
            f"skipped `{len(result.skipped_posts)}` backlog post(s)."
        )
        if result.source_errors:
            msg += f"\nWarnings: `{result.source_errors}`"
        await interaction.followup.send(msg, ephemeral=True)

    @app_commands.command(name="test", description="Send a sample alert to the configured channel")
    async def test(self, interaction: discord.Interaction, ping: bool = False) -> None:
        channel_id = self.bot.state.effective_channel_id(self.bot.settings.discord_channel_id)
        if not channel_id:
            await interaction.response.send_message(
                "No alert channel configured yet. Run `/7dsgc channel` first.",
                ephemeral=True,
            )
            return
        target_channel = self.bot.get_channel(channel_id)
        if not isinstance(target_channel, discord.abc.Messageable):
            await interaction.response.send_message(
                f"Configured channel `{channel_id}` is not accessible.",
                ephemeral=True,
            )
            return

        ping_target = (
            self.bot.state.effective_ping_target(self.bot.settings.ping_target) if ping else ""
        )
        sample_post = ForumPost(
            source_key="en_news",
            source_label="7DS: Grand Cross • EN News",
            id="test-0",
            url="https://forum.netmarble.com/7ds_en/list/1/1",
            title="[Test] 7DSGC Stalkbot is connected!",
            body="Sample alert from `/7dsgc test` confirming embed and mention permissions.",
            category="Test",
            created_at=datetime.now(UTC),
            source_lang="en",
        )
        payload = build_notification(sample_post, ping_target)
        await target_channel.send(
            content=payload.content,
            embed=payload.embed,
            allowed_mentions=payload.allowed_mentions,
        )
        await interaction.response.send_message(
            f"Sent test alert to <#{channel_id}> (ping=`{ping}`).",
            ephemeral=True,
        )


class GrandCrossStalkBot(commands.Bot):
    """Always-on Discord bot polling official EN & JP 7DS: Grand Cross forums."""

    def __init__(self, settings: Settings) -> None:
        intents = discord.Intents.default()
        super().__init__(command_prefix="!", intents=intents)
        self.settings = settings
        self.state = StateStore(settings.state_file)
        self.http_client: httpx.AsyncClient | None = None
        self.poll_lock = asyncio.Lock()
        self.tree.add_command(GrandCrossGroup(self))

    async def setup_hook(self) -> None:
        self.http_client = httpx.AsyncClient(follow_redirects=True)
        if self.settings.discord_guild_id:
            guild = discord.Object(id=self.settings.discord_guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            logger.info("Synced /7dsgc slash commands to guild %s", self.settings.discord_guild_id)
        else:
            await self.tree.sync()
            logger.info("Synced /7dsgc slash commands globally")

        self.poll_loop.change_interval(seconds=self.settings.poll_interval_seconds)
        self.poll_loop.start()

    async def close(self) -> None:
        if self.poll_loop.is_running():
            self.poll_loop.cancel()
        if self.http_client is not None:
            await self.http_client.aclose()
            self.http_client = None
        await super().close()

    def _build_watcher(self) -> ForumWatcher:
        assert self.http_client is not None
        providers = create_providers(
            self.settings,
            self.http_client,
            enable_en_news=self.state.effective_enable_en_news(self.settings.enable_en_news),
            enable_en_dev_notes=self.state.effective_enable_en_dev_notes(
                self.settings.enable_en_dev_notes
            ),
            enable_jp_forum=self.state.effective_enable_jp_forum(self.settings.enable_jp_forum),
        )
        translator = Translator(
            client=self.http_client,
            provider=self.settings.translate_provider,
            deepl_api_key=self.settings.deepl_api_key,
        )
        return ForumWatcher(self.settings, self.state, providers, translator=translator)

    async def run_poll_cycle(self, *, force: bool = False) -> PollResult:
        async with self.poll_lock:
            watcher = self._build_watcher()
            result = await watcher.poll(force=force)

            if result.posts_to_send:
                channel_id = self.state.effective_channel_id(self.settings.discord_channel_id)
                ping_target = self.state.effective_ping_target(self.settings.ping_target)
                channel = self.get_channel(channel_id) if channel_id else None
                if isinstance(channel, discord.abc.Messageable):
                    for idx, post in enumerate(result.posts_to_send):
                        payload = build_notification(post, ping_target)
                        await channel.send(
                            content=payload.content,
                            embed=payload.embed,
                            allowed_mentions=payload.allowed_mentions,
                        )
                        watcher.mark_delivered(post)
                        if idx < len(result.posts_to_send) - 1:
                            await asyncio.sleep(1.5)
                else:
                    logger.warning(
                        "Found %d new post(s) but no valid alert channel is configured.",
                        len(result.posts_to_send),
                    )
            watcher.finish_poll(result)
            return result

    @tasks.loop(seconds=300)
    async def poll_loop(self) -> None:
        if self.state.paused:
            return
        try:
            await self.run_poll_cycle(force=False)
        except (ProviderAuthError, RateLimitError, ProviderError) as exc:
            logger.warning("Scheduled poll error: %s", exc)
        except Exception:
            logger.exception("Unexpected error during scheduled poll cycle")

    @poll_loop.before_loop
    async def before_poll_loop(self) -> None:
        await self.wait_until_ready()
