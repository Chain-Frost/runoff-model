from pathlib import Path

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterCrs,
    QgsProcessingParameterFile,
    QgsProcessingParameterFileDestination,
    QgsProcessingParameterFolderDestination,
    QgsProviderRegistry,
    QgsVectorLayer,
)

from .project_setup import layer_sources, load_layers


def backend():
    try:
        from pyromb.core.gis import geopackage
    except ImportError as error:
        raise QgsProcessingException(
            "Install the GeoPackage-capable pyromb and its dependencies in the Python environment used by QGIS. "
            f"{error}"
        ) from error
    return geopackage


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
            behavior=QgsProcessingParameterFile.Folder,
            optional=True,
        )
    )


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


class Algorithm(QgsProcessingAlgorithm):
    def group(self):
        return "GeoPackage catchments"

    def groupId(self):
        return "catchments"

    def createInstance(self):
        return type(self)()

    def processAlgorithm(self, parameters, context, feedback):
        try:
            return self.run_task(parameters, context, feedback)
        except QgsProcessingException:
            raise
        except Exception as error:
            raise QgsProcessingException(str(error)) from error


class Create(Algorithm):
    split = False

    def name(self):
        return "create_template"

    def displayName(self):
        return "Create model GeoPackage"

    def shortHelpString(self):
        return "Create an empty combined GeoPackage in a projected EPSG coordinate reference system."

    def initAlgorithm(self, configuration=None):
        self.addParameter(
            QgsProcessingParameterCrs(
                "CRS", "Projected EPSG CRS", QgsCoordinateReferenceSystem("EPSG:28355")
            )
        )
        self.addParameter(
            QgsProcessingParameterBoolean(
                "ADVANCED", "Include advanced model tables", False
            )
        )
        self.addParameter(self.output_parameter())

    def output_parameter(self):
        return QgsProcessingParameterFileDestination(
            "OUTPUT", "Model GeoPackage", "GeoPackage (*.gpkg)"
        )

    def run_task(self, parameters, context, feedback):
        crs = self.parameterAsCrs(parameters, "CRS", context)
        authority, _, code = crs.authid().partition(":")
        if authority != "EPSG" or not code.isdecimal() or crs.isGeographic():
            raise QgsProcessingException(
                "Choose a projected EPSG coordinate reference system."
            )
        path = Path(self.parameterAsFileOutput(parameters, "OUTPUT", context))
        if self.split and path.suffix.lower() == ".gpkg":
            raise QgsProcessingException(
                "Use a folder name without the .gpkg extension for a split model."
            )
        if not self.split and path.suffix.lower() != ".gpkg":
            raise QgsProcessingException(
                "Choose a combined model filename ending in .gpkg."
            )
        backend().create_template(
            path,
            int(code),
            advanced=self.parameterAsBool(parameters, "ADVANCED", context),
        )
        return {"OUTPUT": str(path)}


class CreateSplit(Create):
    split = True

    def name(self):
        return "create_split_template"

    def displayName(self):
        return "Create split model GeoPackage folder"

    def shortHelpString(self):
        return "Create an empty model folder with one GeoPackage per layer in a projected EPSG CRS."

    def output_parameter(self):
        return QgsProcessingParameterFolderDestination("OUTPUT", "Split model folder")


class Load(Algorithm):
    def name(self):
        return "load_model"

    def displayName(self):
        return "Load model layers and forms"

    def shortHelpString(self):
        return "Add the GeoPackage layers, styles and related records to the current project."

    def flags(self):
        return super().flags() | QgsProcessingAlgorithm.FlagNoThreading

    def initAlgorithm(self, configuration=None):
        add_model_parameters(self)

    def run_task(self, parameters, context, feedback):
        project = context.project()
        if project is None:
            raise QgsProcessingException(
                "Open a QGIS project before loading model layers."
            )
        load_layers(project, model_path(self, parameters, context))
        return {}


class Validate(Algorithm):
    def name(self):
        return "validate_model"

    def displayName(self):
        return "Validate model GeoPackage"

    def flags(self):
        return super().flags() | QgsProcessingAlgorithm.FlagNoThreading

    def shortHelpString(self):
        return "Validate the saved GeoPackage attributes and prepare the RORB catchment model."

    def initAlgorithm(self, configuration=None):
        add_model_parameters(self)

    def run_task(self, parameters, context, feedback):
        path = model_path(self, parameters, context)
        require_saved_layers(path, context)
        backend().read_model(path).prepare()
        feedback.pushInfo("GeoPackage model passed CATG preparation.")
        return {}
