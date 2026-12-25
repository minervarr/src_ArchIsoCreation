"""Load TOML profile and machine definitions."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

from .model import Machine, Profile

PROFILE_DIR = "profiles"
MACHINE_DIR = "machines"


def _as_tuple(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list):
        return tuple(str(item) for item in value)
    raise TypeError(f"expected a string or list, got {type(value).__name__}")


def repo_root_for(profile_file: Path) -> Path:
    """The directory containing ``profiles/``."""
    return profile_file.resolve().parent.parent


def load_machine(path: Path) -> Machine:
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    name = str(data.get("name") or path.stem)
    return Machine(
        name=name,
        title=str(data.get("title") or name),
        dmi=_as_tuple(data.get("dmi")),
        sway_source=str(data.get("sway") or f"sway/generated/{name}.conf"),
        packages=_as_tuple(data.get("packages")),
        kernel_params=_as_tuple(data.get("kernel_params")),
        boot_order=int(data.get("boot_order", 100)),
    )


def load_profile(path: Path, source_override: str | None = None) -> Profile:
    path = path.resolve()
    root = repo_root_for(path)
    with path.open("rb") as handle:
        data = tomllib.load(handle)

    machine_names = _as_tuple(data.get("machines"))
    if not machine_names:
        machine_names = tuple(
            p.stem for p in sorted((root / PROFILE_DIR / MACHINE_DIR).glob("*.toml"))
        )
    machines = tuple(
        load_machine(root / PROFILE_DIR / MACHINE_DIR / f"{name}.toml")
        for name in machine_names
    )

    source_raw = source_override or os.environ.get("MINERVA_SOURCE") or str(
        data.get("source") or "~/code/vacamu/14ARP10"
    )
    source_dir = Path(os.path.expanduser(source_raw)).resolve()

    badged_raw = data.get("badged_binary")
    badged_binary: Path | None = None
    if badged_raw:
        candidate = Path(os.path.expanduser(str(badged_raw)))
        if not candidate.is_absolute():
            candidate = root / candidate
        badged_binary = candidate.resolve()

    profile = Profile(
        name=str(data.get("name") or path.stem),
        description=str(data.get("description") or ""),
        iso_name=str(data.get("iso_name") or "minerva-live"),
        iso_label=str(data.get("iso_label") or "MINERVA"),
        iso_publisher=str(data.get("iso_publisher") or "minervarr"),
        iso_application=str(data.get("iso_application") or "Minerva live system"),
        iso_version=str(data.get("iso_version") or "auto"),
        live_user=str(data.get("live_user") or "live"),
        hostname=str(data.get("hostname") or "minerva"),
        locale=str(data.get("locale") or "en_US.UTF-8"),
        timezone=str(data.get("timezone") or "UTC"),
        cow_spacesize=str(data.get("cow_spacesize") or "4G"),
        boot_timeout=int(data.get("boot_timeout", 0)),
        packages=_as_tuple(data.get("packages")),
        machines=machines,
        source_dir=source_dir,
        repo_root=root,
        profile_file=path,
        badged_binary=badged_binary,
        machine_packages={m.name: m.packages for m in machines},
    )
    return profile


def find_profile(repo_root: Path, name: str) -> Path:
    candidate = repo_root / PROFILE_DIR / f"{name}.toml"
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(f"no such profile: {name} ({candidate})")


def list_profiles(repo_root: Path) -> list[Path]:
    return sorted((repo_root / PROFILE_DIR).glob("*.toml"))


def available_machines(repo_root: Path) -> list[str]:
    return sorted(p.stem for p in (repo_root / PROFILE_DIR / MACHINE_DIR).glob("*.toml"))
