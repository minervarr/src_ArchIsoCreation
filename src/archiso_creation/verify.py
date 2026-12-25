"""Verify a built ISO by extracting its squashfs and boot files."""

from __future__ import annotations

import shutil
import stat
from datetime import datetime
from pathlib import Path

from .build import find_toolchain, toolchain_env
from .checks import _run  # reuse the small subprocess helper


def _xorriso_extract(iso: Path, xorriso: str, env: dict[str, str], src: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    result = _run(
        [xorriso, "-osirrox", "on", "-indev", str(iso), "-extract", src, str(dst)],
        env=env,
    )
    if result.returncode:
        raise RuntimeError(f"xorriso extract {src}: {result.stderr.strip()}")


def verify_iso(
    iso: Path,
    verify_dir: Path,
    toolchain_override: str | None = None,
    repo_root: Path | None = None,
) -> tuple[list[str], list[str], Path]:
    iso = iso.resolve()
    notes: list[str] = []
    errors: list[str] = []

    if not iso.is_file():
        return [], [f"ISO not found: {iso}"], verify_dir

    root = find_toolchain(repo_root or Path.cwd(), toolchain_override)
    env = toolchain_env(root)
    xorriso = shutil.which("xorriso", path=env["PATH"])
    unsquashfs = shutil.which("unsquashfs", path=env["PATH"])
    if not xorriso or not unsquashfs:
        return [], ["xorriso or unsquashfs missing in the toolchain"], verify_dir

    if verify_dir.exists():
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        verify_dir = verify_dir.with_name(f"{verify_dir.name}-{stamp}")
    verify_dir.mkdir(parents=True)

    sfs = verify_dir / "airootfs.sfs"
    _xorriso_extract(iso, xorriso, env, "/arch/x86_64/airootfs.sfs", sfs)
    for src, dst in (
        ("/loader", "loader"),
        ("/EFI/BOOT/BOOTx64.EFI", "EFI/BOOT/BOOTx64.EFI"),
        ("/arch/boot/x86_64", "arch/boot/x86_64"),
    ):
        _xorriso_extract(iso, xorriso, env, src, verify_dir / dst)

    squash = verify_dir / "root"
    result = _run([unsquashfs, "-no-xattrs", "-d", str(squash), str(sfs)], env=env)
    if result.returncode:
        return notes, [f"unsquashfs failed: {result.stderr.strip()}"], verify_dir

    def must_exist(rel: str, description: str) -> None:
        path = squash / rel
        if path.exists() or path.is_symlink():
            notes.append(f"ok    {description}: {rel}")
        else:
            errors.append(f"missing {description}: {rel}")

    def must_contain(rel: str, needle: str, description: str) -> None:
        path = squash / rel
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            errors.append(f"cannot read {rel}: {exc}")
            return
        if needle in text:
            notes.append(f"ok    {description}")
        else:
            errors.append(f"{description}: '{needle}' not found in {rel}")

    must_exist("etc/passwd", "live user database")
    must_contain("etc/passwd", "live:", "live user entry")
    must_contain("etc/shadow", "root:!", "root password locked")
    must_contain("etc/sudoers.d/10-live", "NOPASSWD", "passwordless sudo")
    must_exist("usr/bin/badged", "polkit agent")
    must_exist("usr/local/bin/minerva-session", "session launcher")
    must_exist("etc/minerva/sway/lenovo.conf", "Lenovo sway layout")
    must_exist("etc/minerva/sway/acer.conf", "Acer sway layout")
    must_exist("home/live/.bash_profile", "live home skeleton")
    must_exist("home/live/.config/waybar/clock-iso", "waybar clock binary")
    must_exist("home/live/.config/fcitx5/start.bash", "fcitx5 starter")
    must_exist("home/live/.mozilla/firefox/minerva.default/user.js", "Firefox profile")
    must_exist("etc/systemd/system/multi-user.target.wants/NetworkManager.service", "NetworkManager enabled")
    must_exist("etc/systemd/user/sockets.target.wants/pipewire.socket", "PipeWire user socket")
    must_exist("etc/pacman.conf", "live pacman config")

    hooks = list((squash / "etc/pacman.d/hooks").glob("*.hook"))
    if hooks:
        errors.append(f"build-only pacman hooks still present: {[h.name for h in hooks]}")
    else:
        notes.append("ok    build-only pacman hooks removed")

    for rel in ("etc/sudoers.d/10-live", "usr/bin/badged"):
        path = squash / rel
        if path.is_file():
            mode = stat.S_IMODE(path.stat().st_mode)
            expected = 0o440 if rel.endswith("10-live") else 0o755
            if mode == expected:
                notes.append(f"ok    mode {oct(mode)} {rel}")
            else:
                errors.append(f"mode {oct(mode)} for {rel}, expected {oct(expected)}")

    # Boot artifacts are outside the squashfs.
    for rel in ("EFI/BOOT/BOOTx64.EFI", "loader/loader.conf", "arch/boot/x86_64/vmlinuz-linux",
                "arch/boot/x86_64/initramfs-linux.img"):
        path = verify_dir / rel
        if path.exists():
            notes.append(f"ok    ISO file: {rel}")
        else:
            errors.append(f"missing ISO file: {rel}")

    for entry in sorted((verify_dir / "loader/entries").glob("*.conf")):
        text = entry.read_text(encoding="utf-8", errors="ignore")
        if "minerva.machine=" in text:
            notes.append(f"ok    boot entry: {entry.name}")
        else:
            errors.append(f"boot entry lacks minerva.machine: {entry.name}")

    return notes, errors, verify_dir
