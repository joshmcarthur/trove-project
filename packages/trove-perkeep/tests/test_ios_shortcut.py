import plistlib
from pathlib import Path

SHORTCUT = Path(__file__).resolve().parents[3] / "ios" / "Capture.plist"


def _workflow():
    return plistlib.loads(SHORTCUT.read_bytes())


def _dict_items(wrapped):
    return wrapped["Value"]["WFDictionaryFieldValueItems"]


def _key_name(item):
    return item["WFKey"]["Value"]["string"]


def test_shortcut_calls_capture_app_intent_without_http_or_secrets():
    workflow = _workflow()
    assert workflow["WFWorkflowName"] == "Capture to Trove"
    assert "Action" in workflow["WFWorkflowTypes"]
    classes = set(workflow["WFWorkflowInputContentItemClasses"])
    assert {
        "WFImageContentItem",
        "WFPhotoMediaContentItem",
        "WFGenericFileContentItem",
        "WFTextContentItem",
        "WFURLContentItem",
    } <= classes

    action = workflow["WFWorkflowActions"][0]
    assert action["WFWorkflowActionIdentifier"].endswith("CaptureToTroveIntent")
    assert action["WFWorkflowActionParameters"]["file"] == "ShortcutInput"
    assert "WFWorkflowImportQuestions" not in workflow

    raw = SHORTCUT.read_text()
    assert "/ingest/" not in raw
    assert "Authorization" not in raw
    assert "Bearer " not in raw
