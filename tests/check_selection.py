"""Exercise PyRomb selection using an extracted QGIS install and isolated imports."""

import os
import subprocess
import sys
from pathlib import Path
from shutil import copytree, ignore_patterns
from tempfile import TemporaryDirectory
from types import SimpleNamespace

BUNDLED_VERSION = "0.5.0"


def check_worker(expected_origin: str, expected_version: str) -> None:
    from runoff_model._pyromb import pyromb, report_backend
    from runoff_model.custom_types.qvector_layer import QVectorLayer
    from runoff_model.rorb_inputs import backend

    namespace = (
        "pyromb" if expected_origin == "installed" else "runoff_model._vendor.pyromb"
    )
    assert pyromb.__name__ == namespace, pyromb.__name__
    assert pyromb.__version__ == expected_version, pyromb.__version__
    assert backend().__name__ == f"{namespace}.core.gis.geopackage"
    assert QVectorLayer.__bases__ == (pyromb.VectorLayer,)

    messages: list[str] = []
    report_backend(SimpleNamespace(pushInfo=messages.append))
    assert any(
        expected_origin in message.casefold() and expected_version in message
        for message in messages
    ), messages


def run_worker(
    plugin: Path,
    installed: Path,
    expected_origin: str,
    expected_version: str,
    receipt: Path | None = None,
) -> None:
    env = {
        **os.environ,
        # QGIS 4 containers expose their Python bindings through PYTHONPATH.
        "PYTHONPATH": os.pathsep.join(
            [
                str(plugin),
                str(installed),
                *filter(None, os.getenv("PYTHONPATH", "").split(os.pathsep)),
            ]
        ),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if receipt is not None:
        # Each subprocess uses an isolated import path and an extracted ZIP.
        subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("check_processing.py").resolve()),
                "--installed" if expected_origin == "installed" else "--bundled",
                str(receipt),
            ],
            check=True,
            cwd=installed,
            env=env,
        )
    subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--worker",
            expected_origin,
            expected_version,
        ],
        check=True,
        cwd=installed,
        env=env,
    )


def check_selection(plugin: Path) -> None:
    bundled = plugin / "runoff_model" / "_vendor" / "pyromb"
    cases = (
        ("compatible-newer", "0.10.0", 2, None, "installed"),
        ("compatible-equal", BUNDLED_VERSION, 2, None, "bundled"),
        ("compatible-older", "0.3.9", 2, None, "bundled"),
        ("missing-api-marker", "0.5.1", None, None, "bundled"),
        ("incompatible-api-marker", "0.5.1", 1, None, "bundled"),
        ("prerelease", "0.5.1rc1", 2, None, "bundled"),
        ("broken-import", "0.5.1", 2, "import", "bundled"),
        ("missing-review", "0.5.1", 2, "review", "bundled"),
        ("missing-read-layers", "0.5.1", 2, "read_layers", "bundled"),
    )

    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        bundled_receipt = root / "bundled-export.json"
        installed_receipt = root / "installed-export.json"
        run_worker(plugin, root, "bundled", BUNDLED_VERSION, bundled_receipt)
        print("PyRomb selection passed without an installed copy", flush=True)

        for name, version, api, defect, origin in cases:
            installed = root / name
            package = installed / "pyromb"
            copytree(bundled, package, ignore=ignore_patterns("__pycache__"))
            with (package / "__init__.py").open("a", encoding="utf-8") as init:
                init.write(f"\n__version__ = {version!r}\n")
                if api is None:
                    init.write("del QGIS_AUTHORING_API\n")
                else:
                    init.write(f"QGIS_AUTHORING_API = {api}\n")
                if defect == "import":
                    init.write("raise ImportError('broken installed PyRomb')\n")
            if defect == "review":
                (package / "review.py").unlink()
            if defect == "read_layers":
                geopackage = package / "core" / "gis" / "geopackage.py"
                with geopackage.open("a", encoding="utf-8") as module:
                    module.write("\ndel read_layers\n")

            expected_version = version if origin == "installed" else BUNDLED_VERSION
            receipt = installed_receipt if origin == "installed" else None
            run_worker(plugin, installed, origin, expected_version, receipt)
            print(f"PyRomb selection passed for {name}", flush=True)
        assert installed_receipt.read_bytes() == bundled_receipt.read_bytes()
        print("Bundled and simulated compatible installed exports match", flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        check_worker(*sys.argv[2:])
    else:
        check_selection(Path(os.environ["RUNOFF_MODEL_PLUGIN"]).resolve())
