from __future__ import annotations

from .contracts import CliCommand


_COMMANDS: dict[str, CliCommand] = {}


def register_command(command: CliCommand, *, replace: bool = False) -> CliCommand:
    existing = _COMMANDS.get(command.name)
    if existing is not None and existing != command and not replace:
        raise ValueError(f"CLI command already registered: {command.name}")
    _COMMANDS[command.name] = command
    return command


def get_command(name: str) -> CliCommand:
    return _COMMANDS[name]


def iter_commands() -> tuple[CliCommand, ...]:
    return tuple(_COMMANDS[name] for name in sorted(_COMMANDS))


__all__ = ["get_command", "iter_commands", "register_command"]
