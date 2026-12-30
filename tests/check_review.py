"""Exercise a user review and the handoff to the Python calculation engine."""

import json
import os
import runpy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from check_processing import run
from check_sources import ROLES
from qgis.core import QgsCoordinateReferenceSystem, QgsProcessingException, QgsProject
from qgis.testing import start_app


def refused(name, args, project):
    try:
        run(name, args, project)
    except QgsProcessingException:
        return
    raise AssertionError(f"Unexpectedly accepted {name}")


def route_and_map(root, project, catg, manifest, live):
    # PyRORB is an integration-test dependency only. QGIS consumes a portable JSON file.
    from pyrorb.engine_execution import run_engine_project, write_engine_result
    from pyrorb.project_json import import_rorb_project
    from pyrorb.rorb_codec import serialize_cmd_par, serialize_design_stm
    from pyrorb.rorb_model import from_json
    from pyrorb.spatial_results import SpatialBinding, project_spatial_results

    example = Path(os.environ["PYRORB_REPOSITORY"]) / "examples" / "synthetic-run.json"
    inputs = from_json(example.read_text(encoding="utf-8"))
    parameters, storm = root / "event.par", root / "event.stm"
    parameters.write_bytes(serialize_cmd_par(inputs.parameters))
    storm.write_bytes(serialize_design_stm(inputs.storm))
    config = root / "project.json"
    import_rorb_project(
        config,
        identifier="gis_storage_example",
        rainfall_profile="legacy-rorb",
        parameters=parameters,
        catchment=catg,
        storm=storm,
        write_manifest=True,
    )
    calculation = run_engine_project(config)
    assert calculation.calculation_status == "computed_unvalidated", (
        calculation.diagnostics
    )
    saved = root / "event.json"
    write_engine_result(saved, calculation)
    exchange = project_spatial_results(
        config, saved, [SpatialBinding("confluences", "outlet", "print_1")]
    )
    assert exchange["effective_selection"]["engine"] == "python-cmd"
    assert exchange["model_sha256"] == sha256(catg.read_bytes()).hexdigest()
    path = root / "map.json"
    path.write_text(json.dumps(exchange, allow_nan=False), encoding="utf-8")
    mapped = json.loads(
        run(
            "spatial_results",
            {**live, "RESULTS": str(path), "MANIFEST": manifest},
            project,
        )["SUMMARY"]
    )
    result = project.mapLayer(mapped["results"]["confluences"]["layer_id"])
    outlet = next(result.getFeatures())
    assert result.featureCount() == 1 and outlet["feature_id"] == "outlet"
    assert abs(outlet["peak_m3s"] - 4.104659557342529) < 1e-8
    assert outlet["peak_time_hours"] == 1.0
    print(
        "Mapped synthetic PyRORB outlet peak",
        outlet["peak_m3s"],
        "m3/s at",
        outlet["peak_time_hours"],
        "h",
    )


