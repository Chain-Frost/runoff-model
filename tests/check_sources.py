"""Provider parity and adverse cases using the installed Processing algorithms."""

import runpy
from pathlib import Path

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsFeatureRequest,
    QgsGeometry,
    QgsProcessingException,
    QgsProcessingFeatureSourceDefinition,
    QgsProcessingOutputLayerDefinition,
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


def refused(run, project, options, name="Build RORB"):
    try:
        run(name, options, project)
    except QgsProcessingException:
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
    refused(run, project, negative)
    assert reaches.rollBack()
    basins = layers["IN_BASIN"]
    assert basins.startEditing()
    ring = QgsGeometry.fromWkt(
        "POLYGON ((0 0,100 0,100 100,0 100,0 0),(5 5,5 10,10 10,10 5,5 5))"
    )
    assert basins.changeGeometry(next(basins.getFeatures()).id(), ring)
    refused(run, project, negative)
    assert basins.rollBack()
    assert not target.exists()
    project.clear()
