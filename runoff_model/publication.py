"""Stage complete outputs beside their destination and never replace existing files."""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from qgis.core import QgsProcessingException


def publish(outputs: dict[Path, bytes]) -> None:
    """Publish one model or an adjacent URBS pair, rolling back failed links."""
    folder = next(iter(outputs)).parent
    if any(path.parent != folder for path in outputs):
        raise QgsProcessingException("Output files must share a directory.")
    try:
        with TemporaryDirectory(dir=folder) as scratch:
            for path, data in outputs.items():
                if path.exists() or path.is_symlink():
                    raise QgsProcessingException(f"Output already exists: {path}")
                (Path(scratch) / path.name).write_bytes(data)
            with ExitStack() as rollback:
                for path in outputs:
                    path.hardlink_to(Path(scratch) / path.name)
                    rollback.callback(path.unlink, missing_ok=True)
                rollback.pop_all()
    except OSError as error:
        raise QgsProcessingException(
            f"Cannot safely create model files: {error}"
        ) from error
