from pathlib import Path

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterCrs,
    QgsProcessingParameterFileDestination,
    QgsProcessingParameterFolderDestination,
    QgsProcessingParameterVectorLayer,
)

from ._pyromb import report_backend
from .rorb_inputs import (
    SPATIAL,
    TABLES,
    add_authoring_parameters,
    add_model_parameters,
    backend,
    is_supplied,
    model_path,
    read_authoring_model,
)


class Algorithm(QgsProcessingAlgorithm):
    def group(self):
        return "RORB catchments"

    def groupId(self):
        return "catchments"

    def createInstance(self):
        return type(self)()

    def processAlgorithm(self, parameters, context, feedback):
        report_backend(feedback)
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
        return (
            "Load model layers from a combined GeoPackage or split folder, or configure styles "
            "and forms on existing project layers. Enable Reset to reapply the model defaults."
        )

    def flags(self):
        return super().flags() | Qgis.ProcessingAlgorithmFlag.NoThreading

    def initAlgorithm(self, configuration=None):
        add_model_parameters(self)
        for key, label, source_type, _ in SPATIAL.values():
            self.addParameter(
                QgsProcessingParameterVectorLayer(
                    key, label, [source_type], optional=True
                )
            )
        for key, label in TABLES.values():
            self.addParameter(
                QgsProcessingParameterVectorLayer(
                    key, label, [Qgis.ProcessingSourceType.Vector], optional=True
                )
            )
        self.addParameter(
            QgsProcessingParameterBoolean(
                "RESET", "Reset model styles and forms", False
            )
        )

    def run_task(self, parameters, context, feedback):
        from .project_setup import configure_layers, load_layers

        project = context.project()
        if project is None:
            raise QgsProcessingException(
                "Open a QGIS project before loading model layers."
            )
        path = model_path(self, parameters, context, required=False)
        selected = {
            name: definition[0]
            for name, definition in (SPATIAL | TABLES).items()
            if is_supplied(parameters, definition[0])
        }
        reset = self.parameterAsBool(parameters, "RESET", context)
        if path is not None:
            if selected:
                raise QgsProcessingException(
                    "Choose either a GeoPackage model or existing project layers."
                )
            load_layers(project, path, reset=reset)
        else:
            if not selected:
                raise QgsProcessingException(
                    "Choose a GeoPackage model or existing project layers."
                )
            layers = {}
            for name, key in selected.items():
                layer = self.parameterAsVectorLayer(parameters, key, context)
                if layer is None or project.mapLayer(layer.id()) is None:
                    raise QgsProcessingException(
                        f"Choose an existing project layer for {name}."
                    )
                layers[name] = layer
            configure_layers(project, layers, reset=reset)
        return {}


class Validate(Algorithm):
    def name(self):
        return "validate_model"

    def displayName(self):
        return "Validate RORB model"

    def flags(self):
        return super().flags() | Qgis.ProcessingAlgorithmFlag.NoThreading

    def shortHelpString(self):
        return (
            "Validate the four vector layers and optional tables, or a saved GeoPackage "
            "model, through RORB CATG preparation."
        )

    def initAlgorithm(self, configuration=None):
        add_authoring_parameters(self)

    def run_task(self, parameters, context, feedback):
        read_authoring_model(self, parameters, context, feedback).prepare()
        feedback.pushInfo("RORB model passed CATG preparation.")
        return {}
