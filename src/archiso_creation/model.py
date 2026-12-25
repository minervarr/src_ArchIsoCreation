"""Profile and machine data models."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Machine:
    name: str
    title: str
    dmi: tuple[str, ...]
    sway_source: str
    packages: tuple[str, ...] = ()
    kernel_params: tuple[str, ...] = ()
    boot_order: int = 100

    @property
    def cmdline_param(self) -> str:
        return f"minerva.machine={self.name}"


@dataclass(frozen=True)
class Profile:
    name: str
    description: str
    iso_name: str
    iso_label: str
    iso_publisher: str
    iso_application: str
    iso_version: str
    live_user: str
    hostname: str
    locale: str
    timezone: str
    cow_spacesize: str
    boot_timeout: int
    packages: tuple[str, ...]
    machines: tuple[Machine, ...]
    source_dir: Path
    repo_root: Path
    profile_file: Path
    badged_binary: Path | None = None
    # Populated by the renderer for diagnostics.
    machine_packages: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def all_packages(self) -> tuple[str, ...]:
        return self.packages + tuple(
            pkg for machine in self.machines for pkg in machine.packages
        )
