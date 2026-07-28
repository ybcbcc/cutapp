"""CLI package boundary for gradually migrated command entrypoints."""

from .contracts import CliCommand
from .legacy_scripts import LegacyScript

__all__ = ["CliCommand", "LegacyScript"]