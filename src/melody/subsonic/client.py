"""aiohttp-based Subsonic client for any Open Subsonic-compatible server."""

from __future__ import annotations

import hashlib
import logging
import secrets
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from itertools import islice
from typing import Any
from urllib.parse import urlencode

import aiohttp

from melody.logging import get_logger
from melody.models import SEARCH_BATCH_SIZE, Album, Playlist, Track
from melody.protocols import ISubsonicClient
from melody.subsonic.errors import (
    AlbumNotFoundError,
    PlaylistNotFoundError,
    StreamError,
    SubsonicAuthError,
    SubsonicError,
    TrackNotFoundError,
)
from melody.subsonic.xml_utils import (
    _field,
    _iter_children,
    check_response_status,
    find_search_result3,
    parse_album,
    parse_playlist,
    parse_playlist_meta,
    parse_search_albums,
    parse_search_tracks,
    parse_track,
    search_result3_child_counts,
)

logger = get_logger(__name__)

API_VERSION = "1.16.1"
CLIENT_NAME = "Melody"
DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=60, connect=15, sock_read=60)


class SubsonicClient(ISubsonicClient):
    """Subsonic REST client using token authentication."""

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._username = username
        self._password = password
        self._session = session
        self._owns_session = session is None

    @property
    def base_url(self) -> str:
        return self._base_url

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=DEFAULT_TIMEOUT)
        return self._session

    def _auth_params(self) -> dict[str, str]:
        salt = secrets.token_hex(8)
        token = hashlib.md5(f"{self._password}{salt}".encode()).hexdigest()  # noqa: S324
        return {
            "u": self._username,
            "t": token,
            "s": salt,
            "v": API_VERSION,
            "c": CLIENT_NAME,
            "f": "xml",
        }

    def _rest_url(self, endpoint: str, extra: dict[str, Any] | None = None) -> str:
        params = self._auth_params()
        if extra:
            params.update({k: str(v) for k, v in extra.items() if v is not None})
        query = urlencode(params)
        return f"{self._base_url}/rest/{endpoint}?{query}"

    async def _fetch_xml(self, endpoint: str, extra: dict[str, Any] | None = None) -> ET.Element:
        url = self._rest_url(endpoint, extra)
        session = self._get_session()
        try:
            async with session.get(url) as resp:
                if resp.status == 401:
                    raise SubsonicAuthError("Subsonic authentication failed")
                if resp.status >= 400:
                    body = (await resp.content.read(200)).decode(errors="replace")
                    raise SubsonicError(f"HTTP {resp.status} from {endpoint}: {body}")
                data = await resp.read()
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise SubsonicError(f"Network error calling {endpoint}: {type(exc).__name__}") from exc

        try:
            root = ET.fromstring(data)
        except ET.ParseError as exc:
            raise SubsonicError(f"Invalid XML from {endpoint}") from exc

        check_response_status(root)
        return root

    async def _search3(
        self,
        query: str,
        *,
        limit: int,
        song_offset: int = 0,
        album_offset: int = 0,
    ) -> ET.Element | None:
        """Call search3 with non-zero song/album counts (Octo Fiesta recommendation)."""
        root = await self._fetch_xml(
            "search3.view",
            {
                "query": query,
                "songCount": limit,
                "albumCount": limit,
                "artistCount": 0,
                "songOffset": song_offset or None,
                "albumOffset": album_offset or None,
            },
        )
        return find_search_result3(root)

    def _log_search3_result(
        self,
        query: str,
        kind: str,
        result: ET.Element | None,
        parsed_count: int,
    ) -> None:
        if result is None:
            logger.warning(
                "search3 query=%r kind=%s backend=%s: missing searchResult3 element",
                query,
                kind,
                self._base_url,
            )
            return

        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "search3 query=%r kind=%s backend=%s parsed=%s xml=%s",
                query,
                kind,
                self._base_url,
                parsed_count,
                search_result3_child_counts(result),
            )

    async def search_tracks(
        self, query: str, limit: int = SEARCH_BATCH_SIZE, *, offset: int = 0
    ) -> list[Track]:
        if limit <= 0:
            return []
        result = await self._search3(query, limit=limit, song_offset=offset)
        tracks = parse_search_tracks(result, limit=limit) if result is not None else []
        self._log_search3_result(query, "track", result, len(tracks))
        return tracks

    async def search_albums(
        self, query: str, limit: int = SEARCH_BATCH_SIZE, *, offset: int = 0
    ) -> list[Album]:
        if limit <= 0:
            return []
        result = await self._search3(query, limit=limit, album_offset=offset)
        albums = parse_search_albums(result, limit=limit) if result is not None else []
        self._log_search3_result(query, "album", result, len(albums))
        return albums

    async def search_playlists(
        self, query: str, limit: int = SEARCH_BATCH_SIZE, *, offset: int = 0
    ) -> list[Playlist]:
        if limit <= 0:
            return []
        root = await self._fetch_xml("getPlaylists.view")
        playlists_el = root.find(".//{http://subsonic.org/restapi}playlists")
        if playlists_el is None:
            playlists_el = root.find(".//playlists")
        if playlists_el is None:
            return []

        query_lower = query.lower()
        matching = (
            element for element in _iter_children(playlists_el, "playlist")
            if query_lower in _field(element, "name").lower()
        )
        matches = [parse_playlist_meta(el) for el in islice(matching, offset, offset + limit)]
        logger.info(
            "getPlaylists filter query=%r backend=%s count=%s",
            query,
            self._base_url,
            len(matches),
        )
        return matches

    async def get_playlist(self, playlist_id: str) -> Playlist:
        try:
            root = await self._fetch_xml("getPlaylist.view", {"id": playlist_id})
        except SubsonicError as exc:
            raise PlaylistNotFoundError(str(exc)) from exc

        playlist_el = root.find(".//{http://subsonic.org/restapi}playlist")
        if playlist_el is None:
            playlist_el = root.find(".//playlist")
        if playlist_el is None:
            raise PlaylistNotFoundError(f"Playlist {playlist_id} not found")
        playlist = parse_playlist(playlist_el)
        logger.info(
            "getPlaylist id=%s name=%r backend=%s track_count=%s",
            playlist_id,
            playlist.name,
            self._base_url,
            len(playlist.tracks),
        )
        return playlist

    async def get_album(self, album_id: str) -> Album:
        try:
            root = await self._fetch_xml("getAlbum.view", {"id": album_id})
        except SubsonicError as exc:
            raise AlbumNotFoundError(str(exc)) from exc

        album_el = root.find(".//{http://subsonic.org/restapi}album")
        if album_el is None:
            album_el = root.find(".//album")
        if album_el is None:
            raise AlbumNotFoundError(f"Album {album_id} not found")
        album = parse_album(album_el)
        logger.info(
            "getAlbum id=%s name=%r backend=%s track_count=%s",
            album_id,
            album.name,
            self._base_url,
            len(album.tracks),
        )
        if not album.tracks:
            logger.warning(
                "getAlbum id=%s name=%r returned 0 tracks backend=%s",
                album_id,
                album.name,
                self._base_url,
            )
        return album

    async def get_song(self, song_id: str) -> Track:
        try:
            root = await self._fetch_xml("getSong.view", {"id": song_id})
        except SubsonicError as exc:
            raise TrackNotFoundError(str(exc)) from exc

        song_el = root.find(".//{http://subsonic.org/restapi}song")
        if song_el is None:
            song_el = root.find(".//song")
        if song_el is None:
            raise TrackNotFoundError(f"Song {song_id} not found")
        return parse_track(song_el)

    def stream_url(self, song_id: str) -> str:
        return self._rest_url(
            "stream.view",
            {"id": song_id, "maxBitRate": 320, "format": "mp3"},
        )

    async def open_stream(self, song_id: str) -> tuple[str, AsyncIterator[bytes]]:
        """Return (Content-Type, audio byte stream)."""
        url = self.stream_url(song_id)
        session = self._get_session()

        try:
            resp = await session.get(url)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise StreamError(
                f"Stream network error for song {song_id}: {type(exc).__name__}"
            ) from exc

        if resp.status == 401:
            resp.release()
            raise SubsonicAuthError("Stream authentication failed")

        content_type = resp.headers.get("Content-Type", "")
        if resp.status >= 400 or any(kind in content_type.lower() for kind in ("xml", "json")):
            async with resp:
                body = (await resp.content.read(300)).decode(errors="replace")
            raise StreamError(f"Stream HTTP {resp.status} for song {song_id}: {body}")

        async def body() -> AsyncIterator[bytes]:
            total = 0
            try:
                async for chunk in resp.content.iter_chunked(64 * 1024):
                    if chunk:
                        total += len(chunk)
                        yield chunk
                if total == 0:
                    raise StreamError(f"Stream returned no audio data for song {song_id}")
                logger.debug(
                    "Stream complete song_id=%s bytes=%s content_type=%s",
                    song_id,
                    total,
                    content_type,
                )
            finally:
                resp.release()

        return content_type, body()

    async def stream(self, song_id: str) -> AsyncIterator[bytes]:
        _, audio = await self.open_stream(song_id)
        try:
            async for chunk in audio:
                yield chunk
        finally:
            closer = getattr(audio, "aclose", None)
            if closer is not None:
                await closer()

    async def close(self) -> None:
        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None
