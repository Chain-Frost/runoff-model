# Runoff Model Builder for QGIS

Use **Processing → Toolbox → Runoff Model Builder** with QGIS 3.40+ or QGIS 4. The fork targets both generations. Check the two QGIS Processing jobs on your candidate before deployment.

## Install the experimental fork

1. Download the **runoff-model** artifact from a successful [Processing run](https://github.com/Chain-Frost/runoff-model/actions/workflows/processing.yml). Extract the GitHub artifact to get `runoff_model.zip`. Leave that ZIP intact.
2. Back up your plugin and project, disable the old trial PyRomb provider and use **Plugins → Manage and Install Plugins → Install from ZIP**. Enable Runoff Model Builder and restart QGIS.

Use a QGIS Python environment with Python 3.11+, NumPy and GDAL. PyRomb 0.5.0
is included as source with its MIT licence. No separate PyRomb installation
is required. The plugin uses the PyRomb visible to QGIS if it has a strictly
newer stable `X.Y.Z` version, the same authoring API generation and the required
GIS and traversal interfaces. Otherwise it uses the bundled copy. Selection
happens once when the provider loads. Restart QGIS after changing packages.

Processing feedback records the PyRomb version and source for each run.
Record these with the model for reproducibility. A failed model run is never
retried with another implementation.

## Review and map a model with an agent

Use the [QGIS MCP workflow](AGENT_WORKFLOW.md) to load a model into an open
project, show inferred values and connectivity issues, compare edits and
record a review decision. The reviewed export writes a CATG and a JSON
manifest together. **Map PyRORB event results** checks the simulation
against that manifest and the live GIS data before adding peak layers.
These optional algorithms leave the ordinary Build RORB workflow available.

## Build a catchment

**Build RORB** and **Validate RORB model** share the same input choices. Select exactly one mode.

| Mode | Inputs | Data used |
| --- | --- | --- |
| Individual layers | Reach, Basin, Centroid and Confluence plus any Controls, Structures and Curve points tables | Live Processing sources, including current edits, filters and requested selections |
| Combined model | One saved GeoPackage | Named tables on disk |
| Split model | One folder with separate or grouped GeoPackages | Named tables in immediate GeoPackages, each role once |

Individual inputs can mix suitable vector providers. Use a common projected metre CRS, single-part XY geometry, simple polygons without holes and the [documented fields](https://github.com/Chain-Frost/pyromb/blob/262de75ee65eaf26d824754c420e6df1481e5ffb/documentation/gis-editing.md). Keep optional attributes null where unused. Supply **all** related tables needed by the selected model. The plugin cannot discover omitted controls from unrelated live layers. Selections must form a complete model. Provide the prescribed STM asset directory for live models using those files. Saved models resolve assets beside the file or within the split folder.

Use **Load model layers and forms** to configure existing project layers or load a package. Existing customisations are preserved by default. **Reset model styles and forms** replaces them. Save the project to retain forms. GeoPackage templates are optional. Create a split template in a fresh folder. Save model edits before using a disk input.

Validate, then build to a new **.catg** file. Temporary output also uses .catg. An explicit .cat destination on the original four-layer interface is a compatibility alias for graphical CATG. Build RORB and the public PyRomb `Traveller.getVector(RORB())` API use the same ordered CATG writer. Drawing, formatting, title, branch order and outlet labels may differ from files produced by the historical traversal. Check station references and computational order before replacing existing files. Unused natural slopes on the basic legacy schema produce a warning. Correct these fields to zero on extended models.

**Build URBS** writes a new .vec and companion .cat. Both destinations must be free. Staged publication requires a filesystem supporting hard links. WBNM remains unavailable.

## Processing compatibility and verification

Keep `runoff_model:Build RORB` and `runoff_model:Build URBS`. Migrate trial `pyromb_gpkg:export_catg` to `runoff_model:Build RORB` and change the trial provider prefix for the other algorithms to `runoff_model:`. Saved GPKG, MODEL and OUTPUT keys are preserved. Individual parameters are IN_REACH, IN_BASIN, IN_CENTROID, IN_CONFLUENCE, IN_CONTROLS, IN_STRUCTURES, IN_CURVES and ASSET_DIRECTORY.

[Processing CI](.github/workflows/processing.yml) runs the packaged plugin on both QGIS generations. Both jobs compare routing fields with the public PyRomb API, verify the GE 6.52 preamble from PyRomb #69 and check the historical URBS output bytes. The original Qt 5 plugin comparison runs on QGIS 3. PyRORB is a test consumer only. No native executable is used.

## Building and checking a package

Check out [PyRomb](https://github.com/Chain-Frost/pyromb) beside this repository
or set `PYROMB_ROOT` to its Git checkout. Ensure it contains the commit named
in [pyromb-revision.txt](pyromb-revision.txt). Run the following from this
repository with a fresh destination.

```sh
python package.py runoff_model.zip
python tests/check_packaging.py runoff_model.zip
```

The build copies tracked PyRomb source, resources and licence from that commit
into `runoff_model/_vendor/`. Update the pin to change the bundled code.
For development directly from unpackaged sources, put the matching PyRomb
source on the development Python path.

CI checks the exact same ZIP on QGIS 3 and 4 with and without an external
PyRomb and compares exports across both backend selections. The packaging job
compares archive members with the pinned Git tree and checks that a second
build produces the same ZIP bytes. It also runs the pinned QGIS Plugins Website validator and default
security rules, without uploading. To repeat the publication check, use
the website revision from [the workflow](.github/workflows/processing.yml)
in a sibling checkout called `validator` and an activated virtual environment.

```sh
python -m pip install -r tests/publication-requirements.txt
python tests/check_publication.py runoff_model.zip --validator ../validator
```

The offline check validates URL syntax. Live URL reachability, server rule
changes, upload permissions and repository approval are separate checks.
The scanner reports unavailable Bandit selectors B111 and B320 explicitly.
