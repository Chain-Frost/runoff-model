# Review a catchment with QGIS MCP

Use the existing Runoff Model Builder provider in the user's open QGIS
project. PyRomb handles authoring and PyRORB handles calculations. The agent
can prepare files in the background, then use the MCP server's Processing
tool in the desktop QGIS session. Verify the project, available algorithms,
shared paths and layer IDs first. Do not launch a second QGIS process to
change the user's map.

## Show the inputs

Call `runoff_model:load_model` with `RESET=false` and **one** input mode.

| Model source | Processing parameters |
| --- | --- |
| Combined GeoPackage | `GPKG` with the file path |
| Separate or grouped GeoPackages | `MODEL` with the folder path |
| Existing project layers | `IN_REACH`, `IN_BASIN`, `IN_CENTROID`, `IN_CONFLUENCE` and any applicable `IN_CONTROLS`, `IN_STRUCTURES`, `IN_CURVES` |

Use actual project layer IDs for live data. Different suitable vector providers
can be mixed. Add external sources to the project first. Include the optional
tables when the model uses them. For prescribed inflows supply `ASSET_DIRECTORY`
on the live review, export and results calls. Disk input resolves assets beside
the model. Preserve existing edits, filters and project customisations.

For example, pass this algorithm ID and parameter object to a Processing tool.
Use paths visible to the QGIS host.

```json
{
  "algorithm": "runoff_model:load_model",
  "parameters": {"MODEL": "D:/Study/Storage", "RESET": false}
}
```

The MCP server determines its outer argument names. Parse the returned
`SUMMARY` JSON string. Its `layers` dictionary maps each role to an ID,
provider, count, CRS, extent and flags for new and modified layers. A count
of -1 means the provider cannot supply a count. Extents use project CRS
and may be null. Check warnings and relation IDs. Use the server's zoom
and render tools on these IDs. Show a catchment overview before asking
about individual locations. Loading configures layers and forms, it does
not establish model validity or save the project.

## Identify what changed

Call `runoff_model:review_model` with the model inputs and a fresh `OUTPUT`
JSON path. Set `PREVIOUS` to an earlier review or approved JSON to compare
stable IDs, content and order. Pass the reason for edits in `NOTE`. If the
reason is unknown, report that uncertainty. The first review compares with
an empty model. A blocked baseline supports input comparison only.

* `SHOW_ISSUES` adds temporary red markers where issues have coordinates or
  linked node/reach IDs. `SHOW_INFERRED` adds a separate temporary layer for
  inferred reach directions, lengths and basin areas. Both default to false.
* Read `SUMMARY.status`, `diagnostics`, `assumptions`, `changed_inputs`,
  `changes` and the optional `issues_layer` and `inferred_layer` IDs.
  Zoom to the affected features. Report the issue, consequence and proposed
  correction. A missing marker does not clear a diagnostic.
* Stop on a Processing error or a blocked review. Fix the source and
  repeat the review. Invalid inputs that cannot be read may fail before
  a manifest can be built.
* For a pending review, distinguish inferred attributes from supplied ones.
  Show the change summary, uncertainty and proposed action. Ask the engineer
  for a decision on this exact review. Never manufacture approval.

An example message for a synthetic case follows.

> Two reach lengths came from the mapped lines. I highlighted them in
> amber. The outlet is connected and the model passed authoring checks.
> Should I use those lengths for this event, or do you have surveyed values?

## Export the reviewed snapshot

After an explicit decision, call `runoff_model:export_reviewed` with the
same inputs, `MANIFEST` pointing to the pending review, `CHECKPOINT` equal to
its full `manifest_sha256`, `APPROVAL` containing the reviewer and decision,
and `OUTPUT` pointing to a new `.catg`. Keep the companion `.catg.json`.
It records the decision, prior digest, model and input fingerprints, runtime
versions, assumptions, validation findings and time. Changed inputs or backend
require review again. The checkpoint detects stale or accidentally modified
data. It does not authenticate a human or replace access control. Ordinary
Build RORB remains available outside this workflow.

## Run and map an event

Use the approved CATG to build a source-backed PyRORB project and retain the
saved project, sources and successful single-event result. Record the actual
engine, profile, storm, loss settings, warnings and limitations. No native
execution is needed. Match print series to features using verified project
identities. Never guess from layer order, a display label or the nearest point.

Run the following in the PyRORB Python environment. The example assumes
that the reviewed station mapping identifies `print_1` as the outlet.

```python
import json
from pathlib import Path
from pyrorb.spatial_results import SpatialBinding, project_spatial_results

exchange = project_spatial_results(
    Path("project.json"),
    Path("result.json"),
    [SpatialBinding("confluences", "outlet", "print_1")],
)
with Path("event-map.json").open("x", encoding="utf-8") as stream:
    json.dump(exchange, stream, allow_nan=False)
```

Call `runoff_model:spatial_results` with `RESULTS` pointing to this exchange,
`MANIFEST` pointing to the **approved** sidecar and the model's live project
layer IDs. Use a fresh `RUN_RECORD` JSON path for the persistent run record.
This step checks the model digest, layer fingerprints and feature IDs.
Use the same full dataset or a matching filtered layer, not a different
selection. The provider adds read-only temporary result copies. Retain
the exchange for reloading after closing QGIS. Save the project only when
requested. The plugin does not require PyRORB in the QGIS environment.

Show the event and units in the map and message. Report peak discharge in
m³/s and first peak time in physical hours. A dry series has no peak time.
Summarise warnings, any unmapped outputs and the simulation status.
`computed_unvalidated` records successful computation without scientific
acceptance. The map covers explicitly mapped series for one event. It does
not interpolate flows across the network or establish native equivalence.
