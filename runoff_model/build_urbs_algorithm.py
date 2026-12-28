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

__author__ = 'Lindsay Millard'
__date__ = '2025-08-20'
__copyright__ = '(C) 2025 by Tom Norman'

# This will get replaced with a git SHA1 when you do a git archive

__revision__ = '$Format:%H$'

from pathlib import Path
import os

from qgis.PyQt.QtCore import QCoreApplication
from qgis.core import (
    Qgis,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterFileDestination,
)
from .publication import publish
from .custom_types.qvector_layer import QVectorLayer
import pyromb


class BuildUrbsAlgorithm(QgsProcessingAlgorithm):
    """
    This algorithm builds a URBS control vector file from input GIS layers.
    """

    # Constants used to refer to parameters and outputs. They will be
    # used when calling the algorithm from another algorithm, or when calling
    # from the QGIS console.

    IN_REACH = 'IN_REACH'
    IN_BASIN = 'IN_BASIN'
    IN_CENTROID = 'IN_CENTROID'
    IN_CONFLUENCE = 'IN_CONFLUENCE'
    OUTPUT = 'OUTPUT'

    def initAlgorithm(self, config):
        """
        Here we define the inputs and output of the algorithm, along
        with some other properties.
        """

        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.IN_REACH,
                self.tr('Reach layer'),
                [Qgis.ProcessingSourceType.VectorLine]
            )
        )

        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.IN_BASIN,
                self.tr('Basin layer'),
                [Qgis.ProcessingSourceType.VectorPolygon]
            )
        )

        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.IN_CENTROID,
                self.tr('Centroid layer'),
                [Qgis.ProcessingSourceType.VectorPoint]
            )
        )

        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.IN_CONFLUENCE,
                self.tr('Confluence layer'),
                [Qgis.ProcessingSourceType.VectorPoint]
            )
        )

        self.addParameter(
            QgsProcessingParameterFileDestination(
                self.OUTPUT,
                self.tr('URBS vector file (.vec)'),
                self.tr('URBS vector (*.vec)')
            )
        )

    def processAlgorithm(self, parameters, context, feedback):
        """
        Here is where the processing itself takes place.
        """

        reaches = self.parameterAsSource(parameters, self.IN_REACH, context)
        basins = self.parameterAsSource(parameters, self.IN_BASIN, context)
        centroids = self.parameterAsSource(parameters, self.IN_CENTROID, context)
        confluences = self.parameterAsSource(parameters, self.IN_CONFLUENCE, context)
        sink = self.parameterAsFileOutput(parameters, self.OUTPUT, context)

        reach_vector = QVectorLayer(reaches)
        basin_vector = QVectorLayer(basins)
        centroid_vector = QVectorLayer(centroids)
        confluence_vector = QVectorLayer(confluences)

        builder = pyromb.Builder()
        tr = builder.reach(reach_vector)
        tc = builder.confluence(confluence_vector)
        tb = builder.basin(centroid_vector, basin_vector)

        catchment = pyromb.Catchment(tc, tb, tr)
        catchment.connect()
        traveller = pyromb.Traveller(catchment)

        # Create URBS model with proper model name
        model_name = os.path.splitext(os.path.basename(sink))[0]
        urbs_model = pyromb.URBS(model_name)
        urbs_vector = traveller.getVector(urbs_model)

        # split to vector into .vec and .cat strings. 
        vec_content, cat_content = urbs_model.splitVector(urbs_vector)
        
        target = Path(sink)
        if target.suffix.lower() != ".vec":
            raise QgsProcessingException("Choose a .vec output for URBS.")
        cat_file = target.with_suffix(".cat")
        publish({
            target: vec_content.replace("\n", os.linesep).encode("utf-8"),
            cat_file: cat_content.replace("\n", os.linesep).encode("utf-8"),
        })

        feedback.pushInfo(f'Generated URBS files:')
        feedback.pushInfo(f'  Vector file: {sink}')
        feedback.pushInfo(f'  Catchment data file: {cat_file}')

        return {self.OUTPUT: sink}

    def name(self):
        return 'Build URBS'

    def displayName(self):
        return self.tr(self.name())

    def group(self):
         return self.tr(self.groupId())

    def groupId(self):
        return ''

    def shortHelpString(self):
        return self.tr("Build URBS model files from GIS layers representing catchment reaches, basins, centroids, and confluences.\n\n"
                       "Input layers:\n"
                       "- Reach layer: Line features representing stream reaches with length and slope attributes\n"
                       "- Basin layer: Polygon features representing catchment basins with area and imperviousness\n"
                       "- Centroid layer: Point features representing basin centroids\n"
                       "- Confluence layer: Point features representing stream confluences\n\n"
                       "The algorithm generates two files:\n"
                       "- .vec file: Contains URBS command sequence (RAIN, ADD RAIN, STORE, GET, etc.)\n"
                       "- .cat file: Contains subcatchment data in CSV format\n\n"
                       "Both files are required for URBS hydrological modeling.")

    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    def createInstance(self):
        return BuildUrbsAlgorithm()