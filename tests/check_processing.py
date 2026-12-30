"""Exercise the Runoff Model plugin through the real headless QGIS Processing registry."""

import importlib.util
import json
import os
import runpy
import subprocess
import sys
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsFeature,
    QgsGeometry,
    QgsProcessingContext,
    QgsProcessingException,
    QgsProject,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.testing import start_app

ROOT = Path(__file__).resolve().parents[1]


def run(name, options, project):
    from processing import run as processing_run

    context = QgsProcessingContext()
    context.setProject(project)
    return processing_run(f"runoff_model:{name}", options, context=context)


def add_feature(layer, wkt, fields):
    feature = QgsFeature(layer.fields())
    geometry = QgsGeometry.fromWkt(wkt)
    if QgsWkbTypes.isMultiType(layer.wkbType()):
        geometry.convertToMultiType()
    feature.setGeometry(geometry)
    for field, value in fields.items():
        feature[field] = value
    assert layer.startEditing()
    assert layer.addFeature(feature)
    assert layer.commitChanges(), layer.commitErrors()


def check_model(
    project, source, split, output, *, profile_exports=None, readback=False
):
    algorithm = "create_split_template" if split else "create_template"
    model_input = {"MODEL" if split else "GPKG": str(source)}
    kwargs = {"CRS": "EPSG:28355", "ADVANCED": True, "OUTPUT": str(source)}
    assert run(algorithm, kwargs, project)["OUTPUT"] == str(source)

    preloaded = set()
    existing_reach_color = None
    if split:
        existing = QgsVectorLayer(
            str(source / "centroids.gpkg"), "Subarea centroids", "ogr"
        )
        assert existing.isValid()
        project.addMapLayer(existing)
    else:
        from runoff_model.project_setup import OPTIONAL, SPATIAL

        for table, label in (SPATIAL | OPTIONAL).items():
            layer = QgsVectorLayer(f"{source}|layername={table}", label, "ogr")
            assert layer.isValid()
            project.addMapLayer(layer)
            preloaded.add(layer.id())
            if table == "reaches":
                existing_reach_color = layer.renderer().symbol().color().name()
    run("load_model", model_input, project)
    if split:
        assert len(project.mapLayers()) == 7 and existing.id() in project.mapLayers()
    if preloaded:
        assert set(project.mapLayers()) == preloaded
    layers = {layer.name(): layer for layer in project.mapLayers().values()}
    assert {
        "Subarea centroids",
        "Subarea boundaries",
        "Confluences",
        "Routing reaches",
    } <= layers.keys()
    centroids = layers["Subarea centroids"]
    basins = layers["Subarea boundaries"]
    confluences = layers["Confluences"]
    reaches = layers["Routing reaches"]
    assert centroids.crs().authid() == "EPSG:28355"
    assert (
        centroids.editorWidgetSetup(
            centroids.fields().indexFromName("subarea_id")
        ).type()
        == "RelationReference"
    )
    assert (
        confluences.editorWidgetSetup(
            confluences.fields().indexFromName("profile")
        ).type()
        == "ValueMap"
    )
    gauge = confluences.editorWidgetSetup(confluences.fields().indexFromName("gauge"))
    assert {"Dummy": 2} in gauge.config()["map"]
    assert reaches.renderer().symbol().color().name() == (
        existing_reach_color or "#1d6396"
    )
    assert all(
        relation.isValid()
        for relation in project.relationManager().relations().values()
    )
    assert len(project.relationManager().relations()) == 3
    curves = layers["Curve points"]
    assert (
        curves.editorWidgetSetup(curves.fields().indexFromName("ref_id")).type()
        == "ValueRelation"
    )
    run("load_model", model_input, project)
    assert len(project.mapLayers()) == len(layers)
    assert len(project.relationManager().relations()) == 3

    try:
        run("validate_model", model_input, project)
    except QgsProcessingException:
        pass
    else:
        raise AssertionError("An empty template passed model validation")

    add_feature(
        centroids, "POINT(500000 6000000)", {"id": "a", "subarea_id": "A", "fi": 0.2}
    )
    add_feature(
        basins,
        "POLYGON((499500 5999500,500500 5999500,500500 6000500,499500 6000500,499500 5999500))",
        {"id": "A"},
    )
    add_feature(
        confluences,
        "POINT(501000 6000000)",
        {"id": "out", "name": "O", "out": 1, "profile": "6.45"},
    )
    add_feature(
        reaches,
        "LINESTRING(500000 6000000,501000 6000000)",
        {
            "id": "r1",
            "up_id": "a",
            "down_id": "out",
            "length_km": 1,
            "t": 1,
            "s": 0,
            "shift": 0,
            "seq": 1,
        },
    )

    assert reaches.startEditing()
    feature = next(reaches.getFeatures())
    assert reaches.changeAttributeValue(
        feature.id(), reaches.fields().indexFromName("length_km"), 2
    )
    try:
        run("validate_model", model_input, project)
    except QgsProcessingException as error:
        assert "Save edits" in str(error), str(error)
    else:
        raise AssertionError("Model with unsaved edits passed validation")
    finally:
        reaches.rollBack()

    run("validate_model", model_input, project)
    assert run("Build RORB", {**model_input, "OUTPUT": str(output)}, project)[
        "OUTPUT"
    ] == str(output)
    catg = output.read_bytes()
    temporary = run(
        "Build RORB", {**model_input, "OUTPUT": "TEMPORARY_OUTPUT"}, project
    )["OUTPUT"]
    assert Path(temporary).suffix == ".catg" and Path(temporary).read_bytes() == catg
    for extra in (
        {"OUTPUT": str(output)},
        {"IN_REACH": reaches, "OUTPUT": str(output.with_name("mixed.catg"))},
        {"OUTPUT": str(output.with_suffix(".cat"))},
    ):
        try:
            run("Build RORB", {**model_input, **extra}, project)
        except QgsProcessingException:
            pass
        else:
            raise AssertionError(f"Unexpectedly accepted {extra}")
    assert output.read_bytes() == catg
    assert b"C END RORB_GE" in catg
    if profile_exports is not None:
        profile_exports.update(
            check_ge_profiles(
                project,
                source,
                model_input,
                output.parent,
                reaches,
                centroids,
                confluences,
                readback=readback,
            )
        )
    project_path = output.with_suffix(".qgz")
    assert project.write(str(project_path))
    project.clear()
    assert project.read(str(project_path))
    assert len(project.mapLayers()) == len(layers)
    assert len(project.relationManager().relations()) == 3
    assert all(
        relation.isValid()
        for relation in project.relationManager().relations().values()
    )
    project.clear()
    return catg


