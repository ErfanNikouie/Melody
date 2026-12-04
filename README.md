# Melody

A production-quality Mumble music bot that streams music from any **Subsonic-compatible** backend (Navidrome, Airsonic, Gonic, Jellyfin Subsonic plugin, and others). Each Mumble channel gets its own independent queue and playback session.

## Features

- Per-channel queues with history, repeat, and shuffle
- Real-time streaming via Subsonic `stream.view` — tracks are never fully downloaded
- FFmpeg transcoding to Mumble-compatible PCM (48 kHz, 16-bit stereo)
- **Multi-channel playback** — one `MelodyPlayer` connection per active channel (true simultaneous playback)
- **Whisper commands** — whisper `Melody` from any channel; coordinator assigns a player to your channel
- Auto-release players when channels are empty; automatic reconnect if kicked
- Configurable command prefixes (`m/`, `melody/`, `/`, etc.)

## Architecture

Dependencies flow **one way** — outer layers depend on inner layers; nothing imports upward.

```mermaid
flowchart TB
  subgraph App [MelodyApp]
    Orch[MumbleOrchestrator]
    Pool[PlayerPool]
    Coord[CoordinatorBot]
    Orch --> Coord
    Orch --> Pool
  end

  subgraph Players [MelodyPlayer connections]
    P1[MelodyPlayer-1]
    P2[MelodyPlayer-2]
  end

  subgraph Channel [Per channel]
    CS[ChannelSession]
    PE[PlaybackEngine]
    CS --> PE
  end

  User -->|whisper| Coord
  Coord -->|assign| Pool
  Pool --> P1
  Pool --> P2
  P1 --> CS
  P2 --> CS
  PE --> Subsonic[SubsonicClient]
```

### Two-bot model

| User | Role |
|------|------|
| **Melody** | Coordinator — stays in root, receives whispers (and optional root chat), routes commands |
| **MelodyPlayer-*** | One connection per active channel — joins channel, plays audio, accepts local commands |

Whisper `Melody` from any channel with `m/play …`. Melody assigns a `MelodyPlayer` to **your current channel**. Multiple channels can play simultaneously up to `PLAYER_POOL_SIZE`.

Both Melody and MelodyPlayer connections use **automatic reconnect** if disconnected or kicked — no container restart needed.

### Dependency rules

| Layer | May import from |
|-------|-----------------|
| **Core** (`models`, `protocols`, `config`, `logging`) | stdlib only |
| **Subsonic** | Core |
| **Playback** | Core, Subsonic protocols |
| **Services** | Core, Subsonic |
| **Commands** | Core, Services, Protocols |
| **Mumble** | Core, Playback, Commands, Subsonic protocols |
| **App** | All layers (composition root) |

No layer imports from Mumble or App. Commands talk to sessions through `IChannelSession`, not concrete `ChannelSession`.

### Components

| Component | Responsibility |
|-----------|----------------|
| **MumbleOrchestrator** | Wires coordinator + player pool, routes whisper commands |
| **CoordinatorBot** | `Melody` user in root; receives whispers |
| **PlayerPool** | Assigns/releases `MelodyPlayer` connections per channel |
| **MumbleConnection** | Reconnecting pymumble wrapper (survives kicks) |
| **ChannelSession** | Per-channel queue, playback, grace disconnect timer |
| **CommandParser** | Parses prefixed chat commands and options |
| **CommandHandler** | Executes commands via `IChannelSession` and `SearchService` |
| **SearchService** | Resolves queries to ranked Subsonic matches |
| **QueueManager** | History, current track, upcoming queue, repeat/shuffle |
| **PlaybackEngine** | Streams from Subsonic, transcodes via FFmpeg, sends PCM |
| **ISubsonicClient** | Backend-agnostic Subsonic API interface (in `protocols`) |
| **SubsonicClient** | aiohttp implementation for any Open Subsonic server |

### Audio pipeline

