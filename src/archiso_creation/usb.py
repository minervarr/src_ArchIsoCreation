"""Guarded USB writing."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path


def _lsblk() -> list[dict[str, object]]:
    if not shutil.which("lsblk"):
        raise RuntimeError("lsblk not found")
    result = subprocess.run(
        [
            "lsblk",
            "-J",
            "-o",
            "NAME,PATH,SIZE,TYPE,TRAN,MODEL,SERIAL,MOUNTPOINTS",
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    data = json.loads(result.stdout)
    return list(data.get("blockdevices", []))


def _walk(devices: list[dict[str, object]]):
    for device in devices:
        yield device
        children = device.get("children") or []
        if isinstance(children, list):
            yield from _walk(children)


def usb_disks() -> list[dict[str, object]]:
    return [
        device
        for device in _walk(_lsblk())
        if device.get("type") == "disk" and device.get("tran") == "usb"
    ]


def _mountpoints(device: dict[str, object]) -> list[str]:
    points: list[str] = []
    for item in _walk([device]):
        mounts = item.get("mountpoints")
        if isinstance(mounts, list):
            points.extend(str(p) for p in mounts if p)
    return points


def print_usb_disks() -> int:
    disks = usb_disks()
    if not disks:
        print("No USB disks found.")
        return 0
    print(f"{'DEVICE':<14} {'SIZE':>8}  {'MODEL':<28} MOUNTS")
    for disk in disks:
        mounts = ", ".join(_mountpoints(disk)) or "-"
        print(
            f"{str(disk.get('path') or disk.get('name')):<14} "
            f"{str(disk.get('size') or '?'):>8}  "
            f"{str(disk.get('model') or ''):<28} {mounts}"
        )
    return 0


def burn(iso: Path, device: Path, *, yes: bool = False) -> int:
    iso = iso.resolve()
    if not iso.is_file():
        raise FileNotFoundError(f"ISO not found: {iso}")

    device = device.resolve()
    try:
        mode = device.stat().st_mode
    except OSError as exc:
        raise RuntimeError(f"cannot stat {device}: {exc}") from exc
    if not stat.S_ISBLK(mode):
        raise RuntimeError(f"not a block device: {device}")

    disks = usb_disks()
    disk = next((d for d in disks if Path(str(d.get("path") or "")).resolve() == device), None)
    if disk is None:
        raise RuntimeError(f"{device} is not a USB disk (lsblk tran=usb, type=disk)")
    mounts = _mountpoints(disk)
    if mounts:
        raise RuntimeError(f"{device} is mounted at {', '.join(mounts)}; unmount it first")

    print("About to overwrite this disk:")
    print(f"  device: {device}")
    print(f"  size:   {disk.get('size')}")
    print(f"  model:  {disk.get('model')}")
    print(f"  serial: {disk.get('serial')}")
    print(f"  image:  {iso} ({iso.stat().st_size / 1024**3:.2f} GiB)")
    if not yes:
        answer = input(f"Type {device} to continue: ").strip()
        if answer != str(device):
            print("Aborted.")
            return 1

    cmd = [
        "dd",
        f"if={iso}",
        f"of={device}",
        "bs=4M",
        "conv=fsync",
        "status=progress",
    ]
    if os.geteuid() != 0:
        cmd.insert(0, "sudo")
    print("$ " + " ".join(cmd))
    result = subprocess.run(cmd)
    if result.returncode != 0:
        raise RuntimeError(f"dd failed ({result.returncode})")
    subprocess.run(["sync"], check=True)
    print(f"done: {device}")
    return 0
