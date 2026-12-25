"""Render a Minerva profile into an archiso profile directory."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime
from pathlib import Path

from .model import Machine, Profile
from .util import (
    copy_file,
    copy_tree,
    dedupe,
    ensure_empty_dir,
    git_info,
    remove_path,
    sha256_file,
    strip_jsonc,
    symlink,
    write_text,
)

ASSETS = Path(__file__).resolve().parents[2] / "assets"

# Files that are always copied from the 14ARP10 source tree. {machine} is
# expanded for every machine in the profile. This is an allowlist: nothing
# from streamer/, .git/, or the rest of the repo can leak into the image.
SOURCE_FILES = (
    "sway/base.conf",
    "sway/generated/{machine}.conf",
    "waybar/config.jsonc",
    "waybar/style.css",
    "waybar/power-profiles.sh",
    "waybar/power_profiles_menu.xml",
    "waybar/bluetooth_menu.xml",
    "waybar/clock-iso.c",
    "foot/foot.ini",
    "gtk/settings.ini",
    "fcitx5/config",
    "fcitx5/profile",
    "fcitx5/conf/pinyin.conf",
    "fcitx5/start.bash",
    "fcitx5/switch.bash",
    "chrome/userChrome.css",
    "user-dirs.dirs",
)

# Baseline profile files that do not belong in this image.
BASELINE_REMOVE = (
    "grub",
    "syslinux",
    "bootstrap_packages",
    "airootfs/etc/ssh",
    "airootfs/etc/systemd/network",
    "airootfs/etc/systemd/networkd.conf.d",
    "airootfs/etc/systemd/resolved.conf.d",
    "airootfs/etc/systemd/system/cloud-init.target.wants",
    "airootfs/etc/systemd/system/network-online.target.wants",
    "airootfs/etc/systemd/system/sockets.target.wants/systemd-networkd.socket",
    "airootfs/etc/systemd/system/systemd-networkd-wait-online.service.d",
    "airootfs/etc/systemd/system/system-generators/systemd-gpt-auto-generator",
    "airootfs/etc/systemd/system/multi-user.target.wants/sshd.service",
    "airootfs/etc/systemd/system/multi-user.target.wants/systemd-networkd.service",
    "airootfs/etc/systemd/system/multi-user.target.wants/systemd-resolved.service",
    "airootfs/etc/systemd/system/multi-user.target.wants/vboxservice.service",
    "airootfs/etc/systemd/system/multi-user.target.wants/vmtoolsd.service",
    "airootfs/etc/systemd/system/multi-user.target.wants/vmware-vmblock-fuse.service",
)


def asset(name: str) -> str:
    return (ASSETS / name).read_text(encoding="utf-8")


def fill(text: str, **values: str) -> str:
    for key, value in values.items():
        text = text.replace(f"@@{key}@@", value)
    return text


def _copy_allowlisted(source_dir: Path, snapshot: Path, rel: str) -> list[Path]:
    src = source_dir / rel
    if not src.is_file():
        raise FileNotFoundError(f"source file missing: {src}")
    dst = snapshot / rel
    copy_file(src, dst)
    return [dst]


def snapshot_source(profile: Profile, build_dir: Path) -> Path:
    """Copy exactly the source files the image uses into the build tree."""
    snapshot = build_dir / "source"
    ensure_empty_dir(snapshot)
    source_dir = profile.source_dir
    if not source_dir.is_dir():
        raise FileNotFoundError(f"source directory missing: {source_dir}")

    copied: list[Path] = []
    for rel_template in SOURCE_FILES:
        if "{machine}" in rel_template:
            for machine in profile.machines:
                copied.extend(
                    _copy_allowlisted(
                        source_dir, snapshot, rel_template.format(machine=machine.name)
                    )
                )
        else:
            copied.extend(_copy_allowlisted(source_dir, snapshot, rel_template))

    # Optional prebuilt fallback; the renderer compiles clock-iso.c first.
    prebuilt = source_dir / "waybar/clock-iso"
    if prebuilt.is_file():
        copy_file(prebuilt, snapshot / "waybar/clock-iso")
        copied.append(snapshot / "waybar/clock-iso")

    manifest = {
        "source": str(source_dir),
        "snapshot": str(snapshot),
        "git": git_info(source_dir),
        "files": {
            str(path.relative_to(snapshot)): {
                "sha256": sha256_file(path),
                "size": path.stat().st_size,
            }
            for path in sorted(copied)
        },
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    write_text(snapshot / "MANIFEST.json", json.dumps(manifest, indent=2) + "\n")
    return snapshot


def _clean_baseline(profile_dir: Path) -> None:
    for rel in BASELINE_REMOVE:
        remove_path(profile_dir / rel)
    for rel in (profile_dir / "airootfs/etc/systemd/system/multi-user.target.wants").glob(
        "hv_*"
    ):
        remove_path(rel)
    # We replace these with our own files.
    for rel in (
        "airootfs/etc/locale.conf",
        "airootfs/etc/localtime",
        "airootfs/etc/shadow",
        "airootfs/etc/mkinitcpio.conf.d/archiso.conf",
        "efiboot/loader/loader.conf",
    ):
        remove_path(profile_dir / rel)
    for rel in (profile_dir / "efiboot/loader/entries").glob("*.conf"):
        remove_path(rel)


def _iso_version(profile: Profile) -> str:
    if profile.iso_version and profile.iso_version != "auto":
        return profile.iso_version
    return datetime.now().strftime("%Y.%m.%d")


def _write_profiledef(profile_dir: Path, profile: Profile) -> None:
    perms = {
        "/etc/shadow": "0:0:400",
        "/etc/sudoers.d/10-live": "0:0:440",
        "/usr/bin/badged": "0:0:755",
        "/usr/local/bin/minerva-session": "0:0:755",
        "/usr/local/bin/minerva-create-user": "0:0:755",
        "/usr/local/bin/minerva-selftest": "0:0:755",
        "/etc/skel/.config/fcitx5/start.bash": "0:0:755",
        "/etc/skel/.config/fcitx5/switch.bash": "0:0:755",
        "/etc/skel/.config/waybar/clock-iso": "0:0:755",
        "/etc/skel/.config/waybar/power-profiles.sh": "0:0:755",
    }
    lines = [
        "#!/usr/bin/env bash",
        "# shellcheck disable=SC2034",
        "",
        f'iso_name="{profile.iso_name}"',
        f'iso_label="{profile.iso_label}"',
        f'iso_publisher="{profile.iso_publisher}"',
        f'iso_application="{profile.iso_application}"',
        f'iso_version="{_iso_version(profile)}"',
        'install_dir="arch"',
        "buildmodes=('iso')",
        "bootmodes=('uefi.systemd-boot')",
        'pacman_conf="pacman.conf"',
        'airootfs_image_type="squashfs"',
        "airootfs_image_tool_options=('-comp' 'zstd' '-Xcompression-level' '15')",
        "file_permissions=(",
    ]
    for path, value in perms.items():
        lines.append(f'  ["{path}"]="{value}"')
    lines.append(")")
    path = profile_dir / "profiledef.sh"
    write_text(path, "\n".join(lines) + "\n", mode=0o755)


def _write_packages(profile_dir: Path, profile: Profile) -> None:
    common = list(profile.packages)
    for required in ("base", "linux", "mkinitcpio", "mkinitcpio-archiso"):
        if required not in common:
            common.insert(0, required)
    packages = dedupe(common)
    lines = [
        "# Generated by archiso_creation. Union of the profile and machine packages.",
        "# Install order does not matter; pacman resolves dependencies.",
        "",
    ]
    lines.extend(packages)
    for machine in profile.machines:
        lines.append("")
        lines.append(f"# machine: {machine.name}")
        lines.extend(dedupe(machine.packages))
    write_text(profile_dir / "packages.x86_64", "\n".join(lines) + "\n")


def _write_pacman_conf(profile_dir: Path, profile: Profile) -> None:
    cache = profile.repo_root / "build/cache/pacman/pkg"
    cache.mkdir(parents=True, exist_ok=True)
    text = f"""\
