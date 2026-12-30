"""Provider parity and adverse cases using the installed Processing algorithms."""

import runpy
from pathlib import Path

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsFeatureRequest,
    QgsGeometry,
    QgsProcessingException,
    QgsProcessingFeatureSourceDefinition,
    QgsProcessingOutputLayerDefinition,
    QgsVectorFileWriter,
    QgsVectorLayer,
)

ROLES = {
    "reaches": "IN_REACH",
    "basins": "IN_BASIN",
    "centroids": "IN_CENTROID",
    "confluences": "IN_CONFLUENCE",
    "controls": "IN_CONTROLS",
    "structures": "IN_STRUCTURES",
    "curves": "IN_CURVES",
}


def refused(run, project, options, name="Build RORB", *, expected=None):
    try:
        run(name, options, project)
    except QgsProcessingException as error:
        if expected is not None:
            assert expected in str(error), (expected, str(error))
        return
    raise AssertionError(f"{name} unexpectedly accepted {options}")


def memory(project, sources):
    result = {}
    for key, source in sources.items():
        layer = QgsVectorLayer(source, key, "ogr")
        assert layer.isValid()
        copy = layer.materialize(QgsFeatureRequest())
        assert copy.isValid()
        project.addMapLayer(copy)
        result[key] = copy
    return result


def temporary(run, project, layers):
    result = run("Build RORB", {**layers, "OUTPUT": "TEMPORARY_OUTPUT"}, project)
    path = Path(result["OUTPUT"])
    assert path.suffix == ".catg"
    return path.read_bytes()


def compare_advanced(run, project, split, expected):
    paths = {key: str(split / f"{table}.gpkg") for table, key in ROLES.items()}
    layers = memory(project, paths)
    run("load_model", layers, project)
    assert len(project.relationManager().relations()) == 3
    run("validate_model", layers, project)
    assert temporary(run, project, layers) == expected
    assert temporary(run, project, paths) == expected
    mixed = {**paths, "IN_REACH": layers["IN_REACH"], "IN_CURVES": layers["IN_CURVES"]}
    assert temporary(run, project, mixed) == expected
    project.clear()


def check_sources(run, project, fixtures, root):
    from osgeo import ogr

    build = QgsApplication.processingRegistry().algorithmById("runoff_model:Build RORB")
    assert build.parameterDefinition("OUTPUT").defaultFileExtension() == "catg"
    path = root / "source.gpkg"
    runpy.run_path(str(fixtures.parents[1] / "examples/gis_legacy.py"))["export"](path)
    ds = ogr.Open(str(path), 1)
    for name, field, value in [
        ("centroids", "area_km2", 0.025),
        ("reaches", "length_km", 0.333),
    ]:
        layer = ds.GetLayerByName(name)
        feature = layer.GetNextFeature()
        feature.SetField(field, value)
        assert layer.SetFeature(feature) == 0
    feature = layer = ds = None
    sources = {
        key: f"{path}|layername={table}"
        for table, key in ROLES.items()
        if table in ("centroids", "basins", "confluences", "reaches")
    }
    expected = temporary(run, project, {"GPKG": str(path)})
    assert b"0.025" in expected and b"0.333" in expected
    assert temporary(run, project, sources) == expected
    layers = memory(project, sources)
    run("validate_model", layers, project)
    assert temporary(run, project, layers) == expected
    assert (
        temporary(run, project, {**layers, "IN_REACH": sources["IN_REACH"]}) == expected
    )
    wrapped = QgsProcessingOutputLayerDefinition("TEMPORARY_OUTPUT")
    out = run("Build RORB", {"GPKG": str(path), "OUTPUT": wrapped}, project)["OUTPUT"]
    assert Path(out).suffix == ".catg" and Path(out).read_bytes() == expected
    saved = path.read_bytes()
    refused(run, project, {**sources, "OUTPUT": str(path)})
    assert path.read_bytes() == saved
    existing = root / "existing.catg"
    existing.write_bytes(b"protected")
    refused(run, project, {**layers, "OUTPUT": str(existing)})
    assert existing.read_bytes() == b"protected"
    existing.with_suffix(".cat").write_bytes(b"RORB")
    refused(
        run,
        project,
        {**layers, "OUTPUT": str(existing.with_suffix(".vec"))},
        "Build URBS",
    )
    assert existing.with_suffix(".cat").read_bytes() == b"RORB"
    assert not existing.with_suffix(".vec").exists()
    target = root / "invalid.catg"
    negative = {**layers, "OUTPUT": str(target)}
    points = layers["IN_CENTROID"]
    selected = QgsProcessingFeatureSourceDefinition(points.id(), True)
    refused(run, project, {**negative, "IN_CENTROID": selected})
    points.selectAll()
    assert temporary(run, project, {**layers, "IN_CENTROID": selected}) == expected
    points.removeSelection()
    assert points.startEditing()
    assert points.changeAttributeValue(
        next(points.getFeatures()).id(), points.fields().indexFromName("fi"), 0.85
    )
    assert b"0.85" in temporary(run, project, layers)
    assert points.rollBack()
    original = points.crs()
    points.setCrs(QgsCoordinateReferenceSystem("EPSG:4326"))
    refused(run, project, negative)
    for layer in layers.values():
        layer.setCrs(QgsCoordinateReferenceSystem("EPSG:2277"))
    refused(run, project, negative)
    for layer in layers.values():
        layer.setCrs(original)
    reaches = layers["IN_REACH"]
    assert reaches.startEditing()
    disconnected = QgsGeometry.fromWkt(
        "MULTILINESTRING ((50 50,60 55),(140 95,150 100))"
    )
    assert reaches.changeGeometry(next(reaches.getFeatures()).id(), disconnected)
    try:
        refused(run, project, negative, expected="multipart geometry is unsupported")
    finally:
        assert reaches.rollBack()
    basins = layers["IN_BASIN"]
    assert basins.startEditing()
    ring = QgsGeometry.fromWkt(
        "POLYGON ((0 0,100 0,100 100,0 100,0 0),(5 5,5 10,10 10,10 5,5 5))"
    )
    assert basins.changeGeometry(next(basins.getFeatures()).id(), ring)
    try:
        refused(run, project, negative, expected="polygon holes are unsupported")
    finally:
        assert basins.rollBack()
    with_geometry = (
        ("POLYGON((0 0,100 100,0 100,100 0,0 0))", "invalid geometry"),
        ("POLYGON EMPTY", "missing geometry"),
    )
    for wkt, message in with_geometry:
        assert basins.startEditing()
        try:
            assert basins.changeGeometry(
                next(basins.getFeatures()).id(), QgsGeometry.fromWkt(wkt)
            )
            refused(run, project, negative, expected=message)
            assert not target.exists()
        finally:
            assert basins.rollBack()
    assert temporary(run, project, layers) == expected
    assert not target.exists()
    project.clear()


