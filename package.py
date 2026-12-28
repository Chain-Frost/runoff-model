"""Build the standalone Runoff Model Builder install ZIP from reviewed files."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent


def package(destination: Path) -> None:
    """Include only the runtime modules, metadata, icon and licence."""
    plugin = ROOT / "runoff_model"
    paths = [
        *(
            plugin / name
            for name in (
                "__init__.py",
                "runoff_model.py",
                "runoff_model_provider.py",
                "build_rorb_algorithm.py",
                "build_urbs_algorithm.py",
                "publication.py",
                "geopackage_tools.py",
                "project_setup.py",
                "rorb_inputs.py",
            )
        ),
        *sorted((plugin / "custom_types").glob("*.py")),
        plugin / "metadata.txt",
        plugin / "icon.png",
    ]
    with ZipFile(destination, "x", compression=ZIP_DEFLATED) as archive:
        for path in paths:
            archive.write(path, path.relative_to(ROOT))
        archive.write(ROOT / "LICENSE", "runoff_model/LICENSE")


if __name__ == "__main__":
    package(Path("runoff_model.zip"))
