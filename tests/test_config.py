"""Tests for environment configuration."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from melody.app import MelodyApp
from melody.config import Settings


def _minimal_env(**overrides: object) -> dict[str, str]:
    base = {
        "SUBSONIC_URL": "http://localhost:4533",
        "SUBSONIC_USERNAME": "user",
        "SUBSONIC_PASSWORD": "pass",
        "MUMBLE_HOST": "localhost",
        "MUMBLE_USERNAME": "Melody",
    }
    base.update({k: str(v) for k, v in overrides.items()})
    return base


def test_search_weights_default() -> None:
    settings = Settings(**_minimal_env())  # type: ignore[arg-type]
    assert settings.search_relevance_percent == 85
    assert settings.search_popularity_percent == 15
    assert settings.search_results_limit == 10
    assert settings.list_window_size == 50


def test_search_weights_custom() -> None:
    settings = Settings(
        **_minimal_env(SEARCH_RELEVANCE_PERCENT=70, SEARCH_POPULARITY_PERCENT=30),
    )  # type: ignore[arg-type]
    assert settings.search_relevance_percent == 70
    assert settings.search_popularity_percent == 30


def test_search_weights_must_sum_to_100() -> None:
    with pytest.raises(ValidationError, match="must sum to 100"):
        Settings(
            **_minimal_env(SEARCH_RELEVANCE_PERCENT=80, SEARCH_POPULARITY_PERCENT=10),
        )  # type: ignore[arg-type]


def test_starting_volume_default_and_custom() -> None:
    settings = Settings(**_minimal_env())  # type: ignore[arg-type]
    assert settings.starting_volume == 100

    settings = Settings(**_minimal_env(STARTING_VOLUME=50))  # type: ignore[arg-type]
    assert settings.starting_volume == 50


def test_starting_volume_must_be_0_to_100() -> None:
    with pytest.raises(ValidationError, match="STARTING_VOLUME"):
        Settings(**_minimal_env(STARTING_VOLUME=101))  # type: ignore[arg-type]


def test_opus_complexity_is_optional_and_bounded() -> None:
    assert Settings(**_minimal_env()).mumble_opus_complexity is None
    assert Settings(**_minimal_env(MUMBLE_OPUS_COMPLEXITY=7)).mumble_opus_complexity == 7
    with pytest.raises(ValidationError, match="MUMBLE_OPUS_COMPLEXITY"):
        Settings(**_minimal_env(MUMBLE_OPUS_COMPLEXITY=11))


async def test_alias_lists_from_dotenv_and_env_use_the_normal_command_path(
    tmp_path, monkeypatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OVERRIDE_PLAY_ALIAS=p, Enqueue\n"
        "OVERRIDE_SEARCH_ALIAS='[\"find\", \"Look-Up\"]'\n"
        "OVERRIDE_HELP_ALIAS=old-help\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OVERRIDE_HELP_ALIAS", "commands, usage")
    app = MelodyApp(Settings(_env_file=env_file, **_minimal_env()))

    play, search, help_command = app._parser.parse_all(
        "m/ENQUEUE Daft Punk -s\nlook-up Queen --page 2\nm/usage"
    )
    assert (play.name, play.query, play.options.shuffle) == ("play", "Daft Punk", True)
    assert (search.name, search.query, search.options.page) == ("search", "Queen", 2)
    assert app._parser.parse("m/p next song").name == "play"
    assert app._parser.parse("m/find Queen").name == "search"
    assert app._parser.parse("m/play next song").name == "play"
    assert app._parser.parse("m/old-help") is None

    replies = []

    async def notify(text: str) -> None:
        replies.append(text)

    await app._handler.handle(help_command, None, notify=notify)
    assert len(replies) == 1
    for alias in ("p", "enqueue", "find", "look-up", "commands", "usage"):
        assert f"<code>melody/{alias}</code>" in replies[0]


@pytest.mark.parametrize(
    "overrides",
    [
        {"OVERRIDE_PLAY_ALIAS": "pause"},
        {"OVERRIDE_PLAY_ALIAS": "lookup", "OVERRIDE_SEARCH_ALIAS": '["LOOKUP"]'},
        {"OVERRIDE_PLAY_ALIAS": '["p", 7]'},
        {"OVERRIDE_PLAY_ALIAS": '["p",]'},
        {"OVERRIDE_PLAY_ALIAS": "two words"},
    ],
)
def test_invalid_or_ambiguous_alias_lists_fail_at_startup(overrides) -> None:
    with pytest.raises(ValidationError, match="OVERRIDE_"):
        Settings(**_minimal_env(**overrides))