def check(root, project):
    examples = Path(os.environ["PYROMB_ROOT"]) / "examples"
    directory = root / "storage"
    runpy.run_path(str(examples / "gis_hydraulics.py"))["build_example"](
        directory, "storage"
    )
    project.setCrs(QgsCoordinateReferenceSystem("EPSG:7855"))
    source = {"MODEL": str(directory)}
    summary = json.loads(run("load_model", source, project)["SUMMARY"])
    assert len(summary["relations"]) == 3
    assert set(summary["layers"]) == set(ROLES)
    assert summary["extent"] == [299500, 5799500, 301600, 5800500], summary
    assert not summary["warnings"] and all(
        info["new"] for info in summary["layers"].values()
    )
    live = {ROLES[role]: info["id"] for role, info in summary["layers"].items()}
    again = json.loads(run("load_model", live, project)["SUMMARY"])
    assert not any(info["new"] for info in again["layers"].values())
    assert len(project.mapLayers()) == 7
    pending = root / "review.json"
    inputs = {
        **source,
        "OUTPUT": str(pending),
        "NOTE": "Check detention weir assumptions",
        "SHOW_INFERRED": True,
    }
    result = json.loads(run("review_model", inputs, project)["SUMMARY"])
    assert result["status"] == "pending", result
    assert result["backend"]["pyromb"] == "0.5.0"
    pinned = (
        (Path(__file__).resolve().parents[1] / "pyromb-revision.txt")
        .read_text()
        .strip()
    )
    assert result["backend"]["source"] == "bundled"
    assert result["backend"]["bundled_revision"] == pinned
    assert project.mapLayer(result["inferred_layer"]).featureCount() >= 2
    assert result["assumptions"] or result["inferences"]
    refused("review_model", inputs, project)
    catg = root / "approved.catg"
    export = {
        **source,
        "MANIFEST": str(pending),
        "OUTPUT": str(catg),
        "CHECKPOINT": result["manifest_sha256"],
        "APPROVAL": "Test reviewer accepted the fixture",
    }
    refused("export_reviewed", {**export, "CHECKPOINT": "0" * 64}, project)
    refused("export_reviewed", {**export, "APPROVAL": "  "}, project)
    tampered = root / "tampered.json"
    tampered.write_text(pending.read_text().replace("detention", "unknown"))
    refused("export_reviewed", {**export, "MANIFEST": str(tampered)}, project)
    assert not catg.exists()

    from runoff_model import review as review_module

    previous_backend = review_module._versions() | {"bundled_revision": "0" * 40}
    with patch.object(review_module, "_versions", return_value=previous_backend):
        refused("export_reviewed", export, project)
    assert not catg.exists()

    sidecar = Path(f"{catg}.json")
    sidecar.write_bytes(b"protected")
    refused("export_reviewed", export, project)
    assert not catg.exists() and sidecar.read_bytes() == b"protected"
    sidecar.unlink()

    hardlink = Path.hardlink_to

    def fail_second_link(destination, source):
        if destination == sidecar:
            assert catg.is_file(), "Expected the CATG link before its sidecar"
            raise OSError("Simulated failure publishing the review sidecar")
        hardlink(destination, source)

    with patch.object(Path, "hardlink_to", fail_second_link):
        refused("export_reviewed", export, project)
    assert not catg.exists() and not sidecar.exists()
    approved = json.loads(run("export_reviewed", export, project)["SUMMARY"])
    receipt = json.loads(Path(approved["manifest"]).read_text())
    assert receipt["parent_sha256"] == result["manifest_sha256"]
    assert receipt["status"] == "approved" and receipt["approval"] == export["APPROVAL"]
    assert sha256(catg.read_bytes()).hexdigest() == result["model_sha256"]
    refused("export_reviewed", export, project)
    route_and_map(root, project, catg, approved["manifest"], live)
    baseline = {
        **live,
        "PREVIOUS": approved["manifest"],
        "OUTPUT": str(root / "baseline.json"),
    }
    same = json.loads(run("review_model", baseline, project)["SUMMARY"])
    assert not same["changed_inputs"], same
    assert same["model_sha256"] == result["model_sha256"]
    assert all(not any(change.values()) for change in same["changes"].values()), same
    layer = project.mapLayer(live["IN_REACH"])
    feature = next(layer.getFeatures())
    assert layer.startEditing()
    try:
        assert layer.changeAttributeValue(
            feature.id(), layer.fields().indexFromName("length_km"), 1.2
        )
        changed = json.loads(
            run(
                "review_model",
                {**baseline, "OUTPUT": str(root / "change.json")},
                project,
            )["SUMMARY"]
        )
        assert changed["changed_inputs"] == ["reaches"], changed
        assert changed["change_counts"]["reaches"]["modified"] == 1
        assert feature["id"] in changed["changes"]["reaches"]["modified"], changed
        stale = root / "stale.catg"
        refused(
            "export_reviewed",
            {**export, **live, "MODEL": None, "OUTPUT": str(stale)},
            project,
        )
        assert not stale.exists()
        assert layer.changeAttributeValue(
            feature.id(), layer.fields().indexFromName("up_id"), "missing"
        )
        invalid = {
            **baseline,
            "OUTPUT": str(root / "blocked.json"),
            "SHOW_ISSUES": True,
        }
        blocked = json.loads(run("review_model", invalid, project)["SUMMARY"])
        assert blocked["status"] == "blocked" and blocked["diagnostics"], blocked
        assert project.mapLayer(blocked["issues_layer"]).featureCount() > 0, blocked
        refused(
            "export_reviewed",
            {
                **export,
                "MANIFEST": invalid["OUTPUT"],
                "CHECKPOINT": blocked["manifest_sha256"],
                "OUTPUT": str(stale),
            },
            project,
        )
        assert not stale.exists() and layer.isModified()
    finally:
        assert layer.rollBack()
    restored_path = root / "restored.json"
    restored = json.loads(
        run("review_model", {**baseline, "OUTPUT": str(restored_path)}, project)[
            "SUMMARY"
        ]
    )
    assert restored["status"] == "pending" and not restored["changed_inputs"]
    assert restored["model_sha256"] == result["model_sha256"]
    reopened = root / "recovered.catg"
    run(
        "export_reviewed",
        {
            **export,
            **live,
            "MODEL": None,
            "MANIFEST": str(restored_path),
            "CHECKPOINT": restored["manifest_sha256"],
            "OUTPUT": str(reopened),
        },
        project,
    )
    assert reopened.read_bytes() == catg.read_bytes()
    project.clear()
    path = root / "legacy.gpkg"
    runpy.run_path(str(examples / "gis_legacy.py"))["export"](path)
    review = run(
        "review_model",
        {"GPKG": str(path), "OUTPUT": str(root / "legacy.json")},
        project,
    )
    assert json.loads(review["SUMMARY"])["status"] == "pending"
    print(
        "Model loader, spatial diagnostics, changes, approval and manifest checks passed"
    )


if __name__ == "__main__":
    app = start_app()
    from processing.core.Processing import Processing

    from runoff_model import classFactory

    Processing.initialize()
    plugin = classFactory(None)
    plugin.initGui()
    try:
        with TemporaryDirectory() as tmp:
            check(Path(tmp), QgsProject.instance())
    finally:
        QgsProject.instance().clear()
        plugin.unload()