[options]
Architecture = auto
HoldPkg = pacman glibc
CacheDir = {cache}
ParallelDownloads = 5
SigLevel = Required DatabaseOptional
LocalFileSigLevel = Optional
Color

[core]
Server = https://geo.mirror.pkgbuild.com/core/os/$arch

[extra]
Server = https://geo.mirror.pkgbuild.com/extra/os/$arch
"""
    write_text(profile_dir / "pacman.conf", text)
    # The live environment has its own writable overlay; do not point it at the
    # build host's cache path.
    write_text(
        profile_dir / "airootfs/etc/pacman.conf",
        text.replace(f"CacheDir = {cache}\n", ""),
    )


def _patch_sway_idle(text: str) -> str:
    """Drop the swayidle block; a media session must not lock/suspend."""
    out: list[str] = []
    skipping = False
    for line in text.splitlines():
        if line.startswith("exec swayidle"):
            skipping = True
            continue
        if skipping:
            if line.rstrip().endswith("\\"):
                continue
            skipping = False
            continue
        out.append(line)
    return "\n".join(out).rstrip() + "\n"


def _write_sway_configs(profile_dir: Path, profile: Profile, snapshot: Path) -> None:
    dest = profile_dir / "airootfs/etc/minerva/sway"
    dest.mkdir(parents=True, exist_ok=True)

    base_path = snapshot / "sway/base.conf"
    base = base_path.read_text(encoding="utf-8")
    begin = "# >>> machine-specific"
    end = "# <<< machine-specific"
    if begin not in base or end not in base:
        raise ValueError(f"missing machine markers in {base_path}")
    lines = base.splitlines()
    b = lines.index(begin)
    e = lines.index(end)
    default = "\n".join(
        [
            "# Minerva default layout: machine-specific block removed.",
            *lines[: b + 1],
            "# (no machine layout selected)",
            *lines[e:],
        ]
    )
    write_text(dest / "default.conf", _patch_sway_idle(default))

    for machine in profile.machines:
        src = snapshot / machine.sway_source
        if not src.is_file():
            raise FileNotFoundError(f"sway config missing for {machine.name}: {src}")
        text = _patch_sway_idle(src.read_text(encoding="utf-8"))
        header = (
            "# Minerva live copy of the 14ARP10 sway config.\n"
            f"# Machine: {machine.name}\n"
            "# The swayidle/suspend block is removed for media playback.\n"
            "# Edit the source in 14ARP10, not this generated file.\n\n"
        )
        write_text(dest / f"{machine.name}.conf", header + text)


def _patch_waybar(text: str) -> str:
    # pwvucontrol is CachyOS-only; the official repositories have pavucontrol.
    return text.replace('"pwvucontrol"', '"pavucontrol"')


def _compile_clock_iso(snapshot: Path, dst: Path) -> None:
    src = snapshot / "waybar/clock-iso.c"
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            [
                "cc",
                "-O2",
                "-march=x86-64",
                "-mtune=generic",
                "-o",
                str(dst),
                str(src),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        dst.chmod(0o755)
        return
    except (OSError, subprocess.CalledProcessError):
        prebuilt = snapshot / "waybar/clock-iso"
        if not prebuilt.is_file():
            raise
        copy_file(prebuilt, dst, 0o755)


def _write_skel(profile_dir: Path, profile: Profile, snapshot: Path) -> None:
    skel = profile_dir / "airootfs/etc/skel"
    skel.mkdir(parents=True, exist_ok=True)

    write_text(skel / ".bash_profile", asset("live/bash_profile"))
    write_text(skel / ".bashrc", asset("live/bashrc"))

    copy_file(snapshot / "foot/foot.ini", skel / ".config/foot/foot.ini")
    for gtk in ("gtk-3.0", "gtk-4.0"):
        copy_file(
            snapshot / "gtk/settings.ini",
            skel / f".config/{gtk}/settings.ini",
        )

    # fcitx5 seeds and helpers.
    for rel in (
        "config",
        "profile",
        "conf/pinyin.conf",
        "start.bash",
        "switch.bash",
    ):
        copy_file(snapshot / f"fcitx5/{rel}", skel / f".config/fcitx5/{rel}")
    for helper in ("start.bash", "switch.bash"):
        (skel / f".config/fcitx5/{helper}").chmod(0o755)

    # waybar.
    waybar = skel / ".config/waybar"
    waybar.mkdir(parents=True, exist_ok=True)
    config = _patch_waybar(
        (snapshot / "waybar/config.jsonc").read_text(encoding="utf-8")
    )
    try:
        json.loads(strip_jsonc(config))
    except json.JSONDecodeError as exc:
        raise ValueError(f"waybar config is not valid JSON after patching: {exc}") from exc
    write_text(waybar / "config.jsonc", config)
    for name in ("style.css", "power_profiles_menu.xml", "bluetooth_menu.xml"):
        copy_file(snapshot / f"waybar/{name}", waybar / name)
    copy_file(snapshot / "waybar/power-profiles.sh", waybar / "power-profiles.sh", 0o755)
    _compile_clock_iso(snapshot, waybar / "clock-iso")
    (waybar / "clock-iso").chmod(0o755)

    # mpv.
    write_text(skel / ".config/mpv/mpv.conf", asset("live/mpv.conf"))

    # Firefox profile and theme.
    ff = skel / ".mozilla/firefox"
    write_text(ff / "profiles.ini", asset("live/firefox-profiles.ini"))
    write_text(ff / "minerva.default/user.js", asset("live/firefox-user.js"))
    copy_file(
        snapshot / "chrome/userChrome.css",
        ff / "minerva.default/chrome/userChrome.css",
    )

    # XDG dirs from the user's own list, plus the directories themselves.
    copy_file(snapshot / "user-dirs.dirs", skel / ".config/user-dirs.dirs")
    for name in ("docs", "webdl", "img", "msik", "pub", "tmpl", "vid", "udesk", "code"):
        (skel / name).mkdir(parents=True, exist_ok=True)

    # The session creates ~/.config/sway/config at login.
    (skel / ".config/sway").mkdir(parents=True, exist_ok=True)


def _write_system_files(profile_dir: Path, profile: Profile) -> None:
    root = profile_dir / "airootfs"
    etc = root / "etc"
    write_text(etc / "hostname", profile.hostname + "\n")
    write_text(etc / "os-release", asset("live/os-release"))
    write_text(etc / "motd", asset("live/motd"))
    write_text(etc / "locale.conf", fill(asset("live/locale.conf"), LOCALE=profile.locale))
    write_text(etc / "locale.gen", asset("live/locale.gen"))
    write_text(etc / "vconsole.conf", asset("live/vconsole.conf"))
    write_text(etc / "shadow", "root:!::0:::::\n", mode=0o400)
    symlink(f"/usr/share/zoneinfo/{profile.timezone}", etc / "localtime")

    write_text(
        etc / "sudoers.d/10-live",
        fill(asset("live/sudoers-live"), LIVE_USER=profile.live_user),
        mode=0o440,
    )
    write_text(
        etc / "systemd/system/getty@tty1.service.d/autologin.conf",
        fill(asset("live/autologin.conf"), LIVE_USER=profile.live_user),
    )
    write_text(
        etc / "NetworkManager/conf.d/wifi-iwd.conf",
        asset("live/networkmanager-wifi-iwd.conf"),
    )

    write_text(
        etc / "mkinitcpio.conf.d/archiso.conf",
        "HOOKS=(base udev microcode modconf kms archiso block filesystems keyboard)\n"
        'COMPRESSION="zstd"\n',
    )

    write_text(
        etc / "minerva/README",
        fill(asset("live/README"), LIVE_USER=profile.live_user),
    )

    # Binaries and helpers.
    for name in ("minerva-session", "minerva-selftest"):
        copy_file(ASSETS / f"live/{name}", root / f"usr/local/bin/{name}", 0o755)
    copy_file(
        ASSETS / "live/minerva-create-user",
        root / "usr/local/bin/minerva-create-user",
        0o755,
    )
    create_user = root / "usr/local/bin/minerva-create-user"
    create_user.write_text(
        fill(create_user.read_text(encoding="utf-8"), LIVE_USER=profile.live_user),
        encoding="utf-8",
    )
    create_user.chmod(0o755)

    if profile.badged_binary is None or not profile.badged_binary.is_file():
        raise FileNotFoundError(
            "badged binary missing; set badged_binary in the profile "
            "(ownAurRepos/badged-bin/badged-x86_64-unknown-linux-gnu)"
        )
    copy_file(profile.badged_binary, root / "usr/bin/badged", 0o755)

    copy_file(
        ASSETS / "live/minerva-diagnostics.service",
        root / "etc/systemd/system/minerva-diagnostics.service",
    )

    # Build-only pacman hooks.
    hooks = root / "etc/pacman.d/hooks"
    for hook in sorted((ASSETS / "live/pacman-hooks").glob("*.hook")):
        copy_file(hook, hooks / hook.name, 0o644)

    # Service enablement.
    system_wants = etc / "systemd/system/multi-user.target.wants"
    for unit in (
        "NetworkManager.service",
        "iwd.service",
        "bluetooth.service",
        "power-profiles-daemon.service",
        "upower.service",
        "udisks2.service",
    ):
        symlink(f"/usr/lib/systemd/system/{unit}", system_wants / unit)
    symlink(
        "/etc/systemd/system/minerva-diagnostics.service",
        system_wants / "minerva-diagnostics.service",
    )

    user_sockets = etc / "systemd/user/sockets.target.wants"
    for unit in ("dbus.socket", "pipewire.socket", "pipewire-pulse.socket"):
        symlink(f"/usr/lib/systemd/user/{unit}", user_sockets / unit)
    symlink(
        "/usr/lib/systemd/user/wireplumber.service",
        etc / "systemd/user/pipewire.service.wants/wireplumber.service",
    )


def _write_boot(profile_dir: Path, profile: Profile) -> None:
    loader = profile_dir / "efiboot/loader"
    entries = loader / "entries"
    entries.mkdir(parents=True, exist_ok=True)
    machines = sorted(profile.machines, key=lambda m: (m.boot_order, m.name))
    if not machines:
        raise ValueError("profile has no machines")
    default = f"{machines[0].boot_order:02d}-{machines[0].name}.conf"
    write_text(
        loader / "loader.conf",
        f"timeout {max(profile.boot_timeout, 0)}\n"
        f"default {default}\n"
        "editor yes\n"
        "auto-firmware no\n",
    )

    for machine in machines:
        params = [
            "archisobasedir=%INSTALL_DIR%",
            "archisosearchuuid=%ARCHISO_UUID%",
            f"cow_spacesize={profile.cow_spacesize}",
            "console=tty0",
            "console=ttyS0,115200",
            *machine.kernel_params,
        ]
        text = (
            f"title   {machine.title}\n"
            "linux   /%INSTALL_DIR%/boot/%ARCH%/vmlinuz-linux\n"
            "initrd  /%INSTALL_DIR%/boot/%ARCH%/initramfs-linux.img\n"
            f"options {' '.join(params)}\n"
        )
        write_text(entries / f"{machine.boot_order:02d}-{machine.name}.conf", text)


def render(profile: Profile, build_dir: Path, archiso_share: Path) -> Path:
    """Render the profile and return the archiso profile directory."""
    profile_dir = build_dir / "profile"
    ensure_empty_dir(profile_dir)
    source_root = snapshot_source(profile, build_dir)
    copy_tree(archiso_share / "configs/baseline", profile_dir)
    _clean_baseline(profile_dir)

    _write_profiledef(profile_dir, profile)
    _write_packages(profile_dir, profile)
    _write_pacman_conf(profile_dir, profile)
    _write_system_files(profile_dir, profile)
    _write_sway_configs(profile_dir, profile, source_root)
    _write_skel(profile_dir, profile, source_root)
    _write_boot(profile_dir, profile)

    return profile_dir