def set_attributes(layer, **updates):
    feature = next(layer.getFeatures())
    assert layer.startEditing()
    for name, value in updates.items():
        index = layer.fields().indexFromName(name)
        assert index >= 0 and layer.changeAttributeValue(feature.id(), index, value)
    assert layer.commitChanges(), layer.commitErrors()


def check_ge_profiles(
    project, source, inputs, root, reaches, centroids, confluences, *, readback
):
    from runoff_model.rorb_inputs import backend

    # Change persisted engineering data, then export through the same registry
    # and read it with the independently pinned PyRORB consumer.
    set_attributes(reaches, length_km=1.234)
    set_attributes(centroids, fi=0)
    exports = {}
    for profile, version, flags, background in (
        ("6.45", "6.45", "F", None),
        ("6.52/T F", "6.52", "F", None),
        ("6.52/T T", "6.52", "T", r"C:\Example\background.wmf"),
    ):
        set_attributes(centroids, raw_excess=1 if profile == "6.52/T F" else None)
        set_attributes(confluences, profile=profile, background=background)
        output = root / f"profile-{version}-{flags}.catg"
        run("validate_model", inputs, project)
        run("Build RORB", inputs | {"OUTPUT": str(output)}, project)
        data = output.read_bytes()
        # Pin the positions and wording so a matching bug in the library and
        # plugin comparison cannot hide a regression in these native records.
        assert data.splitlines()[:19] == [
            line.encode("ascii")
            for line in (
                "QGIS catchment",
                f"C RORB_GE {version}",
                (
                    "C WARNING - DO NOT EDIT THIS FILE OUTSIDE RORB TO ENSURE BOTH "
                    "GRAPHICAL AND CATCHMENT DATA ARE COMPATIBLE WITH EACH OTHER"
                ),
                (
                    "C THIS FILE CANNOT BE OPENED IN EARLIER VERSIONS OF RORB GE - "
                    f"CURRENT VERSION IS v{version}"
                ),
                "C",
                "C QGIS catchment",
                "C",
                "C #FILE COMMENTS",
                "C   0",
                "C",
                "C #SUB-AREA AREA COMMENTS",
                "C   0",
                "C",
                "C #IMPERVIOUS FRACTION COMMENTS",
                "C   0",
                "C",
                "C #BACKGROUND IMAGE",
                f"C  T  {flags}" + (f" {background}" if background else ""),
                "C",
            )
        ], profile
        assert data == backend().read_model(source).render().encode("ascii"), profile
        if readback:
            from pyrorb._codec.catg import parse_catg

            document = parse_catg(data)
            assert document.dialect == (
                "rorb_ge_645" if version == "6.45" else "rorb_ge_652"
            )
            assert [reach.length_km for reach in document.model.reaches] == [
                Decimal("1.234")
            ]
            assert [step.code for step in document.model.controls] == [1, 7]
            assert bool(document.model.raw_excess_subarea_ids) == (
                profile == "6.52/T F"
            )
        exports[profile] = sha256(data).hexdigest()

    set_attributes(reaches, length_km=1)
    set_attributes(centroids, fi=0.2, raw_excess=None)
    set_attributes(confluences, profile="6.45", background=None)
    restored = run("Build RORB", inputs | {"OUTPUT": "TEMPORARY_OUTPUT"}, project)[
        "OUTPUT"
    ]
    assert Path(restored).read_bytes() == (root / "combined.catg").read_bytes()
    return exports


