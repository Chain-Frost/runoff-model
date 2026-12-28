"""Exercise editable models in the real QGIS Python runtime."""

import os

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsAttributeEditorContainer,
    QgsEditorWidgetSetup,
    QgsLineSymbol,
    QgsProcessingException,
    QgsProject,
    QgsRelation,
    QgsRelationContext,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)

from runoff_model.project_setup import configure_layers


def layer(project, definition, name):
    result = QgsVectorLayer(definition, name, "memory")
    assert result.isValid(), definition
    if project is not None:
        project.addMapLayer(result)
    return result


def tabs(layer):
    config = layer.editFormConfig()
    return [tab.name() for tab in config.invisibleRootContainer().children()]


def assert_refused(project, roles, expected):
    try:
        configure_layers(project, roles, reset=True)
    except QgsProcessingException as error:
        assert expected in str(error)
    else:
        raise AssertionError(f"Layer selection accepted despite {expected}")


def check():
    project = QgsProject.instance()
    reaches = layer(
        project,
        "LineString?field=id:string&field=up_id:string&field=down_id:string&field=t:integer",
        "Reach inventory",
    )
    controls = layer(
        project,
        "None?field=seq:integer&field=kind:string&field=reach_id:string&field=ref_id:string",
        "Control inventory",
    )
    reaches.setRenderer(
        QgsSingleSymbolRenderer(QgsLineSymbol.createSimple({"line_color": "#ab32cd"}))
    )
    reaches.setDisplayExpression('"up_id"')
    reaches.setFieldAlias(0, "Local reach code")
    reaches.setEditorWidgetSetup(
        3, QgsEditorWidgetSetup("TextEdit", {"IsMultiline": True})
    )
    cfg = reaches.editFormConfig()
    cfg.clearTabs()
    cfg.setLayout(Qgis.AttributeFormLayout.DragAndDrop)
    root = cfg.invisibleRootContainer()
    root.addChildElement(QgsAttributeEditorContainer("Local form", root))
    reaches.setEditFormConfig(cfg)

    existing = QgsRelation(QgsRelationContext(project))
    existing.setId("local_reach_controls")
    existing.setName("Local link")
    existing.setReferencingLayer(controls.id())
    existing.setReferencedLayer(reaches.id())
    existing.addFieldPair("reach_id", "id")
    assert existing.isValid()
    project.relationManager().addRelation(existing)

    roles = {"reaches": reaches, "controls": controls}
    for _ in range(2):
        configure_layers(project, roles)
        assert tabs(reaches) == ["Local form"]
        assert reaches.displayExpression() == '"up_id"'
        assert reaches.attributeAlias(0) == "Local reach code"
        assert reaches.editorWidgetSetup(3).config() == {"IsMultiline": True}
        assert reaches.renderer().symbol().color().name() == "#ab32cd"
        assert set(project.relationManager().relations()) == {existing.id()}
        assert controls.editorWidgetSetup(2).config()["Relation"] == existing.id()

    wrong = layer(project, "Point?field=id:string", "Wrong geometry")
    missing = layer(project, "Point", "Missing fields")
    unattached = layer(None, "Polygon?field=id:string", "Unattached")
    for invalid, error in [
        (wrong, "polygon geometry"),
        (missing, "missing fields"),
        (unattached, "current project"),
    ]:
        assert_refused(
            project,
            {
                "reaches": reaches,
                ("centroids" if invalid is missing else "basins"): invalid,
            },
            error,
        )
        assert tabs(reaches) == ["Local form"]
        assert len(project.relationManager().relations()) == 1

    configure_layers(project, roles, reset=True)
    assert reaches.displayExpression() == '"id"'
    assert reaches.attributeAlias(0) == "Model ID"
    assert reaches.editorWidgetSetup(3).type() == "ValueMap"
    assert reaches.renderer().symbol().color().name() == "#1d6396"
    assert tabs(reaches) == ["Attributes", "Reach controls"]
    assert set(project.relationManager().relations()) == {existing.id()}

    structures = layer(
        project,
        "None?field=ref_id:string&field=role:string&field=child_seq:integer&field=reach_id:string",
        "Structures inventory",
    )
    for _ in range(2):
        configure_layers(project, {**roles, "structures": structures})
        assert tabs(reaches) == ["Attributes", "Reach controls", "Reach structures"]
        assert len(project.relationManager().relations()) == 2
        assert structures.editorWidgetSetup(0).type() == "ValueRelation"

    basic = {
        "basins": layer(project, "Polygon", "Boundaries"),
        "centroids": layer(project, "Point?field=id:string&field=fi:double", "Centres"),
        "reaches": layer(project, "LineString?field=id:string", "Simple reaches"),
    }
    configure_layers(project, basic)
    assert len(project.relationManager().relations()) == 2
    project.clear()


if __name__ == "__main__":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QgsApplication([], False)
    app.initQgis()
    check()
    print(f"Model form checks passed in QGIS {Qgis.QGIS_VERSION}")
