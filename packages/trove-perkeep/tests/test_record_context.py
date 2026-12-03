import copy

import pytest
from trove_perkeep import PerkeepError, RecordContext, RecordShapeError

REF = "sha224-02cde2564993f77c8771ebd07c2c0835a9b02177cbe99c35c4288176"
FILE_REF = "sha224-094d1b0ab257bf455ea50f6b7d15d83c320303aee052343aa4541245"
WHOLE_REF = "sha224-7142984139ec77fb9f6158891bc087dbb5bb01370cd08798e9701e67"

# Describe output shapes from the #252 direct-capture evidence.
RECORD = {
    "blobRef": REF,
    "camliType": "permanode",
    "permanode": {
        "attr": {
            "camliContent": [FILE_REF],
            "title": ["Example Domain"],
            "url": ["https://example.com/"],
            "trove-consider": ["true"],
        },
        "modtime": "2026-12-01T23:37:46Z",
    },
}
FILE = {
    "blobRef": FILE_REF,
    "camliType": "file",
    "size": 397,
    "file": {
        "fileName": "trove-url-body.html",
        "size": 577,
        "mimeType": "text/html",
        "time": "2026-12-01T23:37:45Z",
        "wholeRef": WHOLE_REF,
    },
}


def _record(**attrs):
    record = copy.deepcopy(RECORD)
    record["permanode"]["attr"].update(attrs)
    return record


class Client:
    """Answers describe from canned payloads and records what was asked."""

    def __init__(self, record, file):
        self.payloads = {REF: record, FILE_REF: file}
        self.described = []

    def describe(self, ref):
        self.described.append(ref)
        return self.payloads[ref]


def _context(record=RECORD, file=FILE):
    return RecordContext.load(Client(record, file), REF)


def test_capture_maps_to_bounded_context():
    context = _context()

    assert (context.ref, context.file_ref, context.content_ref) == (
        REF,
        FILE_REF,
        WHOLE_REF,
    )
    assert (context.mime_type, context.file_name) == (
        "text/html",
        "trove-url-body.html",
    )
    assert context.attributes["title"] == ("Example Domain",)
    assert context.attributes["trove-consider"] == ("true",)


def test_attributes_are_read_only_and_detached_from_the_payload():
    record = _record()
    context = _context(record)

    record["permanode"]["attr"]["title"].append("changed")
    with pytest.raises(TypeError):
        context.attributes["title"] = ("other",)
    assert context.attributes["title"] == ("Example Domain",)


def test_url_only_capture_maps_to_context_without_file():
    record = _record()
    del record["permanode"]["attr"]["camliContent"]
    client = Client(record, FILE)

    context = RecordContext.load(client, REF)

    assert (context.file_ref, context.content_ref) == (None, None)
    assert (context.mime_type, context.file_name) == (None, None)
    assert context.attributes["url"] == ("https://example.com/",)
    assert client.described == [REF]


def test_missing_content_and_url_names_the_record():
    record = _record()
    del record["permanode"]["attr"]["camliContent"]
    del record["permanode"]["attr"]["url"]

    with pytest.raises(RecordShapeError) as raised:
        _context(record)

    assert REF in str(raised.value)
    assert "has no camliContent or URL" in str(raised.value)
    assert raised.value.operation == "load record context"
    assert isinstance(raised.value, PerkeepError)


def test_ambiguous_camli_content_names_every_value():
    other = "sha224-" + "b" * 56
    with pytest.raises(RecordShapeError) as raised:
        _context(_record(camliContent=[FILE_REF, other]))

    assert "ambiguous camliContent" in str(raised.value)
    assert FILE_REF in str(raised.value)
    assert other in str(raised.value)


def test_url_only_capture_rejects_ambiguous_or_invalid_urls():
    other = "https://other.example/"
    record = _record()
    del record["permanode"]["attr"]["camliContent"]

    with pytest.raises(RecordShapeError, match="ambiguous URL") as raised:
        _context(_record(camliContent=[], url=["https://example.com/", other]))
    assert other in str(raised.value)

    with pytest.raises(RecordShapeError, match="valid HTTP"):
        _context(_record(camliContent=[], url=["perkeep://private"]))


