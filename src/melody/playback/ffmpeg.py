"""FFmpeg transcoding subprocess wrapper."""

from __future__ import annotations

import asyncio
import re
import shutil
from collections import deque
from collections.abc import AsyncIterator

from melody.logging import get_logger

logger = get_logger(__name__)

SAMPLE_RATE = 48000
CHANNELS = 2
BYTES_PER_SAMPLE = 2
# 40 ms frames align with Mumble's typical audio packet size and reduce overhead.
FRAME_DURATION_SEC = 0.04
PCM_FRAME_BYTES = int(SAMPLE_RATE * FRAME_DURATION_SEC * CHANNELS * BYTES_PER_SAMPLE)
_MAX_STDERR_LINES = 50
_SUBSONIC_AUTH_RE = re.compile(r"""([?&])(?:u|t|s)=[^&\s"'<>]+""")


def find_ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if path is None:
        raise RuntimeError("ffmpeg not found in PATH")
    return path


class FFmpegTranscoder:
    """Pipe encoded audio through FFmpeg to Mumble-compatible PCM."""

    def __init__(self) -> None:
        self._process: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_lines: deque[str] = deque(maxlen=_MAX_STDERR_LINES)
        self._released_to_drain = False

    @property
    def pcm_frame_bytes(self) -> int:
        return PCM_FRAME_BYTES

    async def start(self, *, input_format: str | None = None) -> None:
        """Decode audio from stdin pipe (legacy)."""
        if self._process is not None:
            await self.stop()
        ffmpeg = find_ffmpeg()
        args = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "warning",
            "-nostdin",
            "-filter_threads",
            "1",
            "-probesize",
            "1M",
            "-analyzeduration",
            "5M",
        ]
        if input_format:
            args.extend(["-f", input_format])
        args.extend(
            [
                "-i",
                "pipe:0",
                "-f",
                "s16le",
                "-acodec",
                "pcm_s16le",
                "-ar",
                str(SAMPLE_RATE),
                "-ac",
                str(CHANNELS),
                "pipe:1",
            ]
        )
        self._process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=2 * PCM_FRAME_BYTES,
        )
        self._stderr_task = asyncio.create_task(self._collect_stderr())

    async def start_from_url(
        self,
        url: str,
        *,
        probesize: str = "32k",
        analyzeduration: str = "500k",
    ) -> None:
        """Decode audio directly from an HTTP(S) stream URL."""
        if self._process is not None:
            await self.stop()
        ffmpeg = find_ffmpeg()
        args = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "warning",
            "-nostdin",
            "-filter_threads",
            "1",
            "-fflags",
            "discardcorrupt",
            "-flags",
            "low_delay",
            "-reconnect",
            "1",
            "-reconnect_streamed",
            "1",
            "-reconnect_delay_max",
            "5",
            "-probesize",
            probesize,
            "-analyzeduration",
            analyzeduration,
            "-threads",
            "1",
            "-i",
            url,
            "-vn",
            "-sn",
            "-dn",
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            str(CHANNELS),
            "pipe:1",
        ]
        self._process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=2 * PCM_FRAME_BYTES,
        )
        self._stderr_task = asyncio.create_task(self._collect_stderr())

    async def _collect_stderr(self) -> None:
        if self._process is None or self._process.stderr is None:
            return
        stderr = self._process.stderr
        while True:
            try:
                line = await stderr.readline()
            except ValueError:
                continue  # Ignore diagnostic lines longer than the pipe read limit.
            if not line:
                break
            text = line.decode(errors="replace").strip()
            if text:
                self._stderr_lines.append(_SUBSONIC_AUTH_RE.sub(r"\1[redacted]", text))

    async def write(self, data: bytes) -> None:
        if self._process is None or self._process.stdin is None:
            return
        if not data:
            return
        try:
            self._process.stdin.write(data)
            await self._process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            return

    async def close_input(self) -> None:
        if self._process and self._process.stdin:
            try:
                self._process.stdin.close()
                await self._process.stdin.wait_closed()
            except (BrokenPipeError, ConnectionResetError):
                pass

    async def read_pcm_frames(self) -> AsyncIterator[bytes]:
        if self._process is None or self._process.stdout is None:
            return
        stdout = self._process.stdout
        while True:
            try:
                yield await stdout.readexactly(PCM_FRAME_BYTES)
            except asyncio.IncompleteReadError as exc:
                if exc.partial:
                    yield exc.partial.ljust(PCM_FRAME_BYTES, b"\x00")
                return

    async def wait(self) -> int:
        if self._process is None:
            return -1
        if self._stderr_task:
            await self._stderr_task
        return await self._process.wait()

    def stderr_summary(self) -> str:
        return "; ".join(list(self._stderr_lines)[-5:])

    def kill_sync(self) -> None:
        """Force-kill FFmpeg and close pipes so readers unblock immediately."""
        proc = self._process
        if proc is None:
            return
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        if proc.stdin is not None:
            proc.stdin.close()
        for reader in (proc.stdout, proc.stderr):
            # StreamReader has no close method. Close its pipe even when reads are paused.
            transport = getattr(reader, "_transport", None)
            if transport is not None:
                transport.close()
        if self._stderr_task is not None and not self._stderr_task.done():
            self._stderr_task.cancel()

    def dispose_sync(self) -> None:
        """Release FFmpeg resources immediately without awaiting subprocess cleanup."""
        self.kill_sync()
        self._process = None
        self._stderr_task = None
        self._stderr_lines.clear()

    def terminate_sync(self) -> None:
        """Kill FFmpeg immediately without waiting (used during engine.stop())."""
        self.dispose_sync()

    async def _release_stderr_task(self) -> None:
        if self._stderr_task and not self._stderr_task.done():
            self._stderr_task.cancel()
            try:
                await self._stderr_task
            except asyncio.CancelledError:
                pass
        self._stderr_task = None

    async def stop(self) -> int:
        """Terminate FFmpeg if needed and release subprocess resources."""
        if self._process is None:
            return -1
        proc = self._process
        if proc.returncode is not None:
            code = proc.returncode
            await self._release_stderr_task()
            self._process = None
            return code
        stdout_transport = getattr(proc.stdout, "_transport", None)
        if stdout_transport is not None:
            stdout_transport.close()
        try:
            proc.terminate()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=1.0)
        except TimeoutError:
            self.kill_sync()
            await proc.wait()
        await self._release_stderr_task()
        code = proc.returncode if proc.returncode is not None else -1
        self._process = None
        return code
