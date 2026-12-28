import json
from pathlib import Path

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingOutputString,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterCrs,
    QgsProcessingParameterFileDestination,
    QgsProcessingParameterFolderDestination,
    QgsProcessingParameterVectorLayer,
    QgsRectangle,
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
        self.addOutput(QgsProcessingOutputString("SUMMARY", "Loaded model (JSON)"))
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
        before = set(project.mapLayers())
        if path is not None:
            if selected:
                raise QgsProcessingException(
                    "Choose either a GeoPackage model or existing project layers."
                )
            layers = load_layers(project, path, reset=reset)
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
        summary = loaded_summary(project, layers, before, reset)
        feedback.pushInfo(
            f"Configured {len(layers)} layers in {summary['project_crs']}."
        )
        return {"SUMMARY": json.dumps(summary, allow_nan=False)}


def loaded_summary(project, layers, before, reset):
    """Describe only the affected layers. Never expose connection strings."""
    ids = {layer.id() for layer in layers.values()}
    result = {}
    warnings = []
    total = QgsRectangle()
    for role, layer in layers.items():
        extent = None
        if layer.isSpatial() and layer.featureCount() != 0:
            try:
                transform = QgsCoordinateTransform(layer.crs(), project.crs(), project)
                if not transform.isValid():
                    raise ValueError("Unknown coordinate system")
                bounds = transform.transformBoundingBox(layer.extent())
                if not bounds.isFinite():
                    raise ValueError("Non-finite extent")
                total.combineExtentWith(bounds)
                extent = [
                    bounds.xMinimum(),
                    bounds.yMinimum(),
                    bounds.xMaximum(),
                    bounds.yMaximum(),
                ]
            except Exception as exc:
                warnings.append(f"Could not transform {role} extent: {exc}")
        result[role] = {
            "id": layer.id(),
            "name": layer.name(),
            "count": layer.featureCount(),
            "provider": layer.providerType(),
            "new": layer.id() not in before,
            "crs": layer.crs().authid(),
            "extent": extent,
            "modified": layer.isModified(),
        }
    relations = sorted(
        key
        for key, relation in project.relationManager().relations().items()
        if relation.referencingLayerId() in ids
        and relation.referencedLayerId() in ids
        and relation.isValid()
    )
    return {
        "schema": "runoff_model.load.v1",
        "layers": result,
        "relations": relations,
        "project_crs": project.crs().authid(),
        "reset": reset,
        "warnings": warnings,
        "extent": None
        if total.isNull()
        else [total.xMinimum(), total.yMinimum(), total.xMaximum(), total.yMaximum()],
    }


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
