"""Adapt QGIS processing sources to PyRomb's catchment authoring inputs."""

from importlib import import_module
from pathlib import Path

from qgis.core import (
    Qgis,
    QgsFeatureRequest,
    QgsProcessingException,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterFile,
    QgsProviderRegistry,
    QgsVariantUtils,
    QgsVectorLayer,
    QgsWkbTypes,
)

from ._pyromb import pyromb

SPATIAL = {
    "reaches": (
        "IN_REACH",
        "Reach",
        Qgis.ProcessingSourceType.VectorLine,
        Qgis.WkbType.LineString,
    ),
    "basins": (
        "IN_BASIN",
        "Basin",
        Qgis.ProcessingSourceType.VectorPolygon,
        Qgis.WkbType.Polygon,
    ),
    "centroids": (
        "IN_CENTROID",
        "Centroid",
        Qgis.ProcessingSourceType.VectorPoint,
        Qgis.WkbType.Point,
    ),
    "confluences": (
        "IN_CONFLUENCE",
        "Confluence",
        Qgis.ProcessingSourceType.VectorPoint,
        Qgis.WkbType.Point,
    ),
}
TABLES = {
    "controls": ("IN_CONTROLS", "Controls"),
    "structures": ("IN_STRUCTURES", "Structures"),
    "curves": ("IN_CURVES", "Curve points"),
}
ASSET_DIRECTORY = "ASSET_DIRECTORY"

_LEGACY_FIELDS = {
    "reaches": {"id", "s", "t"},
    "basins": {"id"},
    "centroids": {"id", "fi"},
    "confluences": {"id", "out"},
}


def backend():
    try:
        geopackage = import_module(".core.gis.geopackage", pyromb.__name__)
    except ImportError as error:
        raise QgsProcessingException(
            f"Could not load the PyRomb GeoPackage backend. Check the QGIS Python dependencies. {error}"
        ) from error
    if not all(
        hasattr(geopackage, attr) for attr in ("read_layers", "LayerData", "read_model")
    ):
        raise QgsProcessingException(
            "The PyRomb GeoPackage backend must support read_layers."
        )
    return geopackage


def is_supplied(parameters, key):
    value = parameters.get(key)
    return not QgsVariantUtils.isNull(value) and value != ""


def add_model_parameters(algorithm):
    algorithm.addParameter(
        QgsProcessingParameterFile(
            "GPKG", "Combined model GeoPackage", extension="gpkg", optional=True
        )
    )
    algorithm.addParameter(
        QgsProcessingParameterFile(
            "MODEL",
            "Split model folder",
            behavior=Qgis.ProcessingFileParameterBehavior.Folder,
            optional=True,
        )
    )


def add_authoring_parameters(algorithm):
    for key, label, source_type, _ in SPATIAL.values():
        algorithm.addParameter(
            QgsProcessingParameterFeatureSource(
                key, label, [source_type], optional=True
            )
        )
    for key, label in TABLES.values():
        algorithm.addParameter(
            QgsProcessingParameterFeatureSource(
                key, label, [Qgis.ProcessingSourceType.Vector], optional=True
            )
        )
    algorithm.addParameter(
        QgsProcessingParameterFile(
            ASSET_DIRECTORY,
            "Prescribed STM asset directory",
            behavior=Qgis.ProcessingFileParameterBehavior.Folder,
            optional=True,
        )
    )
    add_model_parameters(algorithm)


def model_path(algorithm, parameters, context, *, required=True):
    gpkg = algorithm.parameterAsFile(parameters, "GPKG", context)
    folder = algorithm.parameterAsFile(parameters, "MODEL", context)
    if gpkg and folder:
        raise QgsProcessingException(
            "Choose either a combined model GeoPackage or a split model folder."
        )
    if not (gpkg or folder):
        if required:
            raise QgsProcessingException(
                "Choose a combined model GeoPackage or a split model folder."
            )
        return None
    path = Path(gpkg or folder).resolve()
    if gpkg and not path.is_file():
        raise QgsProcessingException(f"Combined model GeoPackage is not a file: {path}")
    if folder and not path.is_dir():
        raise QgsProcessingException(f"Split model folder is not a directory: {path}")
    return path


def require_saved_layers(path, context):
    project = context.project()
    if project is None:
        return
    from .project_setup import layer_sources

    sources = set(layer_sources(path).values())
    for layer in project.mapLayers().values():
        if (
            not isinstance(layer, QgsVectorLayer)
            or not layer.isModified()
            or layer.providerType() != "ogr"
        ):
            continue
        uri = QgsProviderRegistry.instance().decodeUri("ogr", layer.source())
        source = uri.get("path")
        if source and Path(source).resolve() in sources:
            raise QgsProcessingException(
                f"Save edits to {layer.name()} before preparing the model."
            )


