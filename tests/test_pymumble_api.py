"""Guard against pymumble API mismatches (no libopus required)."""

from __future__ import annotations

import asyncio
import importlib.util
import struct
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from melody.mumble.connection import MumbleConnection
from melody.mumble.pymumble_util import load_melody_client
from melody.playback.ffmpeg import FRAME_DURATION_SEC, PCM_FRAME_BYTES


def _mumble_path(relative: str) -> Path:
    spec = importlib.util.find_spec("mumble")
    if spec is None or spec.origin is None:
        pytest.skip("mumble (pymumble 2) is not installed")
    return Path(spec.origin).parent / relative


def test_connection_rejected_error_exists() -> None:
    source = _mumble_path("errors.py").read_text(encoding="utf-8")
    assert "class ConnectionRejectedError" in source


def test_callbacks_use_handler_objects() -> None:
    source = _mumble_path("callbacks.py").read_text(encoding="utf-8")
    assert "class Callbacks" in source
    assert "text_message_received" in source
    assert "def set_handler" in source
    assert "def clear_handler" in source


def test_send_audio_replaces_sound_output() -> None:
    source = _mumble_path("mumble.py").read_text(encoding="utf-8")
    assert "self.send_audio = SendAudio" in source
    assert "sound_output" not in source


@pytest.mark.parametrize("complexity", [None, 7])
def test_stereo_player_skips_incoming_voice_and_keeps_music_on_reconnect(
    monkeypatch, complexity: int | None
) -> None:
    client = _melody_client(stereo=True)
    client.opus_complexity = complexity
    from mumble.constants import TCP_MSG_TYPE
    from mumble.mumble import MumbleUDP
    from mumble.Mumble_pb2 import ChannelState, CodecVersion, TextMessage, UserState
    from mumble.MumbleUDP_pb2 import Audio
    from opuslib import Encoder

    parse_voice = Mock(side_effect=AssertionError("incoming voice reached the audio parser"))
    monkeypatch.setattr(MumbleUDP, "decode_message", parse_voice)
    on_text = Mock()
    client.callbacks.text_message_received.set_handler(on_text)
    if complexity is None:
        complexity = Encoder(48_000, 2, client.get_codec_profile()).complexity

    for _ in range(2):
        client.init_connection()
        user = UserState(session=9, name="Speaker", channel_id=2, comment="ignored")
        client.dispatch_control_message(TCP_MSG_TYPE.UserState, user.SerializeToString())
        client.dispatch_control_message(
            TCP_MSG_TYPE.ChannelState,
            ChannelState(channel_id=2, name="Music", description="ignored").SerializeToString(),
        )
        assert client.users[9].name == "Speaker"
        assert client.users[9].sound is None
        assert client.users[9].comment is None
        assert "description" not in client.channels[2]
        assert not client.blobs

        payload = TextMessage(actor=9, message="hello")
        client.dispatch_control_message(TCP_MSG_TYPE.TextMessage, payload.SerializeToString())
        on_text.assert_called_with(payload)
        client.dispatch_control_message(TCP_MSG_TYPE.UDPTunnel, b"ignored voice payload")
        parse_voice.assert_not_called()

        codec = CodecVersion(alpha=0, beta=0, prefer_alpha=False, opus=True)
        client.dispatch_control_message(TCP_MSG_TYPE.CodecVersion, codec.SerializeToString())
        assert client.send_audio.encoder is not None
        assert client.send_audio.encoder.complexity == complexity
        client.control_socket = Mock()
        client.control_socket.send.side_effect = len
        assert client.send_audio.audio_per_packet == FRAME_DURATION_SEC
        client.send_audio.add_sound(bytes(PCM_FRAME_BYTES))
        client.send_audio.send_audio()

        packet = client.control_socket.send.call_args.args[0]
        assert struct.unpack_from("!HL", packet) == (TCP_MSG_TYPE.UDPTunnel, len(packet) - 6)
        assert Audio.FromString(packet[7:]).opus_data


@pytest.mark.parametrize("muted", [False, True])
def test_voice_setup_only_requests_unmute_when_needed(muted) -> None:
    client = _melody_client(stereo=True)
    from mumble.constants import TCP_MSG_TYPE
    from mumble.Mumble_pb2 import UserState

    client.init_connection()
    client.dispatch_control_message(
        TCP_MSG_TYPE.UserState,
        UserState(session=5, name="Player", self_mute=muted, self_deaf=muted).SerializeToString(),
    )
    client.users.set_myself(5)
    client.execute_command = Mock()
    connection = MumbleConnection("localhost", 64738, "Player", "")
    connection._mumble = client
    connection._ensure_voice_ready()

    if muted:
        client.execute_command.assert_called_once()
        assert client.execute_command.call_args.args[0].parameters == {
            "session": 5, "self_mute": False,
        }
    else:
        client.execute_command.assert_not_called()


async def test_pcm_clear_runs_on_the_sender_before_feeding_new_frames() -> None:
    connection = MumbleConnection("localhost", 64738, "Player", "")
    connection._connected = True
    audio = Mock(encoder=True)
    await connection.send_pcm(b"old")
    clearing = asyncio.create_task(connection.clear_send_audio())
    await asyncio.sleep(0)
    assert not clearing.done()

    await connection.send_pcm_batch([b"new-1", b"new-2"])
    await asyncio.to_thread(connection._pump_pcm, audio)
    await clearing

    assert audio.method_calls == [
        call.clear_buffer(),
        call.add_sound(b"new-1"),
        call.add_sound(b"new-2"),
    ]


async def test_disconnect_completes_pending_pcm_clear() -> None:
    connection = MumbleConnection("localhost", 64738, "Player", "")
    connection._connected = True
    clearing = asyncio.create_task(connection.clear_send_audio())
    await asyncio.sleep(0)

    await asyncio.to_thread(connection._handle_disconnected)

    await asyncio.wait_for(clearing, timeout=1)
    assert connection.get_buffer_size() == 0


def _melody_client(*, stereo: bool):
    _mumble_path("mumble.py")
    try:
        importlib.import_module("mumble.audio")
        client, _ = load_melody_client()
        return client("localhost", "Player", stereo=stereo, enable_audio=False, force_tcp_only=True)
    except Exception as exc:
        if "could not find opus library" in str(exc).lower():
            pytest.skip("libopus not available in this environment")
        raise


def test_clear_callbacks_helper_exists() -> None:
    calls: list[str] = []

    class _Callback:
        def clear_handler(self) -> None:
            calls.append("cleared")

    class _Callbacks:
        text_message_received = _Callback()
        connected = _Callback()
        disconnected = _Callback()
        user_updated = _Callback()
        user_removed = _Callback()
        user_created = _Callback()
        sound_received = _Callback()

    from melody.mumble.pymumble_util import clear_callbacks

    mumble = type("M", (), {"callbacks": _Callbacks()})()
    clear_callbacks(mumble)
    assert calls == ["cleared", "cleared", "cleared", "cleared", "cleared", "cleared", "cleared"]


def test_load_pymumble_imports_mumble_module() -> None:
    from melody.mumble.pymumble_util import load_pymumble

    try:
        pymumble, reject_error = load_pymumble()
    except Exception as exc:
        if "Opus" in str(exc):
            pytest.skip("libopus not available in this environment")
        raise
    assert pymumble.Mumble is not None
    assert reject_error.__name__ == "ConnectionRejectedError"
