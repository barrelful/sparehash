"""Read-only wheel/sdist licence, source and dependency checks (stdlib only)."""

import email
import re
import sys
import tarfile
import zipfile
from pathlib import Path


def check(directory: Path, *, source: Path | None = None, version: str | None = None) -> None:
    wheel, = directory.glob("*.whl")
    sdist, = (path for path in directory.glob("*.tar.gz")
              if not path.name.endswith(("-source.tar.gz", "-bundle-v2.tar.gz")))
    source = Path(__file__).resolve().parents[1] if source is None else source
    with zipfile.ZipFile(wheel) as archive:
        metadata = email.message_from_bytes(archive.read(next(n for n in archive.namelist() if n.endswith(".dist-info/METADATA"))))
        if version is not None:
            assert metadata.get_all("Version") == [version], "wheel version mismatch"
        requirements = metadata.get_all("Requires-Dist", [])
        assert len(requirements) == 1 and re.fullmatch(r"urllib3[<>=,0-9. ]+", requirements[0]), requirements
        assert archive.read("sparehash/THIRD_PARTY_NOTICES.md") == (source / "THIRD_PARTY_NOTICES.md").read_bytes()
        licence = next(n for n in archive.namelist() if n.endswith("/licenses/LICENSE"))
        assert archive.read(licence) == (source / "LICENSE").read_bytes()
        for path in (source / "sparehash").glob("*.py"):
            assert archive.read("sparehash/" + path.name) == path.read_bytes(), path.name
    with tarfile.open(sdist) as archive:
        if version is not None:
            package_info = archive.extractfile(f"sparehash-{version}/PKG-INFO")
            assert package_info is not None, "missing sdist metadata"
            metadata = email.message_from_bytes(package_info.read())
            assert metadata.get_all("Version") == [version], "sdist version mismatch"
        for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            member = next(n for n in archive.getnames() if n.endswith("/" + name))
            assert archive.extractfile(member).read() == (source / name).read_bytes()
    print("Artifacts passed: source, GPL/attribution, urllib3 as the only runtime dependency")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
