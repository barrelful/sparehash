# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors
"""Validate locked wheel artifacts before a build tool installs them offline.

This module does not resolve dependencies or install wheels.  Callers must get
the expected digest from a locked production dependency export.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath

MAX_WHEEL_BYTES = 32 * 1024 * 1024
MAX_EXPANDED_BYTES = 128 * 1024 * 1024
MAX_MEMBERS = 4096


def verify_wheel(path: Path, expected_sha256: str) -> None:
    """Reject non-pure, mismatched, or unsafe wheels before offline installation."""
    if re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is None:
        raise ValueError("invalid locked wheel digest")
    if not path.name.endswith(("-py3-none-any.whl", "-py2.py3-none-any.whl")):
        raise ValueError("only universal pure Python wheels are supported")
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_WHEEL_BYTES:
        raise ValueError("wheel is missing, unsafe, or oversized")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError("wheel hash does not match lockfile")
    seen: set[str] = set()
    total = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as wheel:
            members = wheel.infolist()
            if len(members) > MAX_MEMBERS:
                raise ValueError("wheel contains too many entries")
            for member in members:
                name = member.filename
                parts = name.rstrip("/").split("/")
                if (not name or name.startswith("/") or "\\" in name
                        or any(part in ("", ".", "..") for part in parts)
                        or len(name) > 1024 or len(parts) > 32
                        or name.rstrip("/") in seen):
                    raise ValueError("unsafe or duplicate wheel path")
                seen.add(name.rstrip("/"))
                mode = member.external_attr >> 16
                kind = stat.S_IFMT(mode)
                if kind not in (0, stat.S_IFREG, stat.S_IFDIR) or mode & 0o6000:
                    raise ValueError("unsafe wheel member type or mode")
                if any(part.endswith(".data") for part in parts):
                    raise ValueError("wheel data installation layouts are unsupported")
                if PurePosixPath(name).suffix.lower() in (".pyc", ".pyo", ".so", ".pyd", ".dll", ".dylib", ".pth"):
                    raise ValueError("unsupported wheel member")
                total += member.file_size
                if total > MAX_EXPANDED_BYTES:
                    raise ValueError("wheel expanded size exceeds limit")
    except (OSError, zipfile.BadZipFile) as error:
        raise ValueError("invalid wheel archive") from error


def build_runtime_zip(root: Path, destination: Path, *, uv: str = "uv",
                      fetch: Callable[[str], bytes] | None = None) -> None:
    """Export the locked production graph and install verified wheels into one ZIP.

    Marker-dependent variants are refused until selection across all supported
    Python versions is implemented; silently bundling a build-host subset would
    otherwise produce an incomplete deployment for other supported targets.
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("UV_")}
    env["UV_CACHE_DIR"] = str(destination.parent / "uv-cache")
    exported = subprocess.check_output(
        [uv, "export", "--locked", "--offline", "--no-dev", "--no-default-groups",
         "--no-emit-project", "--no-header", "--format", "pylock.toml"],
        cwd=root, env=env, timeout=120,
    )
    lock = tomllib.loads(exported.decode("utf-8"))
    packages = lock.get("packages", [])
    if not isinstance(packages, list) or len(packages) > 256:
        raise ValueError("invalid or excessive locked production dependencies")
    with tempfile.TemporaryDirectory(prefix="sparehash-wheels-") as temporary:
        work = Path(temporary)
        wheel_paths: list[Path] = []
        seen: set[str] = set()
        for package in packages:
            if not isinstance(package, dict) or package.get("marker"):
                raise ValueError("marker-dependent dependencies are not supported")
            if package.get("index") != "https://pypi.org/simple":
                raise ValueError("dependency must come from the trusted PyPI index")
            candidates = [entry for entry in package.get("wheels", [])
                          if isinstance(entry, dict) and isinstance(entry.get("url"), str)
                          and entry["url"].endswith(("-py3-none-any.whl", "-py2.py3-none-any.whl"))]
            if len(candidates) != 1:
                raise ValueError("dependency requires exactly one compatible pure Python wheel")
            entry = candidates[0]
            url = entry["url"]
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme != "https" or parsed.netloc != "files.pythonhosted.org" or parsed.query or parsed.fragment:
                raise ValueError("untrusted wheel URL")
            filename = Path(parsed.path).name
            path = work / filename
            if fetch is None:
                with urllib.request.urlopen(url, timeout=30) as response:
                    data = response.read(MAX_WHEEL_BYTES + 1)
            else:
                data = fetch(url)
            if len(data) > MAX_WHEEL_BYTES:
                raise ValueError("wheel exceeds size limit")
            path.write_bytes(data)
            verify_wheel(path, entry.get("hashes", {}).get("sha256", ""))
            with zipfile.ZipFile(path) as wheel:
                for member in wheel.infolist():
                    if member.is_dir():
                        continue
                    name = member.filename
                    top = name.split("/", 1)[0]
                    module = top.removesuffix(".py")
                    if module == "sparehash" or module in sys.stdlib_module_names:
                        raise ValueError("wheel shadows application or standard library")
                    if name in seen:
                        raise ValueError("conflicting wheel files")
                    parents = PurePosixPath(name).parents
                    if any(str(parent) in seen for parent in parents) or any(existing.startswith(name + "/") for existing in seen):
                        raise ValueError("wheel file and directory conflict")
                    seen.add(name)
            wheel_paths.append(path)
        target = work / "installed"
        target.mkdir()
        if wheel_paths:
            subprocess.run([uv, "pip", "install", "--offline", "--no-index", "--no-deps",
                            "--link-mode", "copy", "--target", str(target),
                            "--python", sys.executable, *(str(path) for path in wheel_paths)],
                           cwd=root, env=env, check=True, timeout=120)
        files = sorted(path for path in target.rglob("*") if path.is_file())
        if len(files) > MAX_MEMBERS or sum(path.stat().st_size for path in files) > MAX_EXPANDED_BYTES:
            raise ValueError("installed dependency payload exceeds limits")
        with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as result:
            for path in files:
                relative = path.relative_to(target)
                if (path.is_symlink() or relative.parts[0] in ("bin", "scripts")
                        or path.suffix.lower() in (".pyc", ".pyo", ".so", ".pyd", ".dll", ".dylib", ".pth")):
                    raise ValueError("unsupported installed dependency file")
                info = zipfile.ZipInfo(relative.as_posix(), (1980, 1, 1, 0, 0, 0))
                info.external_attr = 0o644 << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                result.writestr(info, path.read_bytes())
        if destination.stat().st_size > 2 * 1024 * 1024:
            raise ValueError("runtime dependency ZIP exceeds protected artifact limit")
