"""Tests for Mumble chat routing during playback."""

from __future__ import annotations

import asyncio
import queue
import threading
from unittest.mock import MagicMock

import pytest

from melody.mumble.connection import MumbleConnection, _ChatOutbound, _PCM_STOP


def test_routes_chat_via_pcm_when_writer_alive() -> None:
    connection = MumbleConnection("localhost", 64738, "player", "", stereo=True)
    assert not connection._routes_chat_via_pcm()  # noqa: SLF001

    connection._pcm_writer = MagicMock()  # noqa: SLF001
    connection._pcm_writer.is_alive.return_value = True
    assert connection._routes_chat_via_pcm()  # noqa: SLF001


@pytest.mark.asyncio
async def test_send_channel_message_serializes_through_pcm_writer() -> None:
    connection = MumbleConnection("localhost", 64738, "player", "", stereo=True)
    loop = asyncio.get_running_loop()
    connection._loop = loop  # noqa: SLF001
    connection._accept_events = True  # noqa: SLF001

    mumble = MagicMock()
    mumble.is_alive.return_value = True
    channel = MagicMock()
    mumble.channels = {5: channel}
    connection._mumble = mumble  # noqa: SLF001

    stop = threading.Event()

    def writer() -> None:
        while not stop.is_set():
            try:
                item = connection._pcm_queue.get(timeout=0.05)  # noqa: SLF001
            except Exception:
                continue
            if item is _PCM_STOP:
                break
            if isinstance(item, _ChatOutbound):
                ok = connection._dispatch_chat_sync(item)  # noqa: SLF001
                if item.done is not None:
                    loop.call_soon_threadsafe(item.done.set_result, ok)

    connection._pcm_writer = threading.Thread(target=writer, daemon=True)  # noqa: SLF001
    connection._pcm_writer.start()

    ok = await connection.send_channel_message(5, "hello")
    stop.set()
    connection._pcm_writer.join(timeout=1.0)

    assert ok
    channel.send_text_message.assert_called_once_with("hello")
