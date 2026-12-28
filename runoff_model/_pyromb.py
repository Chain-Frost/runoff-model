"""Select one PyRomb implementation for the lifetime of this provider."""

import re
from importlib import import_module
from types import ModuleType


def _release(module: ModuleType) -> tuple[int, ...]:
    """Only stable three-part releases participate in automatic upgrades."""
    value = getattr(module, "__version__", None)
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        return ()
    return tuple(map(int, value.split(".")))


def _select() -> tuple[ModuleType, str]:
    try:
        from ._vendor import pyromb as bundled
    except ModuleNotFoundError as error:
        if error.name != f"{__package__}._vendor":
            raise
        # An unpackaged development checkout has no bundled sources.
        return import_module("pyromb"), "installed"

    try:
        installed = import_module("pyromb")
        if _release(installed) <= _release(bundled):
            return bundled, "bundled"
        if getattr(installed, "QGIS_AUTHORING_API", None) != bundled.QGIS_AUTHORING_API:
            return bundled, "bundled, incompatible installed API"
        gis = import_module("pyromb.core.gis.geopackage")
        for module, names in (
            (installed, ("Builder", "Catchment", "Traveller", "URBS", "VectorLayer")),
            (
                gis,
                (
                    "read_layers",
                    "read_model",
                    "create_template",
                    "LayerData",
                    "load_layers",
                ),
            ),
            (
                import_module("pyromb.review"),
                ("review_model", "diagnostics_for_layers"),
            ),
        ):
            if not all(callable(getattr(module, name, None)) for name in names):
                return bundled, "bundled, incomplete installed API"
        if not hasattr(gis, "FIELDS"):
            return bundled, "bundled, incomplete installed schema"
    except ModuleNotFoundError as error:
        if error.name == "pyromb":
            return bundled, "bundled"
        return bundled, f"bundled, missing installed dependency {error.name}"
    except Exception as error:
        # An optional package can fail at import. Never retry a model run.
        return bundled, f"bundled, installed import failed with {type(error).__name__}"
    return installed, "installed"


pyromb, _source = _select()


def report_backend(feedback) -> None:
    version = getattr(pyromb, "__version__", "unknown version")
    feedback.pushInfo(f"PyRomb {version} ({_source})")
