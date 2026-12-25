"""Build the rendered profile with mkarchiso."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from .model import Profile
from .util import free_bytes, human_size, sha256_file, which

TOOLCHAIN_BINARIES = ("mkarchiso", "xorriso", "mksquashfs", "mkfs.fat", "mcopy", "mmd")


def find_toolchain(repo_root: Path, override: str | None = None) -> Path:
    """Locate an archiso toolchain root (the directory containing usr/bin)."""
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser())
    candidates.extend(
        [
            repo_root / "build/toolchain",
            Path("/tmp/minerva-toolchain"),
            Path("/usr"),
        ]
    )
    for candidate in candidates:
        candidate = candidate.resolve()
        bin_dir = candidate / "usr/bin" if (candidate / "usr/bin").is_dir() else candidate / "bin"
        if (bin_dir / "mkarchiso").is_file():
            return candidate
    raise FileNotFoundError(
        "mkarchiso not found. Install archiso (sudo pacman -S archiso) or keep a "
        "rootless toolchain under build/toolchain."
    )


def toolchain_env(root: Path) -> dict[str, str]:
    env = os.environ.copy()
    bin_dir = root / "usr/bin" if (root / "usr/bin").is_dir() else root / "bin"
    lib_dirs = [p for p in (root / "usr/lib", root / "usr/lib64") if p.is_dir()]
    env["PATH"] = os.pathsep.join([str(bin_dir), env.get("PATH", "")])
    if lib_dirs:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(
            [*[str(p) for p in lib_dirs], env.get("LD_LIBRARY_PATH", "")]
        ).rstrip(os.pathsep)
    env.setdefault("LC_ALL", "C.UTF-8")
    return env


def toolchain_share(root: Path) -> Path:
    for candidate in (root / "usr/share/archiso", Path("/usr/share/archiso")):
        if (candidate / "configs/baseline").is_dir():
            return candidate
    raise FileNotFoundError("archiso share directory (configs/baseline) not found")


def toolchain_version(root: Path, env: dict[str, str]) -> dict[str, str]:
    versions: dict[str, str] = {}
    for name in ("mkarchiso", "xorriso", "mksquashfs"):
        result = subprocess.run(
            [name, "--version"],
            env=env,
            text=True,
            capture_output=True,
        )
        text = (result.stdout or result.stderr).strip().splitlines()
        versions[name] = text[0] if text else "unknown"
    return versions


def stream_command(argv: list[str], env: dict[str, str], log_path: Path) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    printable = " ".join(argv)
    print(f"$ {printable}", flush=True)
    with log_path.open("w", encoding="utf-8") as log:
        log.write(f"$ {printable}\n")
        log.flush()
        proc = subprocess.Popen(
            argv,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            print(line, end="", flush=True)
            log.write(line)
            log.flush()
        return proc.wait()


def build_iso(
    profile: Profile,
    profile_dir: Path,
    build_dir: Path,
    out_dir: Path,
    toolchain: Path,
) -> Path:
    env = toolchain_env(toolchain)
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = build_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    log_path = build_dir / "logs/mkarchiso.log"

    mkarchiso = shutil.which("mkarchiso", path=env["PATH"])
    if not mkarchiso:
        raise FileNotFoundError("mkarchiso not found in the toolchain PATH")

    argv = [
        mkarchiso,
        "-v",
        "-w",
        str(work_dir),
        "-o",
        str(out_dir),
        str(profile_dir),
    ]
    rc = stream_command(argv, env, log_path)
    if rc != 0:
        raise RuntimeError(f"mkarchiso failed ({rc}); log: {log_path}")

    candidates = sorted(
        out_dir.glob(f"{profile.iso_name}-*-x86_64.iso"),
        key=lambda p: p.stat().st_mtime,
    )
    if not candidates:
        raise FileNotFoundError(f"mkarchiso finished but no ISO was found in {out_dir}")
    iso = candidates[-1]

    digest = sha256_file(iso)
    (iso.with_suffix(iso.suffix + ".sha256")).write_text(
        f"{digest}  {iso.name}\n", encoding="utf-8"
    )

    source_manifest_path = build_dir / "source/MANIFEST.json"
    source_manifest = {}
    if source_manifest_path.is_file():
        source_manifest = json.loads(source_manifest_path.read_text(encoding="utf-8"))

    manifest = {
        "profile": profile.name,
        "iso": iso.name,
        "iso_path": str(iso),
        "sha256": digest,
        "size": iso.stat().st_size,
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "machines": [
            {
                "name": machine.name,
                "title": machine.title,
                "kernel_params": list(machine.kernel_params),
                "packages": list(machine.packages),
            }
            for machine in profile.machines
        ],
        "packages": list(profile.packages),
        "source": source_manifest,
        "toolchain": {
            "root": str(toolchain),
            "versions": toolchain_version(toolchain, env),
        },
    }
    manifest_path = iso.with_suffix(iso.suffix + ".json")
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return iso


def check_free_space(build_dir: Path, out_dir: Path, minimum_gib: int = 12) -> None:
    free = min(free_bytes(build_dir), free_bytes(out_dir))
    if free < minimum_gib * 1024**3:
        raise RuntimeError(
            f"not enough free space: {human_size(free)} available, "
            f"need at least {minimum_gib} GiB"
        )
