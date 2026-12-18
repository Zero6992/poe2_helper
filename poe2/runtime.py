# SPDX-License-Identifier: GPL-3.0-only
"""Install the signed, versioned PoB2 engine and native Lua runtime."""

from __future__ import annotations

import base64
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

VERSION = "0.2.8"
RELEASE = (
    f"https://github.com/Path-of-Agents/pob4agents/releases/download/poe2-v{VERSION}"
)
PUBLIC_KEYS = (
    "l3DsmkCT6mnqf8EjFab6lZobva70LpYNbj7NVhXVKGI=",
    "fvwea+k3NZ54EzRFCoMYgvZLy3XTkKGXxo2UPmsNZIM=",
)
ASSETS = Path(__file__).resolve().parent / "assets"


def state_dir() -> Path:
    default = (
        Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local/share") / "poe2-build"
    )
    return Path(os.getenv("POB2_BUILD_DIR") or default).expanduser().resolve()


def config_dir() -> Path:
    root = os.getenv("APPDATA") if os.name == "nt" else os.getenv("XDG_CONFIG_HOME")
    return Path(root or Path.home() / ".config") / "poe2-build"


def webhook_file() -> Path:
    return config_dir() / "discord-webhook"


def engine_dir() -> Path:
    return state_dir() / f"engine-{VERSION}"


def verify_manifest(data: bytes, signature: bytes) -> dict[str, str]:
    for public_key in PUBLIC_KEYS:
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key)).verify(
                base64.b64decode(signature.strip(), validate=True), data
            )
        except InvalidSignature:
            continue
        return {
            name: digest
            for digest, name in (line.split() for line in data.decode().splitlines())
        }
    raise ValueError("PoB2 release signature verification failed.")


def bootstrap(archives: Path | None = None) -> Path:
    dest = engine_dir()
    if dest.is_dir():
        return dest
    system = {"linux": "linux", "darwin": "macos", "win32": "windows"}.get(sys.platform)
    arch = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(
        platform.machine().lower()
    )
    if not system or not arch or (system == "windows" and arch != "x64"):
        raise ValueError("Supported engines: Windows x64, macOS/Linux x64 and arm64.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    filenames = ["pob2-engine.zip", "pob2-zh-pack.zip"]
    if system != "windows":
        filenames.append(f"pob4agents2-runtime-{VERSION}-{system}-{arch}.tar.gz")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "engine"
        stage.mkdir()

        def download(name: str) -> bytes:
            if archives is not None:
                return (archives / name).read_bytes()
            res = httpx.get(f"{RELEASE}/{name}", follow_redirects=True, timeout=90)
            res.raise_for_status()
            return res.content

        manifest = verify_manifest(
            download("SHA256SUMS.txt"), download("SHA256SUMS.txt.sig")
        )
        for name in filenames:
            data = download(name)
            if hashlib.sha256(data).hexdigest() != manifest.get(name):
                raise ValueError(f"SHA256 mismatch for {name}")
            archive = Path(tmp) / name
            archive.write_bytes(data)
            if name.endswith(".zip"):
                with zipfile.ZipFile(archive) as z:
                    z.extractall(stage)
            else:
                with tarfile.open(archive) as tar:
                    for leaf in ("luajit", "lua-utf8.so", "runtime.stamp"):
                        member = tar.getmember(f"bin/{leaf}")
                        if not member.isfile():
                            raise ValueError(f"Invalid runtime member: {leaf}")
                        target = stage / member.name
                        target.parent.mkdir(exist_ok=True)
                        with (
                            target.open("wb") as out,
                            tar.extractfile(member) as source,
                        ):
                            shutil.copyfileobj(source, out)
                    (stage / "bin/luajit").chmod(0o755)
        if system == "linux":
            probe = subprocess.run(
                [stage / "bin/luajit", "-v"], capture_output=True, check=False
            )
            if probe.returncode and b"GLIBC_" in probe.stderr:
                print(
                    "Building the pinned Lua runtime for the local glibc version.",
                    file=sys.stderr,
                )
                script = Path(__file__).parent / "scripts/build-posix-runtime.sh"
                subprocess.run(["bash", script, stage], check=True, stdout=sys.stderr)
            elif probe.returncode:
                raise ValueError(probe.stderr.decode(errors="replace"))
        try:
            stage.rename(dest)
        except OSError:
            if not dest.is_dir():
                raise
    return dest
