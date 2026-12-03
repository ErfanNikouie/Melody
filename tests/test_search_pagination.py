"""Exercise command pagination through the Subsonic response parser."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock

import pytest

from melody.commands.handler import CommandHandler
from melody.commands.parser import CommandParser
from melody.models import Track
from melody.services.search import SearchService
from melody.subsonic.client import SubsonicClient


@pytest.mark.parametrize(
    ("flag", "tag", "count", "offset"),
    [
        ("-t", "song", "songCount", "songOffset"),
        ("-a", "album", "albumCount", "albumOffset"),
        ("-p", "playlist", None, None),
    ],
)
async def test_pages_keep_order_and_fetch_later_matches(flag, tag, count, offset) -> None:
    calls = []

    async def fetch(endpoint, params=None):
        calls.append((endpoint, params))
        root = ET.Element("subsonic-response", status="ok")
        if tag == "playlist":
            assert endpoint == "getPlaylists.view"
            items = ET.SubElement(root, "playlists")
            ET.SubElement(items, tag, id="other", name="Different")
            hits = range(53)
        else:
            assert endpoint == "search3.view"
            assert params["query"] == "song"
            items = ET.SubElement(root, "searchResult3")
            start = params[offset] or 0
            hits = range(start, min(start + params[count], 53))
        for index in hits:
            name = "Song" if index % 20 == 19 else f"Song {index}"
            ET.SubElement(
                items,
                tag,
                id=str(index),
                name=name,
                title=name,
                playCount=str(index),
                songCount=str(index),
            )
        return root

    client = SubsonicClient("http://example.test", "user", "password")
    client._fetch_xml = fetch
    service = SearchService(client)
    parser = CommandParser(["m/"])

    async def search(options: str):
        command = parser.parse(f"m/search {flag} {options} song")
        assert command and command.query and command.error is None
        matches = await service.search_top(command.query, command.options)
        return [getattr(match, "track" if tag == "song" else tag).id for match in matches]

    first = await search("")
    second = await search("--page 2")
    third = await search("--page 3")
    if offset:
        assert calls[-1][1][offset] == 20
    assert first[0] == "19"
    assert third[0] == "39"
    assert len(set(first + second + third)) == 30
    assert await search("--page-size 25") == first + second + third[:5]
    assert len(await search("--page 2 --page-size 50")) == 3
    assert await search("--page 9") == []


async def test_search_page_feedback_handles_empty_invalid_and_long_results() -> None:
    tracks = [Track(str(i), "<long&>" * 80 + str(i), "") for i in range(50)]
    client = AsyncMock(spec=SubsonicClient)
    client.search_tracks.side_effect = lambda _query, count, *, offset: tracks[offset:offset+count]
    handler = CommandHandler(SearchService(client))
    feedback = AsyncMock()
    parser = CommandParser(["m/"])

    await handler.handle_search(parser.parse("m/search --page-size=0 long"), feedback)
    client.search_tracks.assert_not_awaited()
    assert "from 1 to 50" in feedback.await_args.args[0]

    feedback.reset_mock()
    await handler.handle_search(parser.parse("m/search --page-size=50 LONG"), feedback)
    replies = [call.args[0] for call in feedback.await_args_list[1:]]
    assert len(replies) > 1
    assert all("Page 1" in reply and len(reply.encode()) <= 4000 for reply in replies)
    assert all("&lt;long&amp;&gt;" in reply for reply in replies)
    assert sum(reply.count(".</span>") for reply in replies) == 50

    feedback.reset_mock()
    await handler.handle_search(parser.parse("m/search long --page 99"), feedback)
    assert "No results on page 99" in feedback.await_args.args[0]
