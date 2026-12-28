# Runoff Model Builder for QGIS

Use **Processing → Toolbox → Runoff Model Builder** with QGIS 3.40+ or QGIS 4. The fork targets both generations. Check the two QGIS Processing jobs on your candidate before deployment.

## Install the coordinated fork

1. Install [PyRomb with the layer interface](https://github.com/Chain-Frost/pyromb/commit/c99a0356fbbc542e67927423302dae1b9c3b455c) in the Python environment used by QGIS, with Python 3.11+ and GDAL. Verify `from pyromb.core.gis.geopackage import read_layers` in the QGIS Python console. The package version alone does not identify this interface.
2. Use a fresh directory for `python /path/to/package.py` or extract runoff_model.zip from the matching workflow artifact. Back up the previous plugin and project. Use **Plugins → Manage and Install Plugins → Install from ZIP**, enable Runoff Model Builder and restart QGIS. Disable the old trial PyRomb provider.

## Build a catchment

**Build RORB** and **Validate RORB model** share the same input choices. Select exactly one mode.

| Mode | Inputs | Data used |
| --- | --- | --- |
| Individual layers | Reach, Basin, Centroid and Confluence plus any Controls, Structures and Curve points tables | Live Processing sources, including current edits, filters and requested selections |
| Combined model | One saved GeoPackage | Named tables on disk |
| Split model | One folder with separate or grouped GeoPackages | Named tables in immediate GeoPackages, each role once |

Individual inputs can mix suitable vector providers. Use a common projected metre CRS, single-part XY geometry, simple polygons without holes and the [documented fields](https://github.com/Chain-Frost/pyromb/blob/c99a0356fbbc542e67927423302dae1b9c3b455c/documentation/gis-editing.md). Keep optional attributes null where unused. Supply **all** related tables needed by the selected model. The plugin cannot discover omitted controls from unrelated live layers. Selections must form a complete model. Provide the prescribed STM asset directory for live models using those files. Saved models resolve assets beside the file or within the split folder.

Use **Load model layers and forms** to configure existing project layers or load a package. Existing customisations are preserved by default. **Reset model styles and forms** replaces them. Save the project to retain forms. GeoPackage templates are optional. Create a split template in a fresh folder. Save model edits before using a disk input.

Validate, then build to a new **.catg** file. Temporary output also uses .catg. An explicit .cat destination on the original four-layer interface is a compatibility alias for graphical CATG. Build RORB and the public PyRomb `Traveller.getVector(RORB())` API use the same ordered CATG writer. Drawing, formatting, title, branch order and outlet labels may differ from files produced by the historical traversal. Check station references and computational order before replacing existing files. Unused natural slopes on the basic legacy schema produce a warning. Correct these fields to zero on extended models.

**Build URBS** writes a new .vec and companion .cat. Both destinations must be free. Staged publication requires a filesystem supporting hard links. WBNM remains unavailable.

## Processing compatibility and verification

Keep `runoff_model:Build RORB` and `runoff_model:Build URBS`. Migrate trial `pyromb_gpkg:export_catg` to `runoff_model:Build RORB` and change the trial provider prefix for the other algorithms to `runoff_model:`. Saved GPKG, MODEL and OUTPUT keys are preserved. Individual parameters are IN_REACH, IN_BASIN, IN_CENTROID, IN_CONFLUENCE, IN_CONTROLS, IN_STRUCTURES, IN_CURVES and ASSET_DIRECTORY.

[Processing CI](.github/workflows/processing.yml) runs the packaged plugin on both QGIS generations. Both jobs compare routing fields with the public PyRomb API and check the historical URBS output bytes. The original Qt 5 plugin comparison runs on QGIS 3. PyRORB is a test consumer only. No native executable is used.
