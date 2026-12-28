"""Review a snapshot, then export only after a decision on that exact snapshot."""

import json
from configparser import ConfigParser
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
from pathlib import Path

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProcessingException,
    QgsProcessingOutputString,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterFile,
    QgsProcessingParameterFileDestination,
    QgsProcessingParameterString,
    QgsVectorLayer,
)

from ._pyromb import _source, pyromb
from .geopackage_tools import Algorithm
from .publication import publish
from .rorb_inputs import (
    SPATIAL,
    TABLES,
    add_authoring_parameters,
    backend,
    read_authoring_model,
)

SCHEMA = "runoff_model.review.v1"


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return sha256(_json(value).encode()).hexdigest()


def _seal(record):
    record["manifest_sha256"] = _digest(record)
    return (_json(record) + "\n").encode()


def _unique(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise QgsProcessingException("Duplicate key in review manifest.")
    return record


def read_manifest(path):
    record = json.loads(
        Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique
    )
    if not isinstance(record, dict) or record.get("schema") != SCHEMA:
        raise QgsProcessingException("Expected a Runoff Model review manifest.")
    digest = record.pop("manifest_sha256", None)
    if _digest(record) != digest:
        raise QgsProcessingException("Review manifest integrity check failed.")
    if record.get("status") not in ("blocked", "pending", "approved"):
        raise QgsProcessingException("Invalid review status.")
    if record["status"] == "approved" and not str(record.get("approval") or "").strip():
        raise QgsProcessingException("Missing approval record.")
    record["manifest_sha256"] = digest
    return record


def snapshot_layers(raw):
    """Fingerprint authoring fields and original vertices, excluding provider FIDs."""
    fields = backend().FIELDS
    result = {}
    for role, layer in raw.items():
        allowed = set(fields[role])
        if role == "reaches":
            allowed.update(("upstream_id", "downstream_id"))
        crs = QgsCoordinateReferenceSystem.fromWkt(layer.crs) if layer.crs else None
        rows = []
        for i, row in enumerate(layer.rows):
            values = {k: v for k, v in row.items() if k in allowed and v is not None}
            rows.append(_digest([values, layer.xy[i] if layer.xy else None]))
        result[role] = {
            "count": len(rows),
            "sha256": _digest(sorted(rows)),
            "crs": (crs.authid() or crs.toWkt()) if crs else None,
        }
    return result


def _sources(algorithm, parameters, context):
    # Do not record database connection strings, filters or credentials.
    for key in ("GPKG", "MODEL"):
        value = algorithm.parameterAsFile(parameters, key, context)
        if value:
            return {key: Path(value).name}
    return {
        role: {"name": layer.name(), "id": layer.id(), "provider": layer.providerType()}
        for role, (key, *_) in (SPATIAL | TABLES).items()
        if (layer := algorithm.parameterAsVectorLayer(parameters, key, context))
        is not None
    }


def _inferences(raw):
    """Link the authoring defaults to the source features for optional display."""
    for role, field, label in (
        ("reaches", "up_id", "Direction from connectivity"),
        ("reaches", "length_km", "Length from line geometry"),
        ("centroids", "area_km2", "Area from basin geometry"),
    ):
        ids = [
            str(row["id"])
            for row in raw[role].rows
            if row.get(field) is None
            and not (field == "up_id" and row.get("upstream_id") is not None)
        ]
        if ids:
            key = "reach_ids" if role == "reaches" else "node_ids"
            yield {"code": field, "severity": "info", "message": label, key: ids}


def _markers(project, raw, findings, *, inferred=False):
    """Show linked issues without changing the selection or styling of source features."""
    if not project or not findings or not raw:
        return None
    systems = [
        QgsCoordinateReferenceSystem.fromWkt(layer.crs)
        for role, layer in raw.items()
        if role in SPATIAL
    ]
    if not systems or not systems[0].isValid() or any(s != systems[0] for s in systems):
        return None
    index = {}
    for role in ("centroids", "confluences", "reaches"):
        if role not in raw:
            continue
        for row, vertices in zip(raw[role].rows, raw[role].xy):
            if vertices:
                key = (
                    "reach_ids" if role == "reaches" else "node_ids",
                    str(row.get("id")),
                )
                if role == "reaches" and len(vertices) > 1:
                    line = QgsGeometry.fromPolylineXY(
                        [QgsPointXY(*point) for point in vertices]
                    )
                    mid = line.interpolate(line.length() / 2).asPoint()
                    position = (mid.x(), mid.y())
                else:
                    position = vertices[0]
                index.setdefault(key, []).append(position)
    layer = QgsVectorLayer(
        "Point?field=severity:string&field=code:string&field=feature_id:string&field=message:string",
        "Inferred model attributes" if inferred else "Model review issues",
        "memory",
    )
    layer.setCrs(systems[0])
    features = []
    for item in findings:
        targets = [
            (key, p)
            for kind in ("reach_ids", "node_ids")
            for key in item.get(kind, [])
            for p in index.get((kind, key), [])
        ]
        if not targets or item["code"] in {"endpoint", "crossing"}:
            targets.extend(("", point) for point in item.get("points", []))
        for key, point in targets:
            feature = QgsFeature(layer.fields())
            feature.setAttributes(
                [item["severity"], item["code"], key, item["message"]]
            )
            feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(*point)))
            features.append(feature)
    if not features:
        return None
    if not layer.dataProvider().addFeatures(features)[0]:
        raise QgsProcessingException("Could not create review markers.")
    layer.updateExtents()
    layer.renderer().setSymbol(
        QgsMarkerSymbol.createSimple(
            {
                "name": "circle" if inferred else "cross2",
                "color": "#ed9b21" if inferred else "#cf2f24",
                "size": "4",
            }
        )
    )
    layer.setReadOnly(True)
    project.addMapLayer(layer)
    return layer.id()


