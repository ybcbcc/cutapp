from __future__ import annotations

import importlib
import sys
from types import ModuleType

import pytest

from cli import CliCommand
from cli.registry import get_command, iter_commands, register_command


def test_cli_package_skeleton_imports_without_business_side_effects():
    cli_package = importlib.import_module("cli")
    commands_package = importlib.import_module("cli.commands")
    shared_package = importlib.import_module("cli.shared")

    assert cli_package.CliCommand is CliCommand
    assert commands_package.CliCommand is CliCommand
    assert shared_package.__name__ == "cli.shared"


def test_cli_command_descriptor_loads_main_lazily(monkeypatch):
    fake_module = ModuleType("fake_l001_cli_command")

    def main(argv=None):
        return 0

    fake_module.main = main
    monkeypatch.setitem(sys.modules, fake_module.__name__, fake_module)

    command = CliCommand(
        name="l001-demo",
        module=fake_module.__name__,
        description="Demo command used by the CLI package skeleton test.",
    )

    assert command.load_main() is main


def test_cli_registry_registers_import_safe_command_descriptors():
    command = CliCommand(name="l001-registry-demo", module="fake_l001_registry_command")

    registered = register_command(command, replace=True)

    assert registered is command
    assert get_command("l001-registry-demo") == command
    assert command in iter_commands()


def test_cli_registry_rejects_conflicting_command_names():
    command = CliCommand(name="l001-conflict-demo", module="first_module")
    register_command(command, replace=True)

    with pytest.raises(ValueError):
        register_command(CliCommand(name="l001-conflict-demo", module="second_module"))
