"""Join a portable PyRORB event result to explicitly selected QGIS model layers."""

import json
import re
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import NamedTuple

from qgis.core import (
    Qgis,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFields,
    QgsGraduatedSymbolRenderer,
    QgsMemoryProviderUtils,
    QgsProcessingException,
    QgsProcessingOutputString,
    QgsProcessingParameterFile,
    QgsProcessingParameterFileDestination,
    QgsProcessingParameterVectorLayer,
    QgsRendererRange,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QMetaType
from qgis.PyQt.QtGui import QColor

from .geopackage_tools import Algorithm
from .project_setup import SPATIAL as LAYER_NAMES
from .project_setup import symbol_for
from .publication import publish
from .review import read_manifest, snapshot_layers
from .rorb_inputs import (
    ASSET_DIRECTORY,
    SPATIAL,
    TABLES,
    is_supplied,
    read_authoring_model,
)

RUN_MANIFEST = "runoff_model/run_manifest"
_COLORS = ("#bfdbef", "#82b8de", "#478fc5", "#1d6396", "#103e6d")
_DISPLAY_ORDER = ("confluences", "centroids", "reaches", "basins")
_RESULT_FIELDS = (
    ("feature_id", QMetaType.Type.QString, "Model feature ID"),
    ("series_id", QMetaType.Type.QString, "Saved hydrograph ID"),
    ("peak_m3s", QMetaType.Type.Double, "Peak flow (m³/s)"),
    ("peak_time_hours", QMetaType.Type.Double, "Elapsed time at peak (hours)"),
)


class _Peak(NamedTuple):
    feature_id: str
    series_id: str
    peak_m3s: float
    peak_time_hours: float | None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError(f"nonfinite JSON number {value}")


def _text(value, label):
    if not isinstance(value, str) or not value or value != value.strip():
        raise QgsProcessingException(f"{label} must be a nonblank, unpadded string.")
    return value


def _number(value, label):
    try:
        if type(value) in (int, float) and isfinite(value):
            return float(value)
    except OverflowError:
        pass
    raise QgsProcessingException(f"{label} must be a finite number.")


def _hash(value, label):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise QgsProcessingException(f"{label} must be a lowercase SHA-256 digest.")
    return value


def _validate_simulation(document):
    for key in ("project_id", "event_id"):
        _text(document.get(key), f"Spatial results {key}")
    selection_keys = {"engine", "numerical_profile"}
    for key in ("stored_selection", "effective_selection"):
        selection = document.get(key)
        if not isinstance(selection, dict) or selection.keys() != selection_keys:
            raise QgsProcessingException(f"Spatial results must specify {key}.")
        for field, value in selection.items():
            _text(value, f"{key} {field}")
    effective = document["effective_selection"]
    source = document.get("selection_source")
    if source not in ("project", "api_override", "cli_override") or (
        source == "project" and document["stored_selection"] != effective
    ):
        raise QgsProcessingException(
            "Spatial results have an invalid selection source."
        )
    if document.get("rainfall_profile") not in (
        "explicit",
        "legacy-rorb",
        "arr-2026v1",
    ):
        raise QgsProcessingException(
            "Spatial results have an unknown rainfall profile."
        )

    settings = document.get("effective_inputs")
    numeric = ("calculation_increments", "loss_model", "num_bursts", "num_isa")
    if (
        not isinstance(settings, dict)
        or any(type(value) not in (str, int) for value in settings.values())
        or any(type(settings.get(key)) is not int for key in numeric)
    ):
        raise QgsProcessingException("Spatial results have invalid effective inputs.")
    timestep = _text(settings.get("timestep_hours"), "Effective timestep_hours")
    try:
        hours = Decimal(timestep)
    except InvalidOperation as error:
        raise QgsProcessingException(
            "Effective timestep_hours must be positive."
        ) from error
    if not hours.is_finite() or hours <= 0:
        raise QgsProcessingException(
            "Effective timestep_hours must be finite and positive."
        )

    warnings = document.get("warnings")
    if not isinstance(warnings, list):
        raise QgsProcessingException("Spatial results warnings must be a list.")
    for warning in warnings:
        if not isinstance(warning, dict) or any(
            warning.get(key) != effective[key] for key in selection_keys
        ):
            raise QgsProcessingException(
                "A spatial results warning differs from the effective selection."
            )
        for key in ("code", "message", "evidence_id", "action"):
            _text(warning.get(key), f"Spatial results warning {key}")
        indices = warning.get("control_indices_one_based")
        if not isinstance(indices, list) or any(
            type(index) is not int or index < 1 for index in indices
        ):
            raise QgsProcessingException(
                "A spatial results warning has invalid control indices."
            )

    provenance = document.get("provenance")
    if not isinstance(provenance, dict):
        raise QgsProcessingException("Spatial results must record PyRORB provenance.")
    for key in ("result_sha256", "project_sha256", "effective_model_sha256"):
        _hash(provenance.get(key), f"Spatial results provenance {key}")
    for key in (
        "verified_wheel_sha256",
        "native_executable_sha256",
        "native_output_sha256",
    ):
        if provenance.get(key) is not None:
            _hash(provenance[key], f"Spatial results provenance {key}")
    identity = ("implementation_revision", "package_version")
    if all(provenance.get(key) is None for key in identity):
        raise QgsProcessingException(
            "Spatial results must identify the PyRORB version or implementation revision."
        )
    for key in (*identity, "native_observed_version", "native_clock_convention"):
        if provenance.get(key) is not None:
            _text(provenance[key], f"Spatial results provenance {key}")
    if (
        provenance.get("native_parity_status") != "not_assessed"
        or provenance.get("numerical_acceptance") != "unassessed"
    ):
        raise QgsProcessingException(
            "Spatial results have unexpected qualification claims."
        )
    sources = provenance.get("source_file_hashes")
    if not isinstance(sources, list):
        raise QgsProcessingException(
            "Spatial results must record the source file hashes."
        )
    hashes = set()
    for entry in sources:
        if not isinstance(entry, list) or len(entry) != 2:
            raise QgsProcessingException(
                "Invalid spatial results source file hash entry."
            )
        _text(entry[0], "Spatial results source path")
        hashes.add(_hash(entry[1], "Spatial results source file hash"))
    if document["model_sha256"] not in hashes:
        raise QgsProcessingException(
            "The CATG SHA-256 is missing from spatial results source provenance."
        )


def _read_exchange(path):
    try:
        data = path.read_bytes()
        document = json.loads(
            data, object_pairs_hook=_unique_object, parse_constant=_invalid_constant
        )
    except (OSError, ValueError) as error:
        raise QgsProcessingException(
            f"Cannot read spatial results {path}: {error}"
        ) from error
    if not isinstance(document, dict) or document.get("schema") != "pyrorb.spatial.v1":
        raise QgsProcessingException(
            "Expected spatial results schema pyrorb.spatial.v1."
        )
    if document.get("status") != "computed_unvalidated":
        raise QgsProcessingException(
            "Expected spatial results with status computed_unvalidated."
        )
    _hash(document.get("model_sha256"), "Spatial results CATG SHA-256")
    _validate_simulation(document)

    rows = document.pop("rows", None)
    if not isinstance(rows, list) or not rows:
        raise QgsProcessingException(
            "Spatial results must contain at least one mapped row."
        )
    expected = {"role", *_Peak._fields}
    peaks = {}
    metrics_by_series = {}
    for index, row in enumerate(rows, 1):
        label = f"Spatial results row {index}"
        if not isinstance(row, dict) or row.keys() != expected:
            raise QgsProcessingException(
                f"{label} must contain {', '.join(sorted(expected))}."
            )
        role = _text(row["role"], f"{label} role")
        if role not in SPATIAL:
            raise QgsProcessingException(f"{label} has unknown spatial role {role!r}.")
        feature_id = _text(row["feature_id"], f"{label} feature_id")
        series_id = _text(row["series_id"], f"{label} series_id")
        peak = _number(row["peak_m3s"], f"{label} peak_m3s")
        if peak < 0:
            raise QgsProcessingException(f"{label} peak_m3s must be nonnegative.")
        time = row["peak_time_hours"]
        if peak == 0:
            if time is not None:
                raise QgsProcessingException(
                    f"{label} has a zero peak with a defined peak time."
                )
        else:
            time = _number(time, f"{label} peak_time_hours")
            if time < 0:
                raise QgsProcessingException(
                    f"{label} peak_time_hours must be nonnegative."
                )
        role_peaks = peaks.setdefault(role, {})
        if feature_id in role_peaks:
            raise QgsProcessingException(
                f"Duplicate spatial results for {role} ID {feature_id!r}."
            )
        if metrics_by_series.setdefault(series_id, (peak, time)) != (peak, time):
            raise QgsProcessingException(
                f"Conflicting metrics for series {series_id!r}."
            )
        role_peaks[feature_id] = _Peak(feature_id, series_id, peak, time)
    return document, peaks, sha256(data).hexdigest()


def _cancel_if_requested(feedback):
    if feedback.isCanceled():
        raise QgsProcessingException("Spatial results import cancelled.")


def _peak_ranges(peaks):
    values = sorted(
        {peak.peak_m3s for role in peaks.values() for peak in role.values()}
    )
    count = min(len(values), len(_COLORS))
    if count == 1:
        return [(values[0], values[0], _COLORS[3])]
    lower = values[0]
    ranges = []
    for index in range(1, count + 1):
        upper = values[(index * len(values) - 1) // count]
        color = _COLORS[round((index - 1) * (len(_COLORS) - 1) / (count - 1))]
        ranges.append((lower, upper, color))
        lower = upper
    return ranges


def _result_layer(role, source, peaks, ranges, feedback):
    index = source.fields().indexFromName("id")
    if index < 0:
        raise QgsProcessingException(
            f"{role} requires an explicit id field for spatial results."
        )
    fields = QgsFields()
    for name, field_type, _ in _RESULT_FIELDS:
        fields.append(QgsField(name, field_type))
    result = QgsMemoryProviderUtils.createMemoryLayer(
        LAYER_NAMES[role], fields, source.wkbType(), source.crs(), False
    )
    if result is None or not result.isValid():
        raise QgsProcessingException(f"Cannot create the {role} results layer.")
    seen = set()
    copies = []
    for feature in source.getFeatures(
        QgsFeatureRequest().setSubsetOfAttributes([index])
    ):
        _cancel_if_requested(feedback)
        feature_id = _text(feature[index], f"{role} feature {feature.id()} id")
        if feature_id in seen:
            raise QgsProcessingException(
                f"{role} contains duplicate ID {feature_id!r}."
            )
        seen.add(feature_id)
        if feature_id in peaks:
            copy = QgsFeature(fields)
            copy.setGeometry(feature.geometry())
            copy.setAttributes(list(peaks[feature_id]))
            copies.append(copy)
    if missing := peaks.keys() - seen:
        raise QgsProcessingException(
            f"{role} has no feature for IDs {sorted(missing)!r}."
        )
    added, _ = result.dataProvider().addFeatures(copies)
    if not added:
        raise QgsProcessingException(f"Cannot populate the {role} results layer.")
    result.updateExtents()
    for index, (_, _, alias) in enumerate(_RESULT_FIELDS):
        result.setFieldAlias(index, alias)
    result.setDisplayExpression('"feature_id"')
    classes = []
    for lower, upper, color in ranges:
        symbol = symbol_for(role)
        symbol.setColor(QColor(color))
        label = f"{upper:.6g}" if lower == upper else f"{lower:.6g} to {upper:.6g}"
        classes.append(QgsRendererRange(lower, upper, symbol, f"{label} m³/s"))
    result.setRenderer(QgsGraduatedSymbolRenderer("peak_m3s", classes))
    result.setReadOnly(True)
    result.setCustomProperty("runoff_model/source_layer_id", source.id())
    result.setCustomProperty("runoff_model/role", role)
    return result


class SpatialResults(Algorithm):
    def name(self):
        return "spatial_results"

    def displayName(self):
        return "Map PyRORB event results"

    def shortHelpString(self):
        return (
            "Match a PyRORB spatial results JSON and an approved review manifest to their "
            "current project layers, then add temporary layers styled by peak discharge. "
            "Select the four model layers and any tables and asset directory used for review. "
            "Choose a new run record file to save the import provenance."
        )

    def flags(self):
        return super().flags() | Qgis.ProcessingAlgorithmFlag.NoThreading

    def initAlgorithm(self, configuration=None):
        self.addParameter(
            QgsProcessingParameterFile(
                "RESULTS", "PyRORB spatial results", extension="json"
            )
        )
        self.addParameter(
            QgsProcessingParameterFile(
                "MANIFEST", "Approved CATG review manifest", extension="json"
            )
        )
        for key, label, source_type, _ in SPATIAL.values():
            self.addParameter(
                QgsProcessingParameterVectorLayer(key, label, [source_type])
            )
        for key, label in TABLES.values():
            self.addParameter(
                QgsProcessingParameterVectorLayer(
                    key, label, [Qgis.ProcessingSourceType.Vector], optional=True
                )
            )
        self.addParameter(
            QgsProcessingParameterFile(
                ASSET_DIRECTORY,
                "Prescribed STM asset directory",
                behavior=Qgis.ProcessingFileParameterBehavior.Folder,
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterFileDestination(
                "RUN_RECORD",
                "New spatial run record",
                "JSON (*.json)",
                optional=True,
                createByDefault=False,
            )
        )
        self.addOutput(
            QgsProcessingOutputString("SUMMARY", "Spatial results import manifest")
        )

    def run_task(self, parameters, context, feedback):
        project = context.project()
        if project is None:
            raise QgsProcessingException(
                "Open the QGIS project containing the reviewed model."
            )

        results_path = Path(
            self.parameterAsFile(parameters, "RESULTS", context)
        ).resolve()
        review_path = Path(
            self.parameterAsFile(parameters, "MANIFEST", context)
        ).resolve()
        record_setting = self.parameterAsFileOutput(parameters, "RUN_RECORD", context)
        record_path = Path(record_setting).absolute() if record_setting else None
        if record_path is not None and record_path.suffix.lower() != ".json":
            raise QgsProcessingException(
                "Choose a new .json file for the spatial run record."
            )
        review = read_manifest(review_path)
        if review["status"] != "approved":
            raise QgsProcessingException("Select an approved CATG review manifest.")
        simulation, peaks, exchange_sha256 = _read_exchange(results_path)
        model_sha256 = review["review"]["model_sha256"]
        if simulation["model_sha256"] != model_sha256:
            raise QgsProcessingException(
                "The spatial results CATG SHA-256 differs from the approved model."
            )

        layer_parameters = {
            ASSET_DIRECTORY: self.parameterAsFile(parameters, ASSET_DIRECTORY, context)
        }
        sources = {}
        used_ids = set()
        for role, definition in (SPATIAL | TABLES).items():
            key = definition[0]
            if role in TABLES and not is_supplied(parameters, key):
                continue
            supplied = parameters.get(key)
            layer_id = (
                supplied.id() if isinstance(supplied, QgsVectorLayer) else supplied
            )
            layer = project.mapLayer(layer_id) if isinstance(layer_id, str) else None
            if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
                raise QgsProcessingException(
                    f"Choose an existing project layer by ID for {role}."
                )
            if layer_id in used_ids:
                raise QgsProcessingException(
                    "Choose a separate project layer for every model role."
                )
            used_ids.add(layer_id)
            sources[role] = layer
            layer_parameters[key] = layer_id

        raw = {}
        model = read_authoring_model(
            self, layer_parameters, context, feedback, capture=raw
        )
        if snapshot_layers(raw) != review["inputs"]:
            raise QgsProcessingException(
                "Current project layers differ from the approved review inputs."
            )
        if sha256(model.render().encode("ascii")).hexdigest() != model_sha256:
            raise QgsProcessingException(
                "Current project layers produce a different CATG SHA-256."
            )

        ranges = _peak_ranges(peaks)
        outputs = {
            role: _result_layer(role, sources[role], peaks[role], ranges, feedback)
            for role in _DISPLAY_ORDER
            if role in peaks
        }
        event = f"{simulation['project_id']} / {simulation['event_id']}"
        group_name = f"PyRORB results (unvalidated) [{event}]"
        manifest = {
            "schema": "runoff_model.spatial_import.v1",
            "group": group_name,
            "exchange": {"path": str(results_path), "sha256": exchange_sha256},
            "parent_review": {
                "path": str(review_path),
                "manifest_sha256": review["manifest_sha256"],
                "model_sha256": model_sha256,
            },
            "simulation": simulation,
            "results": {
                role: {
                    "layer_id": layer.id(),
                    "source_layer_id": sources[role].id(),
                    "feature_count": len(peaks[role]),
                }
                for role, layer in outputs.items()
            },
        }
        summary = json.dumps(manifest, sort_keys=True, allow_nan=False)
        _cancel_if_requested(feedback)
        tree = project.layerTreeRoot()
        was_dirty = project.isDirty()
        group = tree.insertGroup(0, group_name)
        output_ids = [layer.id() for layer in outputs.values()]
        try:
            group.setCustomProperty(RUN_MANIFEST, summary)
            for layer in outputs.values():
                layer.setCustomProperty(RUN_MANIFEST, summary)
            added = project.addMapLayers(list(outputs.values()), False)
            if len(added) != len(outputs):
                raise QgsProcessingException(
                    "Could not add all spatial results layers to the project."
                )
            for layer in added:
                group.addLayer(layer)
            if record_path is not None:
                publish({record_path: (summary + "\n").encode("utf-8")})
        except Exception:
            project.removeMapLayers(output_ids)
            tree.removeChildNode(group)
            project.setDirty(was_dirty)
            raise
        count = sum(map(len, peaks.values()))
        feedback.pushInfo(f"Mapped {count} unvalidated PyRORB peak results.")
        for warning in simulation["warnings"]:
            feedback.pushWarning(
                f"[{warning['code']}] {warning['message']} {warning['action']}"
            )
        result = {"SUMMARY": summary}
        if record_path is not None:
            result["RUN_RECORD"] = str(record_path)
        return result
