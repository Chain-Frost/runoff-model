"""Check reviewed model matching and spatial results in headless QGIS Processing."""

import json
import os
import sys
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from check_processing import add_feature, run
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsGeometry,
    QgsProcessingException,
    QgsProject,
    QgsVariantUtils,
    QgsVectorLayer,
)
from qgis.testing import start_app


def model_layers(project):
    specs = {
        "IN_REACH": (
            "LineString",
            (
                "&field=up_id:string&field=down_id:string&field=t:integer"
                "&field=s:double&field=length_km:double"
            ),
            "LINESTRING(500000 6000000,501000 6000000)",
            {
                "id": "r1",
                "up_id": "a",
                "down_id": "out",
                "t": 1,
                "s": 0,
                "length_km": 1,
            },
        ),
        "IN_BASIN": (
            "Polygon",
            "",
            (
                "POLYGON((499500 5999500,500500 5999500,500500 6000500,"
                "499500 6000500,499500 5999500))"
            ),
            {"id": "A"},
        ),
        "IN_CENTROID": (
            "Point",
            "&field=subarea_id:string&field=fi:double&field=area_km2:double",
            "POINT(500000 6000000)",
            {"id": "a", "subarea_id": "A", "fi": 0.2, "area_km2": 1},
        ),
        "IN_CONFLUENCE": (
            "Point",
            "&field=out:integer&field=name:string",
            "POINT(501000 6000000)",
            {"id": "out", "out": 1, "name": "O"},
        ),
    }
    result = {}
    for key, (geometry, fields, wkt, attributes) in specs.items():
        layer = QgsVectorLayer(
            f"{geometry}?crs=epsg:28355&field=id:string{fields}", "Model", "memory"
        )
        assert layer.isValid(), key
        add_feature(layer, wkt, attributes)
        project.addMapLayer(layer)
        result[key] = layer
    return result


def source_state(layer):
    return (
        layer.fields().names(),
        layer.renderer().symbol().color().name(),
        layer.selectedFeatureIds(),
        [(f.attributes(), f.geometry().asWkt()) for f in layer.getFeatures()],
    )


