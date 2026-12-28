"""Build the Runoff Model Builder install ZIP with the pinned PyRomb source."""

import argparse
import os
import re
import subprocess
from io import BytesIO
from pathlib import Path, PurePosixPath
from tarfile import open as open_tar
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent
VENDOR = PurePosixPath("runoff_model/_vendor")
PYROMB_SOURCE = PurePosixPath("src/pyromb")


def _vendored_files() -> dict[str, bytes]:
    pin = ROOT / "pyromb-revision.txt"
    revision = pin.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError(f"Expected a full PyRomb commit SHA in {pin}")

    source = Path(os.environ.get("PYROMB_ROOT", ROOT.parent / "pyromb")).resolve()
    git = ["git", "-C", str(source)]
    resolved = subprocess.check_output(
        [*git, "rev-parse", "--verify", f"{revision}^{{commit}}"], text=True
    ).strip()
    if resolved != revision:
        raise ValueError(f"PyRomb revision {revision} does not name a commit")
    snapshot = subprocess.check_output(
        [*git, "archive", "--format=tar", revision, "--", "LICENSE", str(PYROMB_SOURCE)]
    )

    files = {
        str(VENDOR / "__init__.py"): b'"""Build-time vendored dependencies."""\n',
        str(VENDOR / pin.name): f"{revision}\n".encode("ascii"),
    }
    with open_tar(fileobj=BytesIO(snapshot), mode="r:") as archive:
        for member in archive:
            if member.isdir():
                continue
            path = PurePosixPath(member.name)
            if path == PurePosixPath("LICENSE"):
                target = VENDOR / "pyromb" / path
            else:
                target = VENDOR / "pyromb" / path.relative_to(PYROMB_SOURCE)
                if path.suffix not in {".py", ".json"}:
                    raise ValueError(f"Unexpected PyRomb package file {path}")
            if not member.isfile():
                raise ValueError(f"Expected a regular PyRomb package file at {path}")
            with archive.extractfile(member) as content:
                files[str(target)] = content.read()

    for required in ("LICENSE", "__init__.py", "resources/formatting.json"):
        if str(VENDOR / "pyromb" / required) not in files:
            raise ValueError(f"PyRomb snapshot is missing {required}")
    return files


def package(destination: Path) -> None:
    """Create a fresh plugin ZIP with source and resources from the exact pin."""
    plugin = ROOT / "runoff_model"
    paths = [
        *(
            plugin / name
            for name in (
                "__init__.py",
                "_pyromb.py",
                "runoff_model.py",
                "runoff_model_provider.py",
                "build_rorb_algorithm.py",
                "build_urbs_algorithm.py",
                "publication.py",
                "geopackage_tools.py",
                "project_setup.py",
                "rorb_inputs.py",
                "review.py",
                "spatial_results.py",
            )
        ),
        *sorted((plugin / "custom_types").glob("*.py")),
        plugin / "metadata.txt",
        plugin / "icon.png",
    ]
    files = {path.relative_to(ROOT).as_posix(): path.read_bytes() for path in paths}
    files["runoff_model/LICENSE"] = (ROOT / "LICENSE").read_bytes()
    files.update(_vendored_files())
    with ZipFile(destination, "x") as archive:
        for name, data in sorted(files.items()):
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", nargs="?", default="runoff_model.zip", type=Path)
    package(parser.parse_args().destination)
