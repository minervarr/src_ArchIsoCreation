"""Preflight and post-render checks."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from .build import TOOLCHAIN_BINARIES, find_toolchain, toolchain_env, toolchain_share
from .model import Profile
from .util import free_bytes, human_size, strip_jsonc

SECRET_RE = re.compile(r'^(?:auth_token|app_secret)\s*=\s*"([^"]+)"', re.MULTILINE)


def _run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, text=True, capture_output=True, **kwargs)  # type: ignore[arg-type]


def doctor(repo_root: Path, profile: Profile, toolchain_override: str | None) -> tuple[bool, list[str]]:
    ok = True
    notes: list[str] = []

    def check(condition: bool, good: str, bad: str) -> None:
        nonlocal ok
        if condition:
            notes.append(f"ok    {good}")
        else:
            ok = False
            notes.append(f"FAIL  {bad}")

    check(profile.source_dir.is_dir(), f"source: {profile.source_dir}", f"source missing: {profile.source_dir}")
    for machine in profile.machines:
        src = profile.source_dir / machine.sway_source
        check(src.is_file(), f"sway: {machine.name} -> {machine.sway_source}", f"sway missing: {src}")
    check(
        profile.badged_binary is not None and profile.badged_binary.is_file(),
        f"badged: {profile.badged_binary}",
        f"badged binary missing: {profile.badged_binary}",
    )

    try:
        root = find_toolchain(repo_root, toolchain_override)
        env = toolchain_env(root)
        share = toolchain_share(root)
        notes.append(f"ok    toolchain: {root}")
        notes.append(f"ok    archiso share: {share}")
        for name in TOOLCHAIN_BINARIES:
            path = shutil.which(name, path=env["PATH"])
            check(path is not None, f"tool: {name} -> {path}", f"tool missing: {name}")
        for name in ("pacman", "pacstrap", "arch-chroot", "unshare"):
            path = shutil.which(name, path=env["PATH"])
            check(path is not None, f"tool: {name} -> {path}", f"tool missing: {name}")
        test = _run(["unshare", "--map-auto", "--map-root-user", "true"])
        check(test.returncode == 0, "rootless user namespaces", "rootless user namespaces unavailable")
    except Exception as exc:  # noqa: BLE001 - doctor reports, does not crash
        ok = False
        notes.append(f"FAIL  toolchain: {exc}")

    for name in ("qemu-system-x86_64",):
        path = shutil.which(name)
        check(path is not None, f"optional: {name} -> {path}", f"optional missing: {name}")
    ovmf = Path("/usr/share/edk2/x64/OVMF_CODE.secboot.4m.fd")
    check(ovmf.is_file(), f"optional: OVMF -> {ovmf}", f"optional missing: {ovmf}")

    free = free_bytes(repo_root)
    check(free >= 12 * 1024**3, f"free space: {human_size(free)}", f"low free space: {human_size(free)}")
    return ok, notes


def validate_rendered(profile: Profile, profile_dir: Path) -> tuple[list[str], list[str]]:
    """Cheap checks that catch broken generated files before a long build."""
    notes: list[str] = []
    errors: list[str] = []

    profiledef = profile_dir / "profiledef.sh"
    result = _run(["bash", "-n", str(profiledef)])
    if result.returncode:
        errors.append(f"profiledef.sh: {result.stderr.strip()}")
    else:
        notes.append("ok    profiledef.sh syntax")

    for script in (
        profile_dir / "airootfs/usr/local/bin/minerva-session",
        profile_dir / "airootfs/usr/local/bin/minerva-create-user",
        profile_dir / "airootfs/usr/local/bin/minerva-selftest",
        profile_dir / "airootfs/etc/skel/.config/fcitx5/start.bash",
        profile_dir / "airootfs/etc/skel/.config/fcitx5/switch.bash",
        profile_dir / "airootfs/etc/skel/.config/waybar/power-profiles.sh",
        profile_dir / "airootfs/etc/skel/.bash_profile",
        profile_dir / "airootfs/etc/skel/.bashrc",
    ):
        if not script.is_file():
            errors.append(f"missing script: {script}")
            continue
        shell = "bash" if script.suffix == ".bash" or script.name.endswith(".bash") else "bash"
        result = _run([shell, "-n", str(script)])
        if result.returncode:
            errors.append(f"{script.name}: {result.stderr.strip()}")

    for machine in profile.machines:
        conf = profile_dir / f"airootfs/etc/minerva/sway/{machine.name}.conf"
        if not conf.is_file():
            errors.append(f"missing sway config: {conf}")
            continue
        if shutil.which("sway"):
            result = _run(["sway", "--validate", "-c", str(conf)])
            if result.returncode:
                errors.append(f"sway {machine.name}: {(result.stderr or result.stdout).strip()}")
            else:
                notes.append(f"ok    sway validate {machine.name}")
        else:
            notes.append(f"skip  sway validate {machine.name} (sway not installed)")

    waybar = profile_dir / "airootfs/etc/skel/.config/waybar/config.jsonc"
    try:
        json.loads(strip_jsonc(waybar.read_text(encoding="utf-8")))
        notes.append("ok    waybar JSON")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"waybar config: {exc}")

    source_streamer = profile.source_dir / "streamer"
    if source_streamer.exists():
        secrets = {
            m.group(1)
            for m in SECRET_RE.finditer(
                (source_streamer / "config.toml").read_text(encoding="utf-8", errors="ignore")
            )
        }
        if secrets:
            for path in profile_dir.rglob("*"):
                if not path.is_file() or path.is_symlink():
                    continue
                try:
                    text = path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if any(secret in text for secret in secrets):
                    errors.append(f"secret leaked into rendered file: {path}")
            notes.append(f"ok    checked {len(secrets)} streamer secret(s) are absent")
    return notes, errors
