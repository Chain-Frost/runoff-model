# Runoff Model Builder for QGIS

Use **Processing → Toolbox → Runoff Model Builder**. The existing **Build RORB** algorithm accepts either four individual feature layers or a saved GeoPackage model. **Build URBS** keeps its existing inputs and outputs. WBNM remains unavailable in this provider.

## Install the fork for testing

1. Install the [GeoPackage-capable PyRomb build](https://github.com/Chain-Frost/pyromb/commit/2786e0340864789db2c09d78dfdcd6206fc42e71) in the Python environment used by QGIS. This workflow requires Python 3.11+ and GDAL. The legacy tools can still use their original library. The distribution version alone does not establish GeoPackage support.
2. From the checkout run `python scripts/package_plugin.py` or extract `runoff_model.zip` from the QGIS Processing workflow artifact.
3. Back up the existing plugin if needed. Install this ZIP through **Plugins → Manage and Install Plugins → Install from ZIP**. This build uses the existing plugin identity. Disable the trial Pyromb GeoPackage provider if installed. Restart QGIS and enable Runoff Model Builder.
4. Keep a copy of existing projects before migration. Saved models referring to `pyromb_gpkg:export_catg` need to use `runoff_model:Build RORB`. Other trial tools keep their algorithm names under the `runoff_model` provider. The original RORB and URBS identifiers are unchanged.

## Choose one input mode

| Build RORB inputs | Output |
| --- | --- |
| Individual Reach, Basin, Centroid and Confluence layers. Leave both package inputs empty. | Existing control vector, normally `.cat` |
| Combined model GeoPackage. Leave all four layer selectors and folder empty. | New `.catg` |
| Split model folder containing separate or grouped GeoPackages. Leave all other inputs empty. | New `.catg` |

For a new project, run **Create model GeoPackage** or **Create split model GeoPackage folder**. Choose a projected CRS in metres. Add advanced tables only for ordered controls, structures or curves. Run **Load model layers and forms**, edit, save all layers, then run **Validate model GeoPackage** and **Build RORB**. Save the project to keep the layer styles and relations. Duplicate model layers in one folder and unsaved edits are rejected. Use a new CATG output path.

See the [field guide](https://github.com/Chain-Frost/pyromb/blob/main/documentation/gis-editing.md) and [hydraulic controls](https://github.com/Chain-Frost/pyromb/blob/main/documentation/gis-hydraulics.md). PyRomb owns geometry checks, engineering interpretation and file generation.

## Verification

Run `tests/check_processing.py` using QGIS Python with `QT_QPA_PLATFORM=offscreen`, `PYROMB_ROOT` set to a PyRomb checkout and its source directory on `PYTHONPATH`. Set `RUNOFF_MODEL_ORIGINAL` to the original checkout for a byte comparison and `RUNOFF_MODEL_PLUGIN` to the extracted ZIP directory to check the packaged provider. No RORB executable is invoked.
