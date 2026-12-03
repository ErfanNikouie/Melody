"""Search service — resolves queries via Subsonic."""

from __future__ import annotations

from melody.models import (
    MAX_SEARCH_PAGE_SIZE,
    SEARCH_BATCH_SIZE,
    CommandOptions,
    SearchMatch,
    SearchMode,
    SearchWeights,
)
from melody.protocols import ISubsonicClient
from melody.subsonic.search import (
    DEFAULT_SEARCH_WEIGHTS,
    rank_albums_top,
    rank_playlists_top,
    rank_tracks_top,
    resolve_search,
)


class SearchService:
    """Resolves user queries to ranked Subsonic matches."""

    def __init__(
        self,
        client: ISubsonicClient,
        weights: SearchWeights = DEFAULT_SEARCH_WEIGHTS,
        *,
        results_limit: int = 10,
    ) -> None:
        self._client = client
        self._weights = weights
        self._results_limit = min(results_limit, MAX_SEARCH_PAGE_SIZE)

    async def resolve(self, query: str, options: CommandOptions) -> SearchMatch | None:
        return await resolve_search(self._client, query, options.search_mode, weights=self._weights)

    async def search_top(
        self,
        query: str,
        options: CommandOptions,
        *,
        limit: int | None = None,
    ) -> list[SearchMatch]:
        """Return one page of matches, keeping ranking independent of page size."""
        mode = options.search_mode
        size = limit if limit is not None else options.page_size or self._results_limit
        if size <= 0 or not (query := query.strip()):
            return []
        size = min(size, MAX_SEARCH_PAGE_SIZE)
        start = ((options.page or 1) - 1) * size
        end = start + size
        # Rank fixed-size batches so splitting them across pages never changes their order.
        batch_start, start_in_batch = divmod(start, SEARCH_BATCH_SIZE)
        offset = batch_start * SEARCH_BATCH_SIZE
        count = ((end - 1) // SEARCH_BATCH_SIZE - batch_start + 1) * SEARCH_BATCH_SIZE

        if mode == SearchMode.TRACK:
            items = await self._client.search_tracks(query, count, offset=offset)
            rank = rank_tracks_top
        elif mode == SearchMode.PLAYLIST:
            items = await self._client.search_playlists(query, count, offset=offset)
            rank = rank_playlists_top
        else:
            items = await self._client.search_albums(query, count, offset=offset)
            rank = rank_albums_top

        results: list[SearchMatch] = []
        for index in range(0, len(items), SEARCH_BATCH_SIZE):
            batch = items[index : index + SEARCH_BATCH_SIZE]
            take = min(len(batch), start_in_batch + size - len(results))
            ranked = rank(query, batch, self._weights, limit=take)
            results.extend(ranked[start_in_batch:])
            start_in_batch = 0
        return results
