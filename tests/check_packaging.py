"""Check the QGIS install ZIP against the pinned PyRomb Git tree."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
VENDOR = "runoff_model/_vendor/"
SOURCE = "src/pyromb/"


def check_packaging(path: Path) -> None:
    revision = (ROOT / "pyromb-revision.txt").read_text(encoding="ascii").strip()
    source = Path(os.environ.get("PYROMB_ROOT", ROOT.parent / "pyromb"))
    git = ["git", "-C", str(source)]
    paths = subprocess.check_output(
        [*git, "ls-tree", "-r", "--name-only", revision, "--", "LICENSE", SOURCE],
        text=True,
    ).splitlines()
    expected = {f"{VENDOR}pyromb/{name.removeprefix(SOURCE)}": name for name in paths}
    assert f"{VENDOR}pyromb/LICENSE" in expected
    assert f"{VENDOR}pyromb/resources/formatting.json" in expected

    with ZipFile(path) as archive:
        names = archive.namelist()
        assert archive.testzip() is None
        assert len(names) == len(set(names))
        assert all(name.startswith("runoff_model/") for name in names)
        assert all(not name.endswith((".zip", ".whl", ".pyz")) for name in names)
        assert {name for name in names if name.startswith(VENDOR)} == {
            *expected,
            f"{VENDOR}__init__.py",
            f"{VENDOR}pyromb-revision.txt",
        }
        assert archive.read(f"{VENDOR}pyromb-revision.txt") == f"{revision}\n".encode()
        for target, name in expected.items():
            assert archive.read(target) == subprocess.check_output(
                [*git, "show", f"{revision}:{name}"]
            ), target
        assert archive.read("runoff_model/LICENSE") == (ROOT / "LICENSE").read_bytes()
        for name in names:
            if not name.startswith(VENDOR) and name != "runoff_model/LICENSE":
                assert archive.read(name) == (ROOT / name).read_bytes(), name

    with TemporaryDirectory() as temporary:
        rebuild = Path(temporary) / "runoff_model.zip"
        build = [sys.executable, str(ROOT / "package.py"), str(rebuild)]
        subprocess.run(build, check=True)
        expected_zip = path.read_bytes()
        assert rebuild.read_bytes() == expected_zip, "Package build is not reproducible"
        result = subprocess.run(build, check=False, capture_output=True, text=True)
        assert result.returncode != 0 and "FileExistsError" in result.stderr, result
        assert rebuild.read_bytes() == expected_zip, "Rebuilding replaced the ZIP"
    print(f"Validated reproducible install ZIP against PyRomb {revision}")


if __name__ == "__main__":
    check_packaging(Path(sys.argv[1]))