def check_spatial(project, root):
    from runoff_model.spatial_results import RUN_MANIFEST

    source = model_layers(project)
    source["IN_REACH"].selectAll()
    original = {key: source_state(layer) for key, layer in source.items()}
    inputs = {key: layer.id() for key, layer in source.items()}
    pending = root / "review.json"
    catg = root / "approved.catg"
    review = json.loads(
        run("review_model", inputs | {"OUTPUT": str(pending)}, project)["SUMMARY"]
    )
    assert review["status"] == "pending", review
    approved = json.loads(
        run(
            "export_reviewed",
            inputs
            | {
                "OUTPUT": str(catg),
                "MANIFEST": str(pending),
                "CHECKPOINT": review["manifest_sha256"],
                "APPROVAL": "Test approval of reviewed model",
            },
            project,
        )["SUMMARY"]
    )
    assert approved["status"] == "approved"
    catg_sha256 = sha256(catg.read_bytes()).hexdigest()
    assert approved["model_sha256"] == catg_sha256

    exchange_path = root / "event.json"
    exchange = {
        "schema": "pyrorb.spatial.v1",
        "status": "computed_unvalidated",
        "project_id": "test-project",
        "event_id": "test-event",
        "model_sha256": catg_sha256,
        "stored_selection": {"engine": "python-cmd", "numerical_profile": "cmd-6.44"},
        "effective_selection": {
            "engine": "python-cmd",
            "numerical_profile": "cmd-6.44",
        },
        "selection_source": "project",
        "rainfall_profile": "legacy-rorb",
        "effective_inputs": {
            "timestep_hours": "0.5",
            "calculation_increments": 5,
            "loss_model": 1,
            "num_isa": 1,
            "num_bursts": 1,
        },
        "warnings": [
            {
                "code": "test_warning",
                "message": "A synthetic test warning.",
                "evidence_id": "test-evidence",
                "action": "Retain this warning in the run record.",
                "engine": "python-cmd",
                "numerical_profile": "cmd-6.44",
                "control_indices_one_based": [1],
            }
        ],
        "provenance": {
            "result_sha256": "1" * 64,
            "project_sha256": "2" * 64,
            "effective_model_sha256": "3" * 64,
            "source_file_hashes": [["sources/approved.catg", catg_sha256]],
            "implementation_revision": "test-code-revision",
            "package_version": None,
            "verified_wheel_sha256": None,
            "native_executable_sha256": None,
            "native_observed_version": None,
            "native_output_sha256": None,
            "native_clock_convention": None,
            "native_parity_status": "not_assessed",
            "numerical_acceptance": "unassessed",
        },
        "rows": [
            {
                "role": "reaches",
                "feature_id": "r1",
                "series_id": "print_2",
                "peak_m3s": 3.5,
                "peak_time_hours": 2,
            },
            {
                "role": "basins",
                "feature_id": "A",
                "series_id": "print_2",
                "peak_m3s": 3.5,
                "peak_time_hours": 2,
            },
            {
                "role": "centroids",
                "feature_id": "a",
                "series_id": "print_3",
                "peak_m3s": 0,
                "peak_time_hours": None,
            },
            {
                "role": "confluences",
                "feature_id": "out",
                "series_id": "print_1",
                "peak_m3s": 7,
                "peak_time_hours": 1,
            },
        ],
    }
    parameters = inputs | {
        "RESULTS": str(exchange_path),
        "MANIFEST": approved["manifest"],
    }

    def write(data):
        exchange_path.write_text(json.dumps(data), encoding="utf-8")

    def refused(expected, overrides=None):
        before = set(project.mapLayers())
        children = project.layerTreeRoot().children()
        dirty = project.isDirty()
        try:
            run("spatial_results", parameters | (overrides or {}), project)
        except QgsProcessingException as error:
            assert expected in str(error), (expected, str(error))
        else:
            raise AssertionError(f"Spatial import accepted invalid data: {expected}")
        assert set(project.mapLayers()) == before
        assert project.layerTreeRoot().children() == children
        assert project.isDirty() == dirty

    write(exchange)
    refused("approved CATG review", {"MANIFEST": str(pending)})
    refused("existing project layer by ID", {"IN_REACH": source["IN_REACH"].name()})
    refused("separate project layer", {"IN_CENTROID": source["IN_CONFLUENCE"].id()})
    changed = deepcopy(exchange)
    changed["model_sha256"] = "f" * 64
    changed["provenance"]["source_file_hashes"][0][1] = changed["model_sha256"]
    write(changed)
    refused("CATG SHA-256 differs")
    write(exchange | {"status": "validated"})
    refused("computed_unvalidated")
    write(exchange | {"provenance": {}})
    refused("provenance result_sha256")
    write(exchange | {"effective_inputs": {}})
    refused("invalid effective inputs")
    for fields, expected in (
        ({"role": "streams"}, "unknown spatial role"),
        ({"feature_id": "R1"}, "no feature for IDs"),
        ({"peak_m3s": True}, "finite number"),
        ({"peak_m3s": float("nan")}, "nonfinite JSON number"),
        ({"peak_m3s": -1}, "peak_m3s must be nonnegative"),
        ({"peak_time_hours": -1}, "peak_time_hours must be nonnegative"),
        ({"peak_m3s": 0}, "zero peak with a defined peak time"),
        ({"peak_time_hours": None}, "finite number"),
    ):
        changed = deepcopy(exchange)
        changed["rows"][0].update(fields)
        write(changed)
        refused(expected)
    write(exchange | {"rows": [*exchange["rows"], exchange["rows"][0]]})
    refused("Duplicate spatial results")
    changed = deepcopy(exchange)
    changed["rows"][1]["peak_time_hours"] = 3
    write(changed)
    refused("Conflicting metrics for series 'print_2'")

    write(exchange)
    basin = source["IN_BASIN"]
    assert basin.startEditing()
    assert basin.changeGeometry(
        next(basin.getFeatures()).id(),
        QgsGeometry.fromWkt(
            "POLYGON((499500 5999500,500600 5999500,500600 6000500,499500 6000500,499500 5999500))"
        ),
    )
    try:
        refused("Current project layers differ from the approved review inputs")
    finally:
        assert basin.rollBack()

    run_record = root / "spatial-run.json"
    output = run(
        "spatial_results",
        parameters | {"IN_REACH": source["IN_REACH"], "RUN_RECORD": str(run_record)},
        project,
    )
    summary = json.loads(output["SUMMARY"])
    assert output["RUN_RECORD"] == str(run_record)
    assert run_record.read_text(encoding="utf-8") == output["SUMMARY"] + "\n"
    project.setDirty(False)
    refused("Output already exists", {"RUN_RECORD": str(run_record)})
    assert run_record.read_text(encoding="utf-8") == output["SUMMARY"] + "\n"
    assert summary["parent_review"]["manifest_sha256"] == approved["manifest_sha256"]
    assert summary["parent_review"]["model_sha256"] == catg_sha256
    assert (
        summary["exchange"]["sha256"] == sha256(exchange_path.read_bytes()).hexdigest()
    )
    assert summary["simulation"] == {
        key: value for key, value in exchange.items() if key != "rows"
    }
    group = project.layerTreeRoot().children()[0]
    assert group.name() == summary["group"]
    assert "unvalidated" in group.name()
    assert group.customProperty(RUN_MANIFEST) == output["SUMMARY"]
    assert len(group.children()) == 4
    assert set(project.mapLayers()) == set(inputs.values()) | {
        item["layer_id"] for item in summary["results"].values()
    }
    for row in exchange["rows"]:
        entry = summary["results"][row["role"]]
        layer = project.mapLayer(entry["layer_id"])
        source_layer = project.mapLayer(entry["source_layer_id"])
        assert entry["feature_count"] == layer.featureCount() == 1
        assert layer.crs() == source_layer.crs()
        assert layer.readOnly()
        assert layer.customProperty(RUN_MANIFEST) == output["SUMMARY"]
        assert layer.renderer().classAttribute() == "peak_m3s"
        assert layer.renderer().rangeForValue(row["peak_m3s"]) is not None
        assert all("m³/s" in item.label() for item in layer.renderer().ranges())
        assert layer.attributeAlias(3) == "Elapsed time at peak (hours)"
        feature = next(layer.getFeatures())
        assert (
            feature.geometry().asWkb()
            == next(source_layer.getFeatures()).geometry().asWkb()
        )
        for name in ("feature_id", "series_id", "peak_m3s", "peak_time_hours"):
            if row[name] is None:
                assert QgsVariantUtils.isNull(feature[name])
            else:
                assert feature[name] == row[name], (name, row, feature.attributes())
    result_ids = [item["layer_id"] for item in summary["results"].values()]
    project.removeMapLayers(result_ids)
    project.layerTreeRoot().removeChildNode(group)
    assert set(project.mapLayers()) == set(inputs.values())

    reloaded = json.loads(run("spatial_results", parameters, project)["SUMMARY"])
    assert reloaded["exchange"] == summary["exchange"]
    assert reloaded["parent_review"] == summary["parent_review"]
    assert reloaded["simulation"] == summary["simulation"]
    assert reloaded["results"].keys() == summary["results"].keys()
    for role, info in reloaded["results"].items():
        assert info["source_layer_id"] == summary["results"][role]["source_layer_id"]
        assert info["layer_id"] not in result_ids
        assert (
            project.mapLayer(info["layer_id"]).featureCount() == info["feature_count"]
        )
    assert {key: source_state(layer) for key, layer in source.items()} == original


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = start_app(cleanup=False)
    sys.path.insert(0, str(Path(QgsApplication.pkgDataPath()) / "python" / "plugins"))
    from processing.core.Processing import Processing

    from runoff_model.runoff_model_provider import RunoffModelProvider

    Processing.initialize()
    provider = RunoffModelProvider()
    assert app.processingRegistry().addProvider(provider)
    project = QgsProject.instance()
    try:
        with TemporaryDirectory() as temporary:
            check_spatial(project, Path(temporary))
    finally:
        project.clear()
        app.processingRegistry().removeProvider(provider)
    print(f"Spatial results Processing checks passed in QGIS {Qgis.QGIS_VERSION}")


if __name__ == "__main__":
    main()
