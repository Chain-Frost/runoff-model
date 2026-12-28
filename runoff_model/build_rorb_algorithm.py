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

__author__ = "Tom Norman"
__date__ = "2023-06-15"
__copyright__ = "(C) 2025 by Tom Norman"

# This will get replaced with a git SHA1 when you do a git archive

__revision__ = "$Format:%H$"

from pathlib import Path

from qgis.core import (
    Qgis,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterFileDestination,
)
from qgis.PyQt.QtCore import QCoreApplication

from ._pyromb import report_backend
from .publication import publish
from .rorb_inputs import add_authoring_parameters, is_supplied, read_authoring_model


class BuildRorbAlgorithm(QgsProcessingAlgorithm):
    """
    Build a graphical RORB catchment from QGIS vector sources or a model package.
    """

    # Constants used to refer to parameters and outputs. They will be
    # used when calling the algorithm from another algorithm, or when
    # calling from the QGIS console.

    OUTPUT = "OUTPUT"
    IN_REACH = "IN_REACH"
    IN_BASIN = "IN_BASIN"
    IN_CENTROID = "IN_CENTROID"
    IN_CONFLUENCE = "IN_CONFLUENCE"

    def initAlgorithm(self, config=None):
        add_authoring_parameters(self)
        self.addParameter(
            QgsProcessingParameterFileDestination(
                self.OUTPUT,
                self.tr("Catchment file"),
                "RORB Graphical (*.catg);;RORB Graphical with legacy extension (*.cat)",
            )
        )

    def flags(self):
        return super().flags() | Qgis.ProcessingAlgorithmFlag.NoThreading

    def processAlgorithm(self, parameters, context, feedback):
        report_backend(feedback)
        destination = self.parameterAsFileOutput(parameters, self.OUTPUT, context)
        if not destination:
            raise QgsProcessingException("Choose an output file.")
        sink = Path(destination)
        if not sink.suffix:
            sink = sink.with_suffix(".catg")
        if sink.suffix.lower() not in (".catg", ".cat"):
            raise QgsProcessingException("Choose a .catg or .cat output file.")
        try:
            if sink.suffix.lower() == ".cat" and any(
                is_supplied(parameters, key) for key in ("GPKG", "MODEL")
            ):
                raise QgsProcessingException(
                    "Choose a .catg output for a GeoPackage model."
                )
            model = read_authoring_model(self, parameters, context, feedback)
            data = model.render().encode("ascii")
            if feedback.isCanceled():
                raise QgsProcessingException("Export cancelled.")
            publish({sink: data})
        except QgsProcessingException:
            raise
        except Exception as error:
            raise QgsProcessingException(str(error)) from error
        return {self.OUTPUT: str(sink)}

    def name(self):
        """
        Returns the algorithm name, used for identifying the algorithm. This
        string should be fixed for the algorithm, and must not be localised.
        The name should be unique within each provider. Names should contain
        lowercase alphanumeric characters only and no spaces or other
        formatting characters.
        """
        return "Build RORB"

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
        return ""

    def tr(self, string):
        return QCoreApplication.translate("Processing", string)

    def createInstance(self):
        return BuildRorbAlgorithm()

    def shortHelpString(self):
        return self.tr(
            "Build a RORB graphical .catg file from four vector layers and optional model tables, "
            "or from a combined GeoPackage or split model folder. Choose a .cat filename explicitly "
            "to use the legacy suffix with individual layer inputs. Save edits before using a GeoPackage."
        )