@pytest.mark.parametrize(
    ("record", "file", "message"),
    [
        ({**RECORD, "camliType": "file"}, FILE, "not a permanode"),
        ({**RECORD, "permanode": {}}, FILE, "no resolved attributes"),
        (_record(title="Example Domain"), FILE, "'title' is not a list of strings"),
        (_record(title=[1]), FILE, "'title' is not a list of strings"),
        (_record(camliContent=["../ui"]), FILE, "is not a blob ref"),
        (RECORD, {**FILE, "camliType": "bytes"}, "'bytes', not a file"),
        (RECORD, {**FILE, "file": {"fileName": "x"}}, "has no valid wholeRef"),
        (RECORD, {**FILE, "file": {**FILE["file"], "mimeType": 1}}, "mimeType"),
        (RECORD, {**FILE, "file": {**FILE["file"], "fileName": []}}, "fileName"),
    ],
)
def test_wrong_capture_shape_fails_explicitly(record, file, message):
    with pytest.raises(RecordShapeError, match=message):
        _context(record, file)


def test_omitted_mime_type_and_file_name_are_none():
    details = {"size": 1, "wholeRef": WHOLE_REF}

    context = _context(file={**FILE, "file": details})

    assert (context.mime_type, context.file_name) == (None, None)


def test_load_describes_the_record_then_its_file():
    client = Client(RECORD, FILE)

    RecordContext.load(client, REF)

    assert client.described == [REF, FILE_REF]


def test_bad_camli_content_fails_before_it_is_described():
    client = Client(_record(camliContent=["../ui"]), FILE)

    with pytest.raises(RecordShapeError, match="is not a blob ref"):
        RecordContext.load(client, REF)
    assert client.described == [REF]


def test_direct_construction_keeps_attributes_read_only():
    context = RecordContext(
        ref=REF,
        attributes={"title": ["x"]},
        file_ref=FILE_REF,
        content_ref=WHOLE_REF,
        mime_type=None,
        file_name=None,
    )

    assert context.attributes["title"] == ("x",)
    with pytest.raises(TypeError):
        context.attributes["title"] = ("y",)


def test_direct_construction_rejects_one_missing_content_ref():
    with pytest.raises(ValueError, match="both be present or absent"):
        RecordContext(
            ref=REF,
            attributes={"url": ["https://example.com/"]},
            file_ref=FILE_REF,
            content_ref=None,
            mime_type=None,
            file_name=None,
        )


def test_fingerprint_inputs_are_canonical():
    # A "fileName" attribute nests under "attributes" and cannot shadow the
    # file description's fileName.
    context = _context(_record(fileName=["shadow"], tag=["b", "a"]))

    assert context.fingerprint_inputs() == {
        "ref": REF,
        "fileRef": FILE_REF,
        "contentRef": WHOLE_REF,
        "mimeType": "text/html",
        "fileName": "trove-url-body.html",
        "attributes": {
            "fileName": ["shadow"],
            "tag": ["a", "b"],
            "title": ["Example Domain"],
            "url": ["https://example.com/"],
        },
    }


def test_fingerprint_is_pinned():
    # SHA-256 of the sorted, compact JSON of RECORD's fingerprint inputs.
    assert _context().fingerprint() == (
        "718071b812a93b388d21828fb1e7f24f5f3ce7ba7c89ca38a7a66cefee861b07"
    )


def test_fingerprint_ignores_value_order_and_trove_markers():
    base = _context(_record(tag=["a", "b"])).fingerprint()

    assert _context(_record(tag=["b", "a"])).fingerprint() == base
    marked = _record(tag=["a", "b"], **{"trove-seen": ["policy@1"]})
    assert _context(marked).fingerprint() == base


def test_direct_construction_rejects_a_bare_string_value():
    with pytest.raises(TypeError):
        RecordContext(
            ref=REF,
            attributes={"title": "abc"},
            file_ref=FILE_REF,
            content_ref=WHOLE_REF,
            mime_type=None,
            file_name=None,
        )