def compare_legacy_routing(legacy_bytes, processing_bytes):
    from pyrorb._codec.catg import parse_catg

    legacy = parse_catg(legacy_bytes).model
    processing = parse_catg(processing_bytes).model
    assert (legacy.title, processing.title) == ("REACH", "QGIS catchment")
    assert [(x.identifier, x.label) for x in legacy.print_locations] == [
        ("print_1", "")
    ]
    assert [(x.identifier, x.label) for x in processing.print_locations] == [
        ("print_1", "c1")
    ]
    assert (
        replace(processing, title=legacy.title, print_locations=legacy.print_locations)
        == legacy
    )


def check_legacy(project, fixtures, output_directory, *, baseline=False):
    output_directory.mkdir()
    options = {
        "IN_REACH": str(fixtures / "reaches.shp"),
        "IN_BASIN": str(fixtures / "basins.shp"),
        "IN_CENTROID": str(fixtures / "centroids.shp"),
        "IN_CONFLUENCE": str(fixtures / "confluences.shp"),
    }
    for name, filename in (
        ("Build RORB", "legacy-rorb.cat"),
        ("Build URBS", "legacy.vec"),
    ):
        output = str(output_directory / filename)
        assert run(name, {**options, "OUTPUT": output}, project)["OUTPUT"] == output
    for filename in ("legacy-rorb.cat", "legacy.vec", "legacy.cat"):
        assert (output_directory / filename).stat().st_size > 0

    if baseline:
        return

    from pyromb import RORB, Builder, Catchment, Traveller

    from runoff_model.custom_types.qvector_layer import QVectorLayer

    default_path = Path(
        run("Build RORB", {**options, "OUTPUT": "TEMPORARY_OUTPUT"}, project)["OUTPUT"]
    )
    assert default_path.suffix == ".catg"
    default_bytes = default_path.read_bytes()
    assert (output_directory / "legacy-rorb.cat").read_bytes() == default_bytes

    vectors = {
        key: QVectorLayer(QgsVectorLayer(path, key, "ogr"))
        for key, path in options.items()
    }
    builder = Builder()
    catchment = Catchment(
        builder.confluence(vectors["IN_CONFLUENCE"]),
        builder.basin(vectors["IN_CENTROID"], vectors["IN_BASIN"]),
        builder.reach(vectors["IN_REACH"]),
    )
    catchment.connect()
    direct_bytes = Traveller(catchment).getVector(RORB()).encode("ascii")
    compare_legacy_routing(direct_bytes, default_bytes)

    # Byte hashes from the original Qt 5 plugin at 6d18b7419c4b6b3b28b398ac64840ef14fb9932c.
    for filename, expected in (
        (
            "legacy.vec",
            "ffeee489dd2f661247c125a4ef2ff34c5a28d0b6a2108d22eb9362a8c553b013",
        ),
        (
            "legacy.cat",
            "947e392b98819b9a4aa018e72386b78dfff9afc1310ee3ee1ef9879d58b80b51",
        ),
    ):
        assert (
            sha256((output_directory / filename).read_bytes()).hexdigest() == expected
        ), filename