class Review(Algorithm):
    def name(self):
        return "review_model"

    def displayName(self):
        return "Review model changes and assumptions"

    def shortHelpString(self):
        return "Write a new review JSON. Review blocking issues and changes before authorising export."

    def flags(self):
        return super().flags() | Qgis.ProcessingAlgorithmFlag.NoThreading

    def initAlgorithm(self, configuration=None):
        add_authoring_parameters(self)
        self.addParameter(
            QgsProcessingParameterFile(
                "PREVIOUS",
                "Previous review or approved manifest",
                extension="json",
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterString(
                "NOTE",
                "Reason for changes and assumptions",
                multiLine=True,
                optional=True,
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                "SHOW_ISSUES", "Add temporary map markers for issues", False
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                "SHOW_INFERRED", "Map inferred attributes", False
            )
        )
        self.addParameter(
            QgsProcessingParameterFileDestination(
                "OUTPUT", "New review manifest", "JSON (*.json)"
            )
        )
        self.addOutput(QgsProcessingOutputString("SUMMARY", "Review summary (JSON)"))

    def run_task(self, parameters, context, feedback):
        path = Path(self.parameterAsFileOutput(parameters, "OUTPUT", context))
        if path.suffix.lower() != ".json":
            raise QgsProcessingException("Choose a new .json review file.")
        previous = self.parameterAsFile(parameters, "PREVIOUS", context)
        prior = read_manifest(previous) if previous else {}
        api = import_module(".review", pyromb.__name__)
        raw = {}
        try:
            model = read_authoring_model(
                self, parameters, context, feedback, capture=raw
            )
        except (ValueError, QgsProcessingException) as exc:
            if feedback.isCanceled() or not raw:
                raise
            findings = api.diagnostics_for_layers(raw)
            findings.append(
                {"code": "authoring", "severity": "error", "message": str(exc)}
            )
            review = {
                "diagnostics": findings,
                "assumptions": [],
                "model_sha256": None,
                "changes": {},
            }
        else:
            baseline = (
                prior.get("review")
                if prior.get("status") in ("pending", "approved")
                else None
            )
            review = api.review_model(model, previous=baseline)
        inputs = snapshot_layers(raw)
        issues = review["diagnostics"]
        blocked = not review["model_sha256"] or any(
            i["severity"] == "error" for i in issues
        )
        status = "blocked" if blocked else "pending"
        changes = sorted(
            role
            for role in inputs.keys() | prior.get("inputs", {}).keys()
            if inputs.get(role) != prior.get("inputs", {}).get(role)
        )
        record = {
            "schema": SCHEMA,
            "status": status,
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "parent_sha256": prior.get("manifest_sha256"),
            "inputs": inputs,
            "source": _sources(self, parameters, context),
            "backend": _versions(),
            "review": review,
            "note": self.parameterAsString(parameters, "NOTE", context),
            "inferences": [] if blocked else list(_inferences(raw)),
            "changed_inputs": changes,
        }
        if feedback.isCanceled():
            raise QgsProcessingException("Review cancelled.")
        publish({path: _seal(record)})
        summary = {
            key: record[key]
            for key in (
                "status",
                "manifest_sha256",
                "changed_inputs",
                "inferences",
                "note",
                "backend",
            )
        }
        summary.update(
            {
                k: review[k]
                for k in ("model_sha256", "changes", "assumptions", "diagnostics")
            }
        )
        summary["counts"] = {role: info["count"] for role, info in inputs.items()}
        summary["next_action"] = (
            "Correct the input errors and repeat review."
            if blocked
            else "Review changes and assumptions with the engineer before export."
        )
        summary["change_counts"] = {
            role: {kind: len(change[kind]) for kind in ("added", "removed", "modified")}
            for role, change in review["changes"].items()
        }
        if self.parameterAsBool(parameters, "SHOW_INFERRED", context):
            summary["inferred_layer"] = _markers(
                context.project(), raw, record["inferences"], inferred=True
            )
        if self.parameterAsBool(parameters, "SHOW_ISSUES", context):
            summary["issues_layer"] = _markers(context.project(), raw, issues)
        feedback.pushInfo(
            f"Review {status}. {len(issues)} findings. Checkpoint {record['manifest_sha256']}"
        )
        if previous:
            feedback.pushInfo("Changed input layers: " + (", ".join(changes) or "none"))
        for inference in record["inferences"]:
            ids = inference.get("node_ids", inference.get("reach_ids", []))
            feedback.pushInfo(f"{inference['message']} for {len(ids)} features.")
        feedback.pushInfo(summary["next_action"])
        for finding in issues[:10]:
            feedback.pushWarning(f"{finding['code']}: {finding['message']}")
        return {"OUTPUT": str(path), "SUMMARY": _json(summary)}


def _versions():
    metadata = ConfigParser(interpolation=None)
    metadata.read(Path(__file__).with_name("metadata.txt"), encoding="utf-8")

    pin = Path(__file__).parent / "_vendor" / "pyromb-revision.txt"
    return {
        "pyromb": pyromb.__version__,
        "bundled_revision": pin.read_text(encoding="ascii").strip()
        if pin.is_file()
        else None,
        "source": _source,
        "qgis": Qgis.QGIS_VERSION,
        "plugin": metadata["general"]["version"],
        "authoring_api": pyromb.QGIS_AUTHORING_API,
    }


class ExportReviewed(Algorithm):
    def name(self):
        return "export_reviewed"

    def displayName(self):
        return "Export approved RORB model"

    def shortHelpString(self):
        return "Recheck inputs and write a new CATG and decision manifest after explicit human review."

    def initAlgorithm(self, configuration=None):
        add_authoring_parameters(self)
        self.addParameter(
            QgsProcessingParameterFile("MANIFEST", "Pending review", extension="json")
        )
        self.addParameter(
            QgsProcessingParameterString("CHECKPOINT", "Reviewed manifest SHA-256")
        )
        self.addParameter(
            QgsProcessingParameterString(
                "APPROVAL", "Reviewer and decision", multiLine=True
            )
        )
        self.addParameter(
            QgsProcessingParameterFileDestination(
                "OUTPUT", "Approved catchment", "RORB Graphical (*.catg)"
            )
        )
        self.addOutput(QgsProcessingOutputString("SUMMARY", "Export summary (JSON)"))

    def run_task(self, parameters, context, feedback):
        prior = read_manifest(self.parameterAsFile(parameters, "MANIFEST", context))
        approval = self.parameterAsString(parameters, "APPROVAL", context).strip()
        checkpoint = self.parameterAsString(parameters, "CHECKPOINT", context)
        if (
            prior["status"] != "pending"
            or not approval
            or prior["manifest_sha256"] != checkpoint
        ):
            raise QgsProcessingException(
                "A pending review, matching checkpoint and explicit approval are required."
            )
        path = Path(self.parameterAsFileOutput(parameters, "OUTPUT", context))
        if path.suffix.lower() != ".catg":
            raise QgsProcessingException("Choose a new .catg destination.")
        raw = {}
        model = read_authoring_model(self, parameters, context, feedback, capture=raw)
        data = model.render().encode("ascii")
        review = prior["review"]
        current = import_module(".review", pyromb.__name__).review_model(model)
        if (
            _versions() != prior["backend"]
            or snapshot_layers(raw) != prior["inputs"]
            or sha256(data).hexdigest() != review["model_sha256"]
            or any(
                current[key] != review[key]
                for key in ("features", "feature_order", "diagnostics", "assumptions")
            )
            or any(f["severity"] == "error" for f in current["diagnostics"])
        ):
            raise QgsProcessingException(
                "Reviewed model changed. Repeat review before export."
            )
        approved = {
            "export_source": _sources(self, parameters, context),
            **prior,
            "status": "approved",
            "parent_sha256": checkpoint,
            "approved_utc": datetime.now(timezone.utc).isoformat(),
            "approval": approval,
            "catg": path.name,
        }
        del approved["manifest_sha256"]
        sidecar = Path(str(path) + ".json")
        if feedback.isCanceled():
            raise QgsProcessingException("Export cancelled.")
        publish({path: data, sidecar: _seal(approved)})
        return {
            "OUTPUT": str(path),
            "SUMMARY": _json(
                {
                    "status": "approved",
                    "model_sha256": review["model_sha256"],
                    "manifest": str(sidecar),
                    "manifest_sha256": approved["manifest_sha256"],
                }
            ),
        }
