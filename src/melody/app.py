"""Melody application orchestrator."""

from __future__ import annotations

import asyncio
import signal

from melody.commands.handler import CommandHandler
from melody.commands.parser import CommandParser
from melody.config import Settings
from melody.logging import get_logger, setup_logging
from melody.models import SearchWeights
from melody.mumble.orchestrator import MumbleOrchestrator
from melody.mumble.player_pool import PlayerPool
from melody.services.search import SearchService
from melody.subsonic.client import SubsonicClient

logger = get_logger(__name__)


class MelodyApp:
    """Top-level application wiring all components."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._subsonic = SubsonicClient(
            settings.subsonic_url,
            settings.subsonic_username,
            settings.subsonic_password,
        )
        prefixes = settings.prefixes
        aliases = settings.command_aliases
        self._parser = CommandParser(prefixes, aliases)
        self._search = SearchService(
            self._subsonic,
            weights=SearchWeights(
                relevance_percent=settings.search_relevance_percent,
                popularity_percent=settings.search_popularity_percent,
            ),
            results_limit=settings.search_results_limit,
        )
        prefix = prefixes[0] if prefixes else "m/"
        self._handler = CommandHandler(
            self._search,
            command_prefix=prefix,
            command_aliases=aliases,
            list_window_size=settings.list_window_size,
        )
        self._pool = PlayerPool(settings, self._subsonic)
        self._orchestrator = MumbleOrchestrator(
            settings,
            self._parser,
            self._handler,
            self._pool,
        )
        self._shutdown_event = asyncio.Event()

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        self._install_signal_handlers(loop)

        try:
            try:
                await self._orchestrator.start(loop)
            except RuntimeError:
                logger.exception("Failed to start Melody coordinator")
                return

            logger.info(
                "Melody running (coordinator=%s, player_mode=%s, subsonic=%s)",
                self._settings.mumble_username,
                self._settings.player_mode,
                self._settings.subsonic_url,
            )
            await self._shutdown_event.wait()
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        try:
            await self._orchestrator.stop()
        finally:
            await self._subsonic.close()
        logger.info("Melody shut down")

    def _install_signal_handlers(self, loop: asyncio.AbstractEventLoop) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, lambda: self._shutdown_event.set())
            except NotImplementedError:
                signal.signal(
                    sig, lambda _s, _f: loop.call_soon_threadsafe(self._shutdown_event.set)
                )


def create_app(settings: Settings | None = None) -> MelodyApp:
    settings = settings or Settings()  # type: ignore[call-arg]
    setup_logging(settings.log_level)
    return MelodyApp(settings)