1. HTTP stream from Subsonic `stream.view` (FFmpeg reads the URL directly)
2. FFmpeg transcodes encoded audio → s16le 48 kHz stereo PCM
3. PCM frames sent to Mumble via [PyMumble](https://github.com/oopsbagel/pymumble)

MelodyPlayer sends music and discards incoming voice as soon as the Mumble
transport identifies a voice frame. Each player keeps an outgoing Opus encoder
and skips receive buffers and decoders for other users.

## Supported Subsonic backends

Melody uses the standard [Subsonic REST API](https://www.subsonic.org/pages/api.jsp) and works with any compatible server:

- [Navidrome](https://www.navidrome.org/) (primary target, including behind [Octo Fiesta](https://github.com/V1ck3s/octo-fiesta))
- [Airsonic-Advanced](https://github.com/airsonic-advanced/airsonic-advanced)
- [Gonic](https://github.com/sentriz/gonic)
- [Jellyfin](https://jellyfin.org/) (Subsonic plugin)
- Other Open Subsonic-compatible servers

No Navidrome-specific code is used.

## Requirements

- Python 3.12+
- FFmpeg
- libopus (required by [PyMumble](https://github.com/oopsbagel/pymumble) for audio encoding)

## Docker deployment

1. Copy the example environment file:

```bash
cp .env.example .env
```

2. Edit `.env` with your Mumble and Subsonic credentials.

3. Start the bot:

```bash
docker compose up -d
```

4. View logs:

```bash
docker compose logs -f melody
```

The container runs as a non-root `melody` user and includes FFmpeg.

## Local development

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux/macOS
source .venv/bin/activate

pip install -e ".[dev]"
cp .env.example .env
# Edit .env with your settings

python -m melody
```

Run tests:

```bash
pytest
```

## Environment variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `SUBSONIC_URL` | Yes | — | Base URL of Subsonic server (e.g. `https://music.example.com`) |
| `SUBSONIC_USERNAME` | Yes | — | Subsonic username |
| `SUBSONIC_PASSWORD` | Yes | — | Subsonic password |
| `MUMBLE_HOST` | Yes | — | Mumble server hostname |
| `MUMBLE_PORT` | No | `64738` | Mumble server port |
| `MUMBLE_USERNAME` | Yes | — | Coordinator username (`Melody`) — receives whispers |
| `MUMBLE_PASSWORD` | No | `""` | Mumble server password for coordinator |
| `MUMBLE_CERTFILE` | No | — | Path to Mumble client certificate (`.pem`) for registered users |
| `MUMBLE_KEYFILE` | No | — | Path to private key for `MUMBLE_CERTFILE` (`.pem`) |
| `PLAYER_MODE` | No | `pool` | `pool` (fixed slots) or `per_channel` (`MelodyPlayer-{channel}`) |
| `PLAYER_POOL_SIZE` | No | `5` | Max simultaneous channels when `PLAYER_MODE=pool` |
| `PLAYER_USERNAME_PREFIX` | No | `MelodyPlayer` | Prefix for player usernames |
| `PLAYER_PASSWORD` | No | `""` | Password for player accounts (empty if server allows) |
| `COORDINATOR_ACCEPT_ROOT_MESSAGES` | No | `true` | Also accept commands in root channel chat |
| `COMMAND_PREFIXES` | No | `m/,melody/,/` | Comma-separated command prefixes |
| `DISCONNECT_GRACE_PERIOD` | No | `300` | Seconds before leaving empty channels |
| `STARTING_VOLUME` | No | `100` | Initial playback volume per channel (0–100) |
| `FFMPEG_PROBESIZE` | No | `32k` | FFmpeg stream probe size (raise if playback fails to start) |
| `FFMPEG_ANALYZEDURATION` | No | `500k` | FFmpeg stream analyze duration |
| `PCM_TARGET_BUFFER_MS` | No | `80` | Target Mumble outbound audio buffer before pacing |
| `PCM_MAX_PREBUFFER_FRAMES` | No | `6` | Max PCM frames to buffer before playback starts |
| `PCM_PREBUFFER_BATCH_SIZE` | No | `1` | PCM frames per send during prebuffer |
| `MUMBLE_OPUS_COMPLEXITY` | No | Opus default | Encoding effort (0–10). Lower values trade audio quality for less CPU |
| `SEARCH_RELEVANCE_PERCENT` | No | `85` | Weight for title/artist match (0–100) |
| `SEARCH_POPULARITY_PERCENT` | No | `15` | Weight for play count / rating (0–100) |
| `SEARCH_RESULTS_LIMIT` | No | `10` | Default results per search page, capped at 50 |
| `LOG_LEVEL` | No | `INFO` | Log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |

`SEARCH_RELEVANCE_PERCENT` and `SEARCH_POPULARITY_PERCENT` **must sum to 100**.

## Commands

**Whisper `Melody`** from any channel (recommended), or type in root if `COORDINATOR_ACCEPT_ROOT_MESSAGES=true`. You can also whisper the channel's `MelodyPlayer` directly once it is active.

Commands use a configured prefix:

| Command | Description |
|---------|-------------|
| `play [options] [query]` | Search and add to queue; starts playback if idle |
| `search [options] [query]` | Show a page of search results without starting playback |
| `stop` | Stop playback, clear queue and history |
| `pause` | Pause playback |
| `resume` | Resume playback |
| `next` | Skip to next track (announces the new track) |
| `back` | Return to previous track |
| `list` | Show the queue with progress and play/pause status |
| `current` | Show the now-playing track with elapsed/total time |
| `volume [level]` | Show or set playback volume (0–100) |
| `help` | Show all commands and usage |
| `quit` / `exit` | Stop, leave channel, destroy session |

### Command aliases

Set `OVERRIDE_<COMMAND>_ALIAS` in `.env` to a comma-separated list or a JSON array.

```dotenv
OVERRIDE_PLAY_ALIAS=p,enqueue
OVERRIDE_SEARCH_ALIAS='["find","lookup"]'
```

With the default prefixes, `m/p`, `m/enqueue`, and `m/play` all run `play`.
Aliases are case-insensitive and appear in `help`. Use a single word per alias
with letters, digits, underscores, or hyphens, starting with a letter, digit, or underscore.
Each name can refer to only one command. Restart Melody to load changes. For Docker Compose,
recreate the container to load the updated `.env`.

### Options

| Option | Description |
|--------|-------------|
| `-t`, `--track` | Search tracks only (default when no type is specified) |
| `-p`, `--playlist` | Search playlists only |
| `-a`, `--album` | Search albums and queue every track from the best match |
| `-r`, `--repeat` | Enable repeat (track, playlist, or album; `play` only) |
| `-s`, `--shuffle` | Shuffle upcoming queue (`play` only) |
| `--page N` | Show page N, starting at 1 (`search` only) |
| `--page-size N` | Show 1–50 results per page (`search` only) |

Options may appear before or after the query.

Search defaults to page 1 and uses `SEARCH_RESULTS_LIMIT` when you omit `--page-size`.
Repeat the query with the same page size and a higher page number to continue.
Melody ranks batches of 20 backend matches in place, so changing page size keeps the same result order
as long as the backend returns the same matches in the same order. Track and album pagination
requires the backend to honor offsets in `search3`.

Melody uses **HTML formatting** in chat replies (colors, bold, emoji). Your Mumble server must allow HTML messages (Murmur `allowhtml=true`, enabled by default).

### Search ranking

Results for `play` and `search` combine **relevance** (title/artist/album match) and **popularity** (`playCount` / `userRating` from your Subsonic server, when available). Tune the balance in `.env`:

```env
SEARCH_RELEVANCE_PERCENT=85
SEARCH_POPULARITY_PERCENT=15
SEARCH_RESULTS_LIMIT=10
LIST_WINDOW_SIZE=50
```

Both relevance and popularity values must sum to **100**. Higher relevance favors exact matches; higher popularity favors tracks and albums you play more often. `LIST_WINDOW_SIZE` limits how many tracks `list` shows around the current track (default 50).

### Multi-line commands

Send several commands in one message — each line is parsed separately:

```
m/play song one
m/play song two
m/list
```

### Volume

Volume applies to the channel's player immediately and persists for that session (default **100%**).

| Form | Description |
|------|-------------|
| `volume` | Show current volume |
| `volume 75` or `volume 75%` | Set absolute level (0–100) |
| `volume up` / `volume down` | Increase or decrease by 10% |
| `volume +15` / `volume -15` | Adjust relative to current level |

### Examples

```
m/play never gonna give you up
m/search -p workout
m/search -a live sessions --page 2 --page-size 5
m/play -a dark side of the moon
/play -t queen bohemian rhapsody
m/play -r -s rock classics
m/list
m/current
m/help
/stop
m/next
melody/back
m/volume
m/volume 50
melody/volume up
/volume -10
/quit
```

## Troubleshooting

### `ffmpeg not found in PATH`

Install FFmpeg and ensure it is on your `PATH`. The Docker image includes FFmpeg automatically.

### `Could not find opus library`

Install libopus:

```bash
# Debian/Ubuntu
sudo apt install libopus0

# macOS
brew install opus
```

### Slow stream startup (Octo Fiesta / Navidrome)

Some backends delay the first bytes of a stream. Melody waits up to 30 seconds for FFmpeg to produce the first PCM frame. If playback still fails, try increasing `FFMPEG_PROBESIZE` and `FFMPEG_ANALYZEDURATION` in `.env`, then check Subsonic logs and verify `stream.view` works in a browser with the same credentials.

### Mumble connection denied

- Verify `MUMBLE_HOST`, `MUMBLE_PORT`, and `MUMBLE_PASSWORD`
- Ensure the bot username is allowed on the server
- Some servers require a registered certificate for the bot user

### Mumble TLS and certificates

pymumble 2 always connects to Murmur over **TLS** on the control port (default `64738`). No extra flag is required. If your server expects a registered client certificate, set `MUMBLE_CERTFILE` and `MUMBLE_KEYFILE` to `.pem` paths (convert from Mumble's `.p12` with OpenSSL if needed). Connection failures are usually wrong host/port/password or a missing server certificate allowance for the bot user.

### Subsonic authentication errors

- Verify `SUBSONIC_URL` has no trailing slash (automatically stripped)
- Confirm username/password work via the server's web UI
- For Jellyfin's Subsonic plugin, use your Jellyfin credentials

### Bot leaves channel unexpectedly

When no human users remain in a channel, the assigned `MelodyPlayer` starts a grace timer (`DISCONNECT_GRACE_PERIOD`), then disconnects and returns its slot to the pool. Whisper `Melody` again to start playback.

### After a kick or disconnect

Melody and MelodyPlayer connections reconnect automatically (`reconnect=True` in pymumble). If kicked, re-register the bot user on the server if required — no container restart needed.

## References

Melody is built on these projects and protocols:

| Project | Role in Melody |
|---------|----------------|
| [Mumble](https://www.mumble.info/) | Voice chat platform Melody streams audio into ([Murmur](https://wiki.mumble.info/wiki/Murmur) server) |
| [PyMumble](https://github.com/oopsbagel/pymumble) | Python Mumble client library (`mumble`, v2.x) — connections, voice transmission, chat |
| [Subsonic API](https://www.subsonic.org/pages/api.jsp) | REST API for search, streaming, and library access ([OpenSubsonic](https://opensubsonic.netlify.app/) extensions) |
| [Navidrome](https://www.navidrome.org/) | Self-hosted music server — primary Subsonic-compatible backend target |
| [Octo Fiesta](https://github.com/V1ck3s/octo-fiesta) | Subsonic API proxy in front of Navidrome — on-demand streaming-provider tracks |

Melody uses pymumble 2 from the oopsbagel fork. The PyPI package name is `pymumble`; see [docs/pymumble2-migration.md](docs/pymumble2-migration.md) for version notes.

## License

MIT — see [LICENSE](LICENSE).
