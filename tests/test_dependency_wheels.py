# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors
"""Checks for build-time validation of locked wheel artifacts."""

import hashlib
import zipfile
from pathlib import Path

import pytest

from qa.dependency_wheels import verify_wheel


def wheel(tmp_path: Path, name: str, member: str = "demo/__init__.py") -> tuple[Path, str]:
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(member, "pass\n")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_accepts_hash_verified_pure_wheel(tmp_path: Path) -> None:
    path, digest = wheel(tmp_path, "demo-1.0-py3-none-any.whl")
    verify_wheel(path, digest)


def test_rejects_hash_mismatch(tmp_path: Path) -> None:
    path, _ = wheel(tmp_path, "demo-1.0-py3-none-any.whl")
    with pytest.raises(ValueError, match="hash"):
        verify_wheel(path, "0" * 64)


@pytest.mark.parametrize("member", ["../escape", "/absolute", "demo/../../escape", "demo/a.pth"])
def test_rejects_unsafe_wheel_members(tmp_path: Path, member: str) -> None:
    path, digest = wheel(tmp_path, "demo-1.0-py3-none-any.whl", member)
    with pytest.raises(ValueError):
        verify_wheel(path, digest)


def test_rejects_native_wheel(tmp_path: Path) -> None:
    path, digest = wheel(tmp_path, "demo-1.0-cp311-cp311-linux_x86_64.whl")
    with pytest.raises(ValueError, match="pure Python"):
        verify_wheel(path, digest)
