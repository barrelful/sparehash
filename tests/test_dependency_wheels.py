# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 SpareHash contributors
"""Checks for build-time validation of locked wheel artifacts."""

import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from qa.dependency_wheels import verify_wheel
from sparehash.xmrig_ledger import fixed_target, leaf_identity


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


def test_receipt_vocabulary_allows_only_the_runtime_zip() -> None:
    path = "/opt/sparehash/src/sparehash/runtime-deps.zip"
    assert leaf_identity(path) == "package-file:runtime-deps.zip"
    assert fixed_target("package-file:runtime-deps.zip") == (path, "file")
    assert leaf_identity("/opt/sparehash/src/sparehash/other.zip") is None
    assert fixed_target("package-file:../runtime-deps.zip") is None


def test_locked_export_is_installed_into_importable_zip(tmp_path: Path, monkeypatch) -> None:
    from qa import dependency_wheels

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv build tool unavailable")
    path = tmp_path / "sample-1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("sample/__init__.py", "version = '1.0'\n")
        archive.writestr("sample-1.0.dist-info/METADATA", "Metadata-Version: 2.1\nName: sample\nVersion: 1.0\n")
        archive.writestr("sample-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr("sample-1.0.dist-info/RECORD", "")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    exported = f'''lock-version = "1.0"
[[packages]]
name = "sample"
version = "1.0"
index = "https://pypi.org/simple"
wheels = [{{ url = "https://files.pythonhosted.org/sample-1.0-py3-none-any.whl", hashes = {{ sha256 = "{digest}" }} }}]
'''.encode()
    monkeypatch.setattr(dependency_wheels.subprocess, "check_output", lambda *a, **k: exported)
    output = tmp_path / "runtime-deps.zip"
    dependency_wheels.build_runtime_zip(tmp_path, output, uv=uv, fetch=lambda _: path.read_bytes())
    with zipfile.ZipFile(output) as bundle:
        assert "sample/__init__.py" in bundle.namelist()
        assert "sample-1.0.dist-info/METADATA" in bundle.namelist()
        assert not any("hypothesis" in name for name in bundle.namelist())
    env = dict(os.environ, PYTHONPATH=str(tmp_path / "malicious"))
    (tmp_path / "malicious").mkdir()
    (tmp_path / "malicious/sample.py").write_text("raise RuntimeError('untrusted')")
    result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c",
                             "import sys; sys.path.append(sys.argv[1]); import sample; print(sample.version)",
                             str(output)], cwd=tmp_path, env=env, capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "1.0"


def test_native_builder_puts_generated_zip_in_signed_archive(tmp_path: Path, monkeypatch) -> None:
    from qa import build_release, dependency_wheels

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv build tool unavailable")
    wheel = tmp_path / "sample-1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("sample/__init__.py", "version = '1.0'\n")
        archive.writestr("sample-1.0.dist-info/METADATA", "Metadata-Version: 2.1\nName: sample\nVersion: 1.0\n")
        archive.writestr("sample-1.0.dist-info/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr("sample-1.0.dist-info/RECORD", "")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    exported = f'''lock-version = "1.0"
[[packages]]
name = "sample"
version = "1.0"
index = "https://pypi.org/simple"
wheels = [{{ url = "https://files.pythonhosted.org/sample-1.0-py3-none-any.whl", hashes = {{ sha256 = "{digest}" }} }}]
'''.encode()
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        content = b'__version__ = "0.4.0"\n'
        item = tarfile.TarInfo("sparehash/__init__.py")
        item.size = len(content)
        archive.addfile(item, io.BytesIO(content))
    commit = "a" * 40
    pin = "A" * 40
    monkeypatch.setattr(build_release, "ROOT", tmp_path)
    monkeypatch.setattr(build_release, "APP_GPG_FINGERPRINT", pin)
    monkeypatch.setattr(build_release, "verify_archive", lambda *a: None)
    monkeypatch.setattr(build_release, "git", lambda *args: (
        "" if args[0] == "status" else '__version__ = "0.4.0"\n' if args[0] == "show" else commit))
    real_check_output = subprocess.check_output
    real_run = subprocess.run

    def output(args, **kwargs):
        if args[0] == "git" and "archive" in args:
            return raw.getvalue()
        if args[0] == uv and "export" in args:
            return exported
        return real_check_output(args, **kwargs)

    def run(args, **kwargs):
        if args[0] == "gpg" or args[:2] == ["uv", "build"]:
            return subprocess.CompletedProcess(args, 0)
        return real_run(args, **kwargs)

    monkeypatch.setattr(subprocess, "check_output", output)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(build_release, "build_runtime_zip", lambda root, out: dependency_wheels.build_runtime_zip(
        root, out, uv=uv, fetch=lambda _: wheel.read_bytes()))
    monkeypatch.setattr(sys, "argv", ["build_release.py", "--commit", commit, "--sign", pin,
                                      "--output", str(tmp_path / "dist")])
    assert build_release.main() == 0
    with tarfile.open(tmp_path / "dist/sparehash-0.4.0-bundle-v2.tar.gz") as archive:
        payload = archive.extractfile("sparehash/runtime-deps.zip")
        assert payload is not None
        with zipfile.ZipFile(io.BytesIO(payload.read())) as bundle:
            assert bundle.read("sample/__init__.py") == b"version = '1.0'\n"