def _coordinates(feature, expected, where):
    shape = feature.geometry()
    if shape.isEmpty():
        raise QgsProcessingException(f"{where}: missing geometry.")
    if shape.wkbType() == QgsWkbTypes.multiType(expected) and (
        len(shape.asGeometryCollection()) != 1 or not shape.convertToSingleType()
    ):
        raise QgsProcessingException(f"{where}: multipart geometry is unsupported.")
    if shape.wkbType() != expected:
        raise QgsProcessingException(
            f"{where}: expected single-part {expected.name} XY geometry."
        )
    if expected == Qgis.WkbType.Polygon and len(shape.asPolygon()) != 1:
        raise QgsProcessingException(f"{where}: polygon holes are unsupported.")
    if not shape.isGeosValid():
        raise QgsProcessingException(f"{where}: invalid geometry.")
    return [(vertex.x(), vertex.y()) for vertex in shape.vertices()]


def _layer_data(source, name, expected, geopackage, feedback):
    crs = ""
    if expected is None:
        if source.wkbType() != Qgis.WkbType.NoGeometry:
            raise QgsProcessingException(f"{name}: choose a nonspatial table.")
    else:
        crs = source.sourceCrs().toWkt()
    fields = tuple(field.name() for field in source.fields())
    rows = []
    xy = []
    # Inspect invalid features explicitly, regardless of the Processing context's
    # skip/abort-on-invalid setting.
    features = source.getFeatures(
        QgsFeatureRequest(), Qgis.ProcessingFeatureSourceFlag.SkipGeometryValidityChecks
    )
    for feature in features:
        if feedback.isCanceled():
            raise QgsProcessingException("Model preparation cancelled.")
        rows.append(
            {
                key: value
                for key, value in zip(fields, feature.attributes())
                if not QgsVariantUtils.isNull(value)
            }
        )
        if expected is not None:
            xy.append(_coordinates(feature, expected, f"{name} feature {feature.id()}"))
    return geopackage.LayerData(rows=rows, xy=xy, crs=crs)


def read_authoring_model(algorithm, parameters, context, feedback, *, capture=None):
    geopackage = backend()
    path = model_path(algorithm, parameters, context, required=False)
    layer_keys = [item[0] for item in (*SPATIAL.values(), *TABLES.values())]
    directory_setting = algorithm.parameterAsFile(parameters, ASSET_DIRECTORY, context)
    if path is not None:
        if directory_setting or any(is_supplied(parameters, key) for key in layer_keys):
            raise QgsProcessingException(
                "Choose either a GeoPackage model or individual layer and table inputs."
            )
        require_saved_layers(path, context)
        if capture is None:
            return geopackage.read_model(path)
        capture.update(geopackage.load_layers(path))
        return geopackage.read_layers(
            capture, directory=path if path.is_dir() else path.parent
        )

    if not all(is_supplied(parameters, item[0]) for item in SPATIAL.values()):
        raise QgsProcessingException(
            "Provide all four individual layers or a GeoPackage model."
        )
    directory = Path(directory_setting).resolve() if directory_setting else None
    if directory is not None and not directory.is_dir():
        raise QgsProcessingException(
            f"Prescribed STM asset directory does not exist: {directory}"
        )

    layers = {}
    legacy_schema = True
    for name, definition in (SPATIAL | TABLES).items():
        key = definition[0]
        if not is_supplied(parameters, key):
            continue
        source = algorithm.parameterAsSource(parameters, key, context)
        if source is None:
            raise QgsProcessingException(f"Cannot open the {name} source.")
        expected = SPATIAL[name][3] if name in SPATIAL else None
        layers[name] = _layer_data(source, name, expected, geopackage, feedback)
        model_fields = set(source.fields().names()) & geopackage.FIELDS[name].keys()
        legacy_schema &= name in SPATIAL and model_fields <= _LEGACY_FIELDS[name]

    if capture is not None:
        capture.update(layers)
    legacy_slopes = legacy_schema and any(
        row.get("t") == 1 and row.get("s") not in (None, 0)
        for row in layers["reaches"].rows
    )
    if legacy_slopes:
        feedback.pushWarning(
            "Legacy natural reaches have nonzero s values. RORB uses the natural reach type "
            "without a slope parameter."
        )
    return geopackage.read_layers(
        layers, directory=directory, legacy_natural_slopes=legacy_slopes
    )
