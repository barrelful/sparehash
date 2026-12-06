# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors
"""Validate locked wheel artifacts before a build tool installs them offline.

This module does not resolve dependencies or install wheels.  Callers must get
the expected digest from a locked production dependency export.
"""

from __future__ import annotations

import hashlib
import io
import re
import stat
import zipfile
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
                if PurePosixPath(name).suffix in (".pyc", ".pyo", ".so", ".pth"):
                    raise ValueError("unsupported wheel member")
                total += member.file_size
                if total > MAX_EXPANDED_BYTES:
                    raise ValueError("wheel expanded size exceeds limit")
    except (OSError, zipfile.BadZipFile) as error:
        raise ValueError("invalid wheel archive") from error
