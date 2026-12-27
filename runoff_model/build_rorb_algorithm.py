# -*- coding: utf-8 -*-

"""
/***************************************************************************
 *                                                                         *
 *   This program is free software; you can redistribute it and/or modify  *
 *   it under the terms of the GNU General Public License as published by  *
 *   the Free Software Foundation; either version 2 of the License, or     *
 *   (at your option) any later version.                                   *
 *                                                                         *
 ***************************************************************************/
"""

__author__ = 'Tom Norman'
__date__ = '2023-06-15'
__copyright__ = '(C) 2025 by Tom Norman'

# This will get replaced with a git SHA1 when you do a git archive

__revision__ = '$Format:%H$'

from pathlib import Path

from qgis.PyQt.QtCore import QCoreApplication
import qgis.core as core
from qgis.core import (NULL,
                       QgsProcessing,
                       QgsProcessingException,
                       QgsProcessingAlgorithm,
                       QgsProcessingParameterFeatureSource,
                       QgsProcessingParameterFileDestination)
import pyromb
from .custom_types.qvector_layer import QVectorLayer

# Load the extended tools only on installations that provide their form APIs.
HAS_GPKG = all(hasattr(core, name) for name in (
    "QgsRelationContext", "QgsValueMapFieldFormatter", "QgsAttributeEditorRelation",
    "QgsProcessingParameterFolderDestination", "QgsProviderRegistry",
)) and hasattr(QgsProcessingAlgorithm, "FlagNoThreading")
if HAS_GPKG:
    from .geopackage_tools import add_model_parameters, backend, model_path, require_saved_layers


class BuildRorbAlgorithm(QgsProcessingAlgorithm):
    """
    Build a RORB control vector from a GIS representation. 

    Use Pyromb to build a legacy control vector or a graphical CATG.
    """

    # Constants used to refer to parameters and outputs. They will be
    # used when calling the algorithm from another algorithm, or when
    # calling from the QGIS console.

    OUTPUT = 'OUTPUT'
    IN_REACH = 'IN_REACH'
    IN_BASIN = 'IN_BASIN'
    IN_CENTROID = 'IN_CENTROID'
    IN_CONFLUENCE = 'IN_CONFLUENCE'

    def initAlgorithm(self, config):
        # Input layer for the reaches
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.IN_REACH,
                self.tr('Reach'),
                [QgsProcessing.TypeVectorLine],
                optional=HAS_GPKG
            )
        )
        # Input layer for the basins
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.IN_BASIN,
                self.tr('Basin'),
                [QgsProcessing.TypeVectorPolygon],
                optional=HAS_GPKG
            )
        )
        # Input layer for the centroids
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.IN_CENTROID,
                self.tr('Centroid'),
                [QgsProcessing.TypeVectorPoint],
                optional=HAS_GPKG
            )
        )
        # Input layers for the confluences
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.IN_CONFLUENCE,
                self.tr('Confluence'),
                [QgsProcessing.TypeVectorPoint],
                optional=HAS_GPKG
            )
        )
        if HAS_GPKG:
            add_model_parameters(self)
        # Keep .cat as the default filter for the legacy workflow.
        self.addParameter(
            QgsProcessingParameterFileDestination(
                self.OUTPUT,
                self.tr('Control File'),
                "Control Vector (*.cat);;RORB Graphical (*.catg)" if HAS_GPKG else "Control Vector (*.cat)"
            )
        )

    def flags(self):
        if not HAS_GPKG:
            return super().flags()
        return super().flags() | QgsProcessingAlgorithm.FlagNoThreading

    def processAlgorithm(self, parameters, context, feedback):
        if not HAS_GPKG and (parameters.get("GPKG") or parameters.get("MODEL")):
            raise QgsProcessingException("This QGIS installation lacks GeoPackage form support.")
        model = model_path(self, parameters, context, required=False) if HAS_GPKG else None
        layer_params = (self.IN_REACH, self.IN_BASIN, self.IN_CENTROID, self.IN_CONFLUENCE)
        sink = self.parameterAsFileOutput(parameters, self.OUTPUT, context)

        if model is not None:
            if any(parameters.get(key) not in (None, "", NULL) for key in layer_params):
                raise QgsProcessingException("Clear the individual layer inputs when using a GeoPackage model.")
            if parameters.get(self.OUTPUT) == QgsProcessing.TEMPORARY_OUTPUT:
                sink = str(Path(sink).with_suffix(".catg"))
            if Path(sink).suffix.lower() != ".catg":
                raise QgsProcessingException("Choose a .catg output for a GeoPackage model.")
            try:
                require_saved_layers(model, context)
                backend().read_model(model).export(Path(sink))
            except QgsProcessingException:
                raise
            except Exception as error:
                raise QgsProcessingException(str(error)) from error
            return {self.OUTPUT: sink}

        sources = [self.parameterAsSource(parameters, key, context) for key in layer_params]
        if any(source is None for source in sources):
            raise QgsProcessingException("Provide all four individual layers or a GeoPackage model.")
        reaches, basins, centroids, confluences = sources

        ### Build Catchment Objects ###
        # Vector layers 
        reach_vector = QVectorLayer(reaches)
        basin_vector = QVectorLayer(basins)
        centroid_vector = QVectorLayer(centroids)
        confluence_vector = QVectorLayer(confluences)
        # Create the builder. 
        builder = pyromb.Builder()
        # Build each element as per the vector layer.
        tr = builder.reach(reach_vector)
        tc = builder.confluence(confluence_vector)
        tb = builder.basin(centroid_vector, basin_vector)
    
        ### Create the catchment ### 
        catchment = pyromb.Catchment(tc, tb, tr)
        catchment.connect()
        # Create the traveller and pass the catchment.
        traveller = pyromb.Traveller(catchment)

        # Update the progress bar
        feedback.setProgress(1)

        ### Write the file ###
        with open(sink, 'w') as f:
            f.write(traveller.getVector(pyromb.RORB()))

        # Return the results of the algorithm.
        return {self.OUTPUT: sink}

    def name(self):
        """
        Returns the algorithm name, used for identifying the algorithm. This
        string should be fixed for the algorithm, and must not be localised.
        The name should be unique within each provider. Names should contain
        lowercase alphanumeric characters only and no spaces or other
        formatting characters.
        """
        return 'Build RORB'

    def displayName(self):
        """
        Returns the translated algorithm name, which should be used for any
        user-visible display of the algorithm name.
        """
        return self.tr(self.name())

    def group(self):
        """
        Returns the name of the group this algorithm belongs to. This string
        should be localised.
        """
        return self.tr(self.groupId())

    def groupId(self):
        """
        Returns the unique ID of the group this algorithm belongs to. This
        string should be fixed for the algorithm, and must not be localised.
        The group id should be unique within each provider. Group id should
        contain lowercase alphanumeric characters only and no spaces or other
        formatting characters.
        """
        return ''

    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    def createInstance(self):
        return BuildRorbAlgorithm()

    def shortHelpString(self):
        if not HAS_GPKG:
            return self.tr("Build a RORB control vector from Reach, Basin, Centroid and Confluence layers.")
        return self.tr(
            "Build a legacy .cat file from the Reach, Basin, Centroid and Confluence layers, "
            "or clear those four inputs and choose a combined GeoPackage or split GeoPackage folder "
            "to export a graphical .catg file. Save GeoPackage layer edits before exporting."
        )
