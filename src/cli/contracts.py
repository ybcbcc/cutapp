from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import Callable


@dataclass(frozen=True)
class CliCommand:
    """Import-safe descriptor for a migrated CLI command."""

    name: str
    module: str
    description: str = ""
    main_name: str = "main"

    def load_main(self) -> Callable[..., int | None]:
        command_module = import_module(self.module)
        main = getattr(command_module, self.main_name)
        if not callable(main):
            raise TypeError(f"{self.module}.{self.main_name} is not callable")
        return main


__all__ = ["CliCommand"]
