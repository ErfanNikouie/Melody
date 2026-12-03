"""Search result ranking for Subsonic queries."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import replace
from itertools import islice
from operator import itemgetter
from typing import Protocol

from melody.logging import get_logger
from melody.models import Album, Playlist, SearchMatch, SearchMode, SearchWeights, Track
from melody.protocols import ISubsonicClient

logger = get_logger(__name__)

_TOKEN_RE = re.compile(r"\w+")

DEFAULT_SEARCH_WEIGHTS = SearchWeights()


class _HasPopularity(Protocol):
    play_count: int
    user_rating: int


def _normalize(text: str) -> str:
    return " ".join(text.lower().split())


class _Query:
    def __init__(self, query: str) -> None:
        self.text = _normalize(query)
        self.tokens = set(_TOKEN_RE.findall(self.text))

    def score(self, name: str, artist: str = "") -> int:
        name = _normalize(name)
        artist = _normalize(artist)
        combined = f"{artist} {name}".strip() if artist else name
        if self.text in (name, combined):
            return 100
        if name.startswith(self.text) or combined.startswith(self.text):
            return 60
        if not self.tokens:
            return 0
        overlap = len(self.tokens.intersection(_TOKEN_RE.findall(combined))) / len(self.tokens)
        return int(40 * overlap)


def relevance_score_track(query: str, track: Track) -> int:
    return _Query(query).score(track.title, track.artist)


def relevance_score_playlist(query: str, playlist: Playlist) -> int:
    return _Query(query).score(playlist.name)


def relevance_score_album(query: str, album: Album) -> int:
    return _Query(query).score(album.name, album.artist)


def popularity_norm_play_count(play_count: int, max_play_count: int) -> float:
    """Log-scaled play count in 0.0–1.0."""
    if play_count <= 0 or max_play_count <= 0:
        return 0.0
    return math.log1p(play_count) / math.log1p(max_play_count)


def popularity_norm_rating(user_rating: int) -> float:
    """Subsonic user rating (1–5) in 0.0–1.0."""
    if user_rating <= 0:
        return 0.0
    return min(1.0, user_rating / 5.0)


def popularity_score(item: _HasPopularity, max_play_count: int) -> float:
    """Combined popularity signal in 0.0–1.0."""
    play = popularity_norm_play_count(item.play_count, max_play_count)
    rating = popularity_norm_rating(item.user_rating)
    if play > 0 and rating > 0:
        return 0.7 * play + 0.3 * rating
    return max(play, rating)


def playlist_popularity_score(playlist: Playlist, max_song_count: int) -> float:
    """Playlists rarely expose play counts; use size as a weak signal."""
    if playlist.song_count <= 0 or max_song_count <= 0:
        return 0.0
    return math.log1p(playlist.song_count) / math.log1p(max_song_count)


def combined_score(
    relevance: int, popularity: float, weights: SearchWeights = DEFAULT_SEARCH_WEIGHTS
) -> int:
    """Merge relevance (0–100) and popularity (0–1) using configured weights."""
    rel_w = weights.relevance_percent / 100.0
    pop_w = weights.popularity_percent / 100.0
    return int(round(relevance * rel_w + popularity * 100.0 * pop_w))


def _rank_top[Item](
    items: list[Item],
    score: Callable[[Item], int],
    match: Callable[[int, Item], SearchMatch],
    limit: int,
) -> list[SearchMatch]:
    if not items or limit <= 0:
        return []
    scored = ((score(item), item) for item in items)
    if limit == 1:
        return [match(*max(scored, key=itemgetter(0)))]
    ranked = sorted(scored, key=itemgetter(0), reverse=True)
    return [match(*entry) for entry in islice(ranked, limit)]


def rank_tracks_top(
    query: str,
    tracks: list[Track],
    weights: SearchWeights = DEFAULT_SEARCH_WEIGHTS,
    *,
    limit: int = 10,
) -> list[SearchMatch]:
    query_score = _Query(query)
    max_play = max((track.play_count for track in tracks), default=0)

    def score(track: Track) -> int:
        rel = query_score.score(track.title, track.artist)
        pop = popularity_score(track, max_play)
        return combined_score(rel, pop, weights)

    return _rank_top(
        tracks, score, lambda value, track: SearchMatch("track", value, track=track), limit
    )


def rank_playlists_top(
    query: str,
    playlists: list[Playlist],
    weights: SearchWeights = DEFAULT_SEARCH_WEIGHTS,
    *,
    limit: int = 10,
) -> list[SearchMatch]:
    query_score = _Query(query)
    max_songs = max((p.song_count for p in playlists), default=0)

    def score(playlist: Playlist) -> int:
        rel = query_score.score(playlist.name)
        pop = playlist_popularity_score(playlist, max_songs)
        return combined_score(rel, pop, weights)

    return _rank_top(
        playlists, score, lambda value, playlist: SearchMatch("playlist", value, playlist=playlist),
        limit,
    )


def rank_albums_top(
    query: str,
    albums: list[Album],
    weights: SearchWeights = DEFAULT_SEARCH_WEIGHTS,
    *,
    limit: int = 10,
) -> list[SearchMatch]:
    query_score = _Query(query)
    max_play = max((album.play_count for album in albums), default=0)

    def score(album: Album) -> int:
        rel = query_score.score(album.name, album.artist)
        pop = popularity_score(album, max_play)
        return combined_score(rel, pop, weights)

    return _rank_top(
        albums, score, lambda value, album: SearchMatch("album", value, album=album), limit
    )


def rank_tracks(
    query: str, tracks: list[Track], weights: SearchWeights = DEFAULT_SEARCH_WEIGHTS
) -> SearchMatch | None:
    return next(iter(rank_tracks_top(query, tracks, weights, limit=1)), None)


def rank_playlists(
    query: str, playlists: list[Playlist], weights: SearchWeights = DEFAULT_SEARCH_WEIGHTS
) -> SearchMatch | None:
    return next(iter(rank_playlists_top(query, playlists, weights, limit=1)), None)


def rank_albums(
    query: str, albums: list[Album], weights: SearchWeights = DEFAULT_SEARCH_WEIGHTS
) -> SearchMatch | None:
    return next(iter(rank_albums_top(query, albums, weights, limit=1)), None)


# Backwards-compatible aliases for tests
score_track = relevance_score_track
score_playlist = relevance_score_playlist
score_album = relevance_score_album


def pick_best_match(
    query: str,
    track_match: SearchMatch | None,
    playlist_match: SearchMatch | None,
) -> SearchMatch | None:
    """Pick the best overall match; prefer tracks on tie."""
    if track_match is None:
        return playlist_match
    if playlist_match is not None and playlist_match.score > track_match.score:
        return playlist_match
    return track_match


_OCTO_FIESTA_HINT = (
    "for streaming-provider content, point SUBSONIC_URL at Octo Fiesta (e.g. port 5274)"
)


def _empty_results_log_hint(backend: str, kind: str) -> str:
    if "5274" in backend:
        return (
            f"0 {kind} results from Octo Fiesta ({backend}) — "
            "try a shorter query, confirm the streaming provider is configured, "
            "or use track search (default) without -a"
        )
    return f"0 {kind} results from {backend} — {_OCTO_FIESTA_HINT}"


async def resolve_search(
    client: ISubsonicClient,
    query: str,
    mode: SearchMode,
    weights: SearchWeights = DEFAULT_SEARCH_WEIGHTS,
) -> SearchMatch | None:
    """Search Subsonic and return the best ranked match."""
    if not query or not query.strip():
        return None

    query = query.strip()
    backend = getattr(client, "base_url", "unknown")
    logger.info("Search start query=%r mode=%s backend=%s", query, mode.value, backend)

    if mode == SearchMode.ALBUM:
        match = rank_albums(query, await client.search_albums(query), weights)
        if match and match.album:
            match = replace(match, album=await client.get_album(match.album.id))
    elif mode == SearchMode.PLAYLIST:
        match = rank_playlists(query, await client.search_playlists(query), weights)
        if match and match.playlist:
            match = replace(match, playlist=await client.get_playlist(match.playlist.id))
    else:
        match = rank_tracks(query, await client.search_tracks(query), weights)

    if match is not None:
        logger.info(
            "Search matched query=%r mode=%s name=%r score=%s",
            query,
            mode.value,
            match.display_name,
            match.score,
        )
    elif mode != SearchMode.PLAYLIST:
        logger.warning(
            "Search returned 0 results query=%r — %s",
            query,
            _empty_results_log_hint(backend, mode.value),
        )
    return match