def check_topology(run, project, root):
    from check_processing import add_feature
    from check_spatial import model_layers

    layers = model_layers(project)
    reaches = layers["IN_REACH"]
    confluences = layers["IN_CONFLUENCE"]
    node = next(confluences.getFeatures())
    edge = next(reaches.getFeatures())
    output = root / "topology.catg"
    parameters = {**layers, "OUTPUT": str(output)}
    baseline = temporary(run, project, layers)

    # DBF's ten-character field limit still admits explicit node IDs and length.
    short_fields = root / "short-reaches.shp"
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "ESRI Shapefile"
    written = QgsVectorFileWriter.writeAsVectorFormatV3(
        reaches, str(short_fields), project.transformContext(), options
    )
    assert written[0] == QgsVectorFileWriter.WriterError.NoError, written
    vector = QgsVectorLayer(str(short_fields), "Shapefile reaches", "ogr")
    assert vector.isValid()
    assert {"up_id", "down_id", "length_km"} <= set(vector.fields().names())
    assert temporary(run, project, {**layers, "IN_REACH": vector}) == baseline

    for layer, feature, field, value, expected in (
        (confluences, node, "id", "a", "Duplicate node a"),
        (confluences, node, "out", 0, "set out=1 on exactly one outlet"),
        (reaches, edge, "up_id", "missing", "unknown endpoint ID 'missing'"),
        (reaches, edge, "up_id", "out", "upstream and downstream IDs must differ"),
    ):
        assert layer.startEditing()
        try:
            assert layer.changeAttributeValue(
                feature.id(), layer.fields().indexFromName(field), value
            )
            refused(run, project, parameters, expected=expected)
            assert not output.exists()
        finally:
            assert layer.rollBack()

    for wkt, values, expected in (
        ("POINT(501000 6001000)", {"id": "b", "out": 1}, "exactly one outlet"),
        (
            "POINT(501000 6001000)",
            {"id": "b", "out": 0},
            "Nodes disconnected from outlet",
        ),
        ("POINT(501000.005 6000000)", {"id": "b", "out": 0}, "endpoint matches"),
    ):
        assert confluences.startEditing()
        try:
            extra = QgsFeature(confluences.fields())
            extra.setGeometry(QgsGeometry.fromWkt(wkt))
            for key, value in values.items():
                extra[key] = value
            assert confluences.addFeature(extra)
            refused(run, project, parameters, expected=expected)
            assert not output.exists()
        finally:
            assert confluences.rollBack()

    assert reaches.startEditing()
    try:
        assert reaches.addFeature(QgsFeature(edge))
        refused(run, project, parameters, expected="reaches: duplicate id")
        assert not output.exists()
    finally:
        assert reaches.rollBack()

    run("Build RORB", parameters, project)
    assert output.read_bytes() == baseline

    # Construct a closed inferred loop with non-collinear edges and an outlet.
    add_feature(confluences, "POINT(501000 6001000)", {"id": "b", "out": 0})
    loop = QgsVectorLayer(
        "LineString?crs=epsg:28355&field=id:string&field=t:integer&field=s:double",
        "Inferred drainage",
        "memory",
    )
    assert loop.isValid()
    project.addMapLayer(loop)
    for identifier, geometry in (
        ("r1", "LINESTRING(500000 6000000,501000 6000000)"),
        ("r2", "LINESTRING(500000 6000000,501000 6001000)"),
        ("r3", "LINESTRING(501000 6001000,501000 6000000)"),
    ):
        add_feature(loop, geometry, {"id": identifier, "t": 1, "s": 0})
    failed = root / "cycle.catg"
    refused(
        run,
        project,
        {**parameters, "IN_REACH": loop, "OUTPUT": str(failed)},
        expected="cycle or parallel reaches",
    )
    assert not failed.exists()
    project.clear()