def check_advanced(project, pyromb_root, root):
    from osgeo import ogr
    from pyromb.core.gis.geopackage import read_model

    build_example = runpy.run_path(str(pyromb_root / "examples" / "gis_hydraulics.py"))[
        "build_example"
    ]
    for example, expected_codes in (
        ("storage", [1, 6, 5, 7]),
        ("diversion", [1, 19, 5, 7, 3, 19, 5, 7, 4, 5, 7]),
    ):
        split = root / example
        grouped = root / f"{example}-grouped"
        grouped.mkdir()
        build_example(split, example)
        model = read_model(split)
        from check_sources import compare_advanced

        compare_advanced(run, project, split, model.render().encode("ascii"))
        assert [operation.code for operation in model.operations] == expected_codes
        groups = {
            "catchment": ("basins", "centroids"),
            "network": ("confluences", "reaches"),
            "hydraulics": ("controls", "structures", "curves"),
        }
        for filename, tables in groups.items():
            target = ogr.GetDriverByName("GPKG").CreateDataSource(
                str(grouped / f"{filename}.gpkg")
            )
            for table in tables:
                source = ogr.Open(str(split / f"{table}.gpkg"))
                assert target.CopyLayer(source.GetLayerByName(table), table) is not None
            target = None
        for layout in (split, grouped):
            options = {"MODEL": str(layout)}
            run("load_model", options, project)
            assert len(project.mapLayers()) == 7
            assert len(project.relationManager().relations()) == 3
            assert all(
                relation.isValid()
                for relation in project.relationManager().relations().values()
            )
            run("validate_model", options, project)
            output = root / f"{layout.name}.catg"
            assert run("Build RORB", {**options, "OUTPUT": str(output)}, project)[
                "OUTPUT"
            ] == str(output)
            assert output.read_bytes() == model.render().encode("ascii")
            project.clear()

        from check_sources import refused

        duplicate = grouped / "duplicate-network.gpkg"
        copyfile(grouped / "network.gpkg", duplicate)
        failed = root / f"{example}-duplicate.catg"
        parameters = {"MODEL": str(grouped), "OUTPUT": str(failed)}
        try:
            refused(
                run, project, parameters, expected="Duplicate model layer confluences"
            )
            assert not failed.exists()
        finally:
            duplicate.unlink()
        run("Build RORB", parameters, project)
        assert failed.read_bytes() == model.render().encode("ascii")


