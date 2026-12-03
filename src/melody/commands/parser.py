"""Parse Mumble text chat commands."""

from __future__ import annotations

import re
from html import unescape

from melody.models import MAX_SEARCH_PAGE, MAX_SEARCH_PAGE_SIZE, CommandOptions, ParsedCommand

KNOWN_COMMANDS = frozenset(
    {
        "play",
        "search",
        "stop",
        "pause",
        "resume",
        "next",
        "back",
        "list",
        "current",
        "volume",
        "help",
        "quit",
        "exit",
    }
)

OPTION_MAP: dict[str, str] = {
    "-t": "track",
    "--track": "track",
    "-p": "playlist",
    "--playlist": "playlist",
    "-a": "album",
    "--album": "album",
    "-r": "repeat",
    "--repeat": "repeat",
    "-s": "shuffle",
    "--shuffle": "shuffle",
}

_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_PAGE_OPTIONS = {
    "--page": ("page", MAX_SEARCH_PAGE),
    "--page-size": ("page_size", MAX_SEARCH_PAGE_SIZE),
}


class CommandParser:
    """Parse prefixed chat commands into structured commands."""

    def __init__(self, prefixes: list[str]) -> None:
        self._prefixes = [
            (prefix.lower(), len(prefix)) for prefix in sorted(prefixes, key=len, reverse=True)
        ]

    def parse(self, message: str) -> ParsedCommand | None:
        """Return ParsedCommand if message is a bot command, else None."""
        text = message.strip()
        if not text:
            return None

        prefix_length = self._match_prefix(text)
        if prefix_length is None:
            return None

        return self._parse_command_line(text[prefix_length:])

    def parse_all(self, message: str) -> list[ParsedCommand]:
        """Parse each non-empty line as a separate command."""
        commands: list[ParsedCommand] = []
        for line in _split_message_lines(message):
            command = self.parse(line)
            if command is None and commands:
                command = self._parse_command_line(line)
            if command is not None:
                commands.append(command)
        return commands

    def _parse_command_line(self, line: str) -> ParsedCommand | None:
        tokens = line.split()
        if not tokens:
            return None
        command_name = tokens[0].lower()
        if command_name not in KNOWN_COMMANDS:
            return None
        try:
            options, query = self._extract_options(tokens[1:], search=command_name == "search")
        except ValueError as exc:
            return ParsedCommand(name=command_name, options=CommandOptions(), error=str(exc))
        return ParsedCommand(name=command_name, options=options, query=query)

    def _match_prefix(self, text: str) -> int | None:
        lower = text.lower()
        for prefix, length in self._prefixes:
            if lower.startswith(prefix):
                return length
        return None

    def _extract_options(
        self, tokens: list[str], *, search: bool
    ) -> tuple[CommandOptions, str | None]:
        options: dict[str, bool | int] = {}
        query_tokens: list[str] = []

        remaining = iter(tokens)
        for token in remaining:
            option = token.lower()
            key = OPTION_MAP.get(option)
            flag, equals, attached = option.partition("=")
            if key:
                options[key] = True
            elif search and flag in _PAGE_OPTIONS:
                key, maximum = _PAGE_OPTIONS[flag]
                value = attached if equals else next(remaining, "")
                if key in options:
                    raise ValueError(f"{flag} can only be used once.")
                if not value.isdecimal() or len(value) > len(str(maximum)):
                    raise ValueError(f"{flag} requires a whole number from 1 to {maximum}.")
                number = int(value)
                if not 1 <= number <= maximum:
                    raise ValueError(f"{flag} requires a whole number from 1 to {maximum}.")
                options[key] = number
            else:
                query_tokens.append(token)

        return CommandOptions(**options), " ".join(query_tokens) or None


def _split_message_lines(message: str) -> list[str]:
    """Split a Mumble message into logical lines (plain, HTML, or CRLF)."""
    text = _BR_RE.sub("\n", message)
    for separator in ("\r\n", "\r", "\u2028", "\u2029"):
        text = text.replace(separator, "\n")
    return [unescape(line).strip() for line in text.split("\n") if line.strip()]
