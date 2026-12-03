"""Subsonic XML response parsing."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterator
from itertools import islice

from melody.models import Album, Playlist, Track
from melody.subsonic.errors import SubsonicError

_NS = "{http://subsonic.org/restapi}"


def _find(parent: ET.Element, tag: str) -> ET.Element | None:
    el = parent.find(tag)
    if el is not None:
        return el
    return parent.find(f"{_NS}{tag}")


def _findall(parent: ET.Element, tag: str) -> list[ET.Element]:
    return list(_iter_children(parent, tag))


def _iter_children(parent: ET.Element, tag: str) -> Iterator[ET.Element]:
    qualified_tag = f"{_NS}{tag}"
    return (child for child in parent if child.tag == tag or child.tag == qualified_tag)


def _text(element: ET.Element | None, tag: str, default: str = "") -> str:
    if element is None:
        return default
    child = _find(element, tag)
    if child is None or child.text is None:
        return default
    return child.text


def _field(element: ET.Element, name: str, default: str = "") -> str:
    """Read a Subsonic field from an XML attribute or child element."""
    value = element.get(name)
    if value is not None:
        return value
    return _text(element, name, default)


def _int_field(element: ET.Element, name: str, default: int = 0) -> int:
    value = _field(element, name)
    try:
        return int(value)
    except ValueError:
        return default


def parse_track(element: ET.Element) -> Track:
    return Track(
        id=_field(element, "id"),
        title=_field(element, "title"),
        artist=_field(element, "artist"),
        album=_field(element, "album"),
        duration=_int_field(element, "duration"),
        play_count=_int_field(element, "playCount"),
        user_rating=_int_field(element, "userRating"),
    )


def parse_album_meta(element: ET.Element) -> Album:
    return Album(
        id=_field(element, "id"),
        name=_field(element, "name"),
        artist=_field(element, "artist"),
        tracks=(),
        play_count=_int_field(element, "playCount"),
        song_count=_int_field(element, "songCount"),
        user_rating=_int_field(element, "userRating"),
    )


def parse_album(element: ET.Element) -> Album:
    songs = _findall(element, "song")
    if not songs:
        songs = _findall(element, "entry")
    tracks = tuple(parse_track(s) for s in songs)
    return Album(
        id=_field(element, "id"),
        name=_field(element, "name"),
        artist=_field(element, "artist"),
        tracks=tracks,
        play_count=_int_field(element, "playCount"),
        song_count=_int_field(element, "songCount") or len(tracks),
        user_rating=_int_field(element, "userRating"),
    )


def parse_playlist_meta(element: ET.Element) -> Playlist:
    return Playlist(
        id=_field(element, "id"),
        name=_field(element, "name"),
        tracks=(),
        song_count=_int_field(element, "songCount"),
    )


def parse_playlist(element: ET.Element) -> Playlist:
    entries = _findall(element, "entry")
    tracks = tuple(parse_track(e) for e in entries)
    return Playlist(
        id=_field(element, "id"),
        name=_field(element, "name"),
        tracks=tracks,
    )


def find_search_result3(root: ET.Element) -> ET.Element | None:
    result = root.find(".//{http://subsonic.org/restapi}searchResult3")
    if result is None:
        result = root.find(".//searchResult3")
    return result


def search_result3_child_counts(result: ET.Element) -> dict[str, int]:
    counts: dict[str, int] = {}
    for child in result:
        tag = child.tag.split("}")[-1]
        counts[tag] = counts.get(tag, 0) + 1
    return counts


def parse_search_tracks(result: ET.Element, *, limit: int | None = None) -> list[Track]:
    """Parse track hits from a searchResult3 element (song and entry children)."""
    def unique_tracks() -> Iterator[Track]:
        seen_ids: set[str] = set()
        for tag in ("song", "entry"):
            for element in _iter_children(result, tag):
                track_id = _field(element, "id")
                if track_id and track_id not in seen_ids:
                    seen_ids.add(track_id)
                    yield parse_track(element)

    return list(islice(unique_tracks(), limit))


def parse_search_albums(result: ET.Element, *, limit: int | None = None) -> list[Album]:
    return [parse_album_meta(el) for el in islice(_iter_children(result, "album"), limit)]


def check_response_status(root: ET.Element) -> None:
    status = root.attrib.get("status")
    if status is None:
        status_el = _find(root, "status")
        status = status_el.text if status_el is not None else None
    if status == "ok":
        return
    error_el = _find(root, "error")
    code = error_el.get("code", "?") if error_el is not None else "?"
    message = error_el.get("message", "unknown error") if error_el is not None else "unknown error"
    raise SubsonicError(f"Subsonic error {code}: {message}")