def main():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    # Clear project layers and unload the plugin explicitly below. The QGIS
    # test helper's additional exitQgis() call at atexit can crash teardown
    # after OGR-backed Processing sources have been exercised.
    start_app(cleanup=False)
    baseline_worker = len(sys.argv) == 4 and sys.argv[1] == "--legacy-baseline"
    plugin_root = (
        Path(sys.argv[2])
        if baseline_worker
        else Path(os.environ.get("RUNOFF_MODEL_PLUGIN", ROOT))
    )
    sys.path[:0] = [
        str(plugin_root),
        str(Path(QgsApplication.pkgDataPath()) / "python" / "plugins"),
    ]
    from processing.core.Processing import Processing
    from qgis.PyQt.QtCore import QT_VERSION_STR

    print(f"QGIS {Qgis.QGIS_VERSION}, Qt {QT_VERSION_STR}", flush=True)
    if "MAJOR" in os.environ:
        major = int(os.environ["MAJOR"])
        assert Qgis.QGIS_VERSION_INT // 10000 == major
        assert int(QT_VERSION_STR.split(".")[0]) == (6 if major == 4 else 5)
    isolated_install = sys.argv[1:2] == ["--bundled"]
    installed_upgrade = sys.argv[1:2] == ["--installed"]
    receipt = Path(sys.argv[2]) if len(sys.argv) == 3 else None
    if isolated_install:
        assert importlib.util.find_spec("pyromb") is None, "Global PyRomb on test path"
    from runoff_model import classFactory

    Processing.initialize()
    plugin = classFactory(None)
    plugin.initGui()
    project = QgsProject.instance()
    pyromb_root = Path(os.environ.get("PYROMB_ROOT", ROOT.parent / "pyromb"))
    fixtures = pyromb_root / "tests" / "data"
    try:
        if baseline_worker:
            check_legacy(project, fixtures, Path(sys.argv[3]), baseline=True)
            return
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            current = root / "current"
            if isolated_install or installed_upgrade:
                check_legacy(project, fixtures, current, baseline=True)
                profiles = {}
                check_model(
                    project,
                    root / "combined.gpkg",
                    False,
                    root / "combined.catg",
                    profile_exports=profiles,
                )
                if receipt is not None:
                    products = {
                        path.name: sha256(path.read_bytes()).hexdigest()
                        for path in sorted(current.iterdir())
                    }
                    products["combined.catg"] = sha256(
                        (root / "combined.catg").read_bytes()
                    ).hexdigest()
                    receipt.write_text(
                        json.dumps(
                            {"profiles": profiles, "exports": products}, sort_keys=True
                        ),
                        encoding="utf-8",
                    )
                from runoff_model._pyromb import pyromb as module

                if installed_upgrade:
                    assert module is sys.modules["pyromb"]
                    assert (
                        Path(module.__file__).resolve().parent == Path.cwd() / "pyromb"
                    )
                    print(
                        f"Installed upgrade RORB and URBS passed using {module.__file__}"
                    )
                    return
                expected = plugin_root / "runoff_model" / "_vendor" / "pyromb"
                assert Path(module.__file__).resolve().parent == expected.resolve()
                assert "pyromb" not in sys.modules
                assert importlib.util.find_spec("pyromb") is None
                print(f"Standalone RORB and URBS passed using {module.__file__}")
                return
            check_legacy(project, fixtures, current)
            from check_sources import check_sources, check_topology

            check_sources(run, project, fixtures, root)
            check_topology(run, project, root)
            if original := os.environ.get("RUNOFF_MODEL_ORIGINAL"):
                baseline = root / "original"
                subprocess.run(
                    [
                        sys.executable,
                        str(Path(__file__).resolve()),
                        "--legacy-baseline",
                        original,
                        str(baseline),
                    ],
                    check=True,
                )
                compare_legacy_routing(
                    (baseline / "legacy-rorb.cat").read_bytes(),
                    (current / "legacy-rorb.cat").read_bytes(),
                )
                for actual in (current / "legacy.vec", current / "legacy.cat"):
                    assert (
                        actual.read_bytes() == (baseline / actual.name).read_bytes()
                    ), actual.name
            combined = check_model(
                project,
                root / "combined.gpkg",
                False,
                root / "combined.catg",
                profile_exports={},
                readback=True,
            )
            isolated = QgsProject()
            split = check_model(isolated, root / "split", True, root / "split.catg")
            assert not project.mapLayers()
            assert split == combined
            check_advanced(project, pyromb_root, root)
    finally:
        project.clear()
        plugin.unload()
    print(f"Runoff Model Processing smoke passed in QGIS {Qgis.QGIS_VERSION}")
    if original:
        print("Legacy RORB routing data and URBS file bytes match upstream")


if __name__ == "__main__":
    main()
