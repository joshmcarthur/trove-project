import json

import pytest
import sqlite_vec
from trove_perkeep import PerkeepError
from trove_search.database import ensure_vec_dimension, open_database
from trove_search.query import Searcher, SearchError

MODEL = "google/test"
IDENTITY = "trove-decisions@1"


def ref(letter):
    return "sha224-" + letter * 56


def vector(*values):
    return sqlite_vec.serialize_float32(list(values))


class Perkeep:
    """Answers describe and search the way the live records are set up."""

    def __init__(self):
        self.records = {}
        self.live = set()
        self.queries = []
        self.fail = None

    def add(self, record_ref, attributes, live=True):
        self.records[record_ref] = attributes
        if live:
            self.live.add(record_ref)

    def describe(self, record_ref):
        return {
            "camliType": "permanode",
            "permanode": {
                "attr": {k: list(v) for k, v in self.records[record_ref].items()},
                "modtime": "2026-01-01T00:00:00Z",
            },
        }

    def search_pages(self, query):
        self.queries.append(query)
        if self.fail:
            raise self.fail
        prefixes = []

        def walk(node):
            if "blobRefPrefix" in node:
                prefixes.append(node["blobRefPrefix"])
            for child in node.get("logical", {}).values():
                if isinstance(child, dict):
                    walk(child)

        walk(query["constraint"])
        blobs = [
            {"blob": found}
            for found in sorted(self.live)
            if any(found.startswith(prefix) for prefix in prefixes)
        ]
        yield {"blobs": blobs}


class World:
    def __init__(self, tmp_path):
        self.path = tmp_path / "index.sqlite3"
        self.conn = open_database(self.path, MODEL)
        ensure_vec_dimension(self.conn, MODEL, 3)
        self.perkeep = Perkeep()
        self.queries = {}
        self.next_id = 1

    def add(
        self, letter, title, ocr=None, chunk_vector=(1.0, 0.0, 0.0), current=True, **kw
    ):
        record_ref = ref(letter)
        envelope = f"sha224-{letter}{'e' * 55}"
        ocr_ref = f"sha224-{letter}{'o' * 55}"
        outputs = {"ocr": ocr_ref} if ocr else {}
        attrs = {
            "title": (title,),
            "url": ("https://example.test/" + letter,),
            "trove-output-embed": (envelope,),
            "trove-seen": (IDENTITY,),
        }
        if ocr:
            attrs["trove-output-ocr"] = (ocr_ref,)
        self.perkeep.add(record_ref, attrs, live=kw.get("live", True))
        conn = self.conn
        conn.execute(
            "INSERT INTO embed_envelopes VALUES (?, ?, 1, ?, 'f', ?, NULL)",
            (envelope, record_ref, MODEL, json.dumps(outputs)),
        )
        conn.execute(
            "INSERT INTO embed_records VALUES (?, ?, ?, 't')",
            (record_ref, envelope, int(current)),
        )
        chunk_id = self.next_id
        self.next_id += 1
        conn.execute(
            "INSERT INTO embed_chunks VALUES (?, ?, ?, ?, 'attr:title', 0, 5, ?)",
            (chunk_id, record_ref, envelope, f"chunk-{letter}", title),
        )
        conn.execute(
            "INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)",
            (chunk_id, vector(*chunk_vector)),
        )
        conn.execute(
            "INSERT INTO source_text VALUES (?, 'attr:title', ?)", (record_ref, title)
        )
        if ocr:
            conn.execute(
                "INSERT INTO source_text VALUES (?, 'output:ocr', ?)",
                (record_ref, ocr),
            )
        conn.commit()
        return record_ref

    def searcher(self, embed=None):
        def default(text):
            return list(self.queries[text])

        return Searcher(
            self.path, MODEL, IDENTITY, lambda: self.perkeep, embed or default
        )


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def refs(result):
    return [hit["ref"] for hit in result["results"]]


def test_lexical_hit_carries_provenance_and_live_metadata(world):
    kitchen = world.add("a", "Receipt", ocr="kitchen lightbulb E27 warm white")
    world.add("b", "Other", ocr="garden hose")

    result = world.searcher().search("lightbulb", "lexical", 10)

    assert refs(result) == [kitchen]
    hit = result["results"][0]
    assert hit["modality"] == "text"
    assert hit["sourceRefs"] == [kitchen]
    assert hit["derivedRefs"] == [ref("a")[:7] + "a" + "o" * 55]
    assert hit["envelopeRef"].startswith("sha224-a")
    assert hit["model"] == MODEL
    assert hit["indexGeneration"] == f"2:{MODEL}:3"
    assert hit["ranking"] == {
        "method": "lexical",
        "lexicalRank": 1,
        "semanticRank": None,
    }
    assert "lightbulb" in hit["matches"][0]["snippet"]
    assert hit["record"]["title"] == "Receipt"
    assert hit["stale"] is False
    assert result["indexedRecords"] == 2


def test_source_filter_limits_lexical_matches(world):
    world.add("a", "lightbulb title", ocr="lightbulb in ocr text")

    only_ocr = world.searcher().search("lightbulb", "lexical", 10, ["output:ocr"])
    none = world.searcher().search("lightbulb", "lexical", 10, ["output:describe"])

    assert only_ocr["results"][0]["matches"][0]["source"] == "output:ocr"
    assert none["results"] == []


@pytest.mark.parametrize("text", ['kitchen" OR (', "kitchen*", "NOT AND", '"', "-- ;"])
def test_fts_syntax_in_a_query_is_inert(world, text):
    world.add("a", "kitchen lamp")

    result = world.searcher().search(text, "lexical", 10)

    assert isinstance(result["results"], list)


def test_a_query_with_no_words_finds_nothing_without_error(world):
    world.add("a", "kitchen lamp")

    assert world.searcher().search("!!! ???", "lexical", 10)["results"] == []


def test_semantic_orders_by_distance(world):
    near = world.add("a", "near", chunk_vector=(1.0, 0.0, 0.0))
    far = world.add("b", "far", chunk_vector=(0.0, 1.0, 0.0))
    world.queries["q"] = (0.9, 0.1, 0.0)

    result = world.searcher().search("q", "semantic", 10)

    assert refs(result) == [near, far]
    assert result["results"][0]["matches"][0]["chunk"] == {
        "id": "chunk-a",
        "source": "attr:title",
        "start": 0,
        "end": 5,
    }


def test_hybrid_adds_the_ranks_of_one_record(world):
    both = world.add("a", "lamp shade", chunk_vector=(0.6, 0.8, 0.0))
    semantic_only = world.add("b", "unrelated", chunk_vector=(1.0, 0.0, 0.0))
    lexical_late = world.add("c", "lamp stand", chunk_vector=(0.0, 0.0, 1.0))
    world.queries["lamp"] = (1.0, 0.0, 0.0)

    result = world.searcher().search("lamp", "hybrid", 10)

    # B has the best semantic rank, but A and C each add a lexical rank.
    assert refs(result) == [both, lexical_late, semantic_only]
    top = next(hit for hit in result["results"] if hit["ref"] == both)
    assert top["ranking"]["method"] == "hybrid-rrf"
    assert top["ranking"]["lexicalRank"] is not None
    assert top["ranking"]["semanticRank"] is not None
    assert {m["type"] for m in top["matches"]} == {"lexical", "semantic"}


def test_equal_scores_break_ties_by_ref(world):
    world.add("b", "same", chunk_vector=(0.0, 0.0, 1.0))
    world.add("a", "same", chunk_vector=(0.0, 0.0, 1.0))
    world.queries["same"] = (0.0, 0.0, 1.0)

    first = refs(world.searcher().search("same", "lexical", 10))

    assert first == sorted(first)


def test_no_match_is_an_empty_result(world):
    world.add("a", "kitchen lamp")
    world.queries["zzz"] = (0.0, 0.0, 0.0)

    result = world.searcher().search("zzz", "lexical", 10)

    assert result["results"] == []
    assert result["indexedRecords"] == 1


def test_hybrid_falls_back_to_lexical_and_says_so(world):
    world.add("a", "kitchen lamp")

    def broken(_text):
        raise SearchError("the embedding provider is unavailable")

    result = world.searcher(broken).search("kitchen", "hybrid", 10)

    assert refs(result) == [ref("a")]
    assert result["results"][0]["ranking"]["method"] == "lexical"
    assert result["degraded"] == "the embedding provider is unavailable"


def test_semantic_mode_fails_when_the_embedder_fails(world):
    world.add("a", "kitchen lamp")

    def broken(_text):
        raise SearchError("the embedding provider is unavailable")

    with pytest.raises(SearchError):
        world.searcher(broken).search("kitchen", "semantic", 10)


def test_a_query_vector_of_the_wrong_size_is_an_error(world):
    world.add("a", "kitchen lamp")
    world.queries["q"] = (1.0, 0.0)

    with pytest.raises(SearchError, match="does not match"):
        world.searcher().search("q", "semantic", 10)


def test_an_empty_index_returns_nothing(tmp_path):
    conn = open_database(tmp_path / "empty.sqlite3", MODEL)
    conn.close()
    searcher = Searcher(
        tmp_path / "empty.sqlite3", MODEL, IDENTITY, Perkeep, lambda _t: [1.0, 0.0]
    )

    result = searcher.search("anything", "hybrid", 10)

    assert result == {"results": [], "indexedRecords": 0, "mode": "hybrid"}


def test_a_missing_index_is_unavailable(tmp_path):
    searcher = Searcher(tmp_path / "none.sqlite3", MODEL, IDENTITY, Perkeep, list)

    with pytest.raises(SearchError, match="index is unavailable"):
        searcher.search("x", "lexical", 5)
    assert not (tmp_path / "none.sqlite3").exists()


def test_a_hidden_record_is_never_returned_by_any_tool(world):
    hidden = world.add("a", "kitchen lamp", live=False)
    world.add("b", "kitchen stool")
    world.queries["kitchen"] = (1.0, 0.0, 0.0)
    searcher = world.searcher()

    assert hidden not in refs(searcher.search("kitchen", "hybrid", 10))
    for call in (
        lambda: searcher.get_record(hidden),
        lambda: searcher.get_context(hidden, None, 100),
        lambda: searcher.find_similar(hidden, 5),
    ):
        with pytest.raises(SearchError, match="not found"):
            call()


def test_liveness_needs_the_exact_ref(world):
    world.add("a", "kitchen lamp")
    short = "sha224-a"

    assert world.searcher()._live([short]) == set()


def test_liveness_is_one_search_for_a_full_pool(world):
    pool = [ref(chr(ord("a") + n % 26)) + str(n) for n in range(40)]
    world.perkeep.live.update(pool)

    assert world.searcher()._live(pool) == set(pool)
    assert len(world.perkeep.queries) == 1


def test_a_perkeep_failure_fails_closed_without_leaking(world):
    world.add("a", "kitchen lamp")
    world.perkeep.fail = PerkeepError(
        "search", "boom", status=401, path="/search/?password=hunter2"
    )

    with pytest.raises(SearchError) as caught:
        world.searcher().search("kitchen", "lexical", 10)

    assert str(caught.value) == "the record store is unavailable"
    assert "hunter2" not in repr(caught.value)


def test_a_hit_whose_output_claim_is_gone_is_dropped(world):
    world.add("a", "kitchen", ocr="lightbulb in the kitchen")
    world.perkeep.records[ref("a")].pop("trove-output-ocr")

    result = world.searcher().search("lightbulb", "lexical", 10)

    assert result["results"] == []


def test_a_hit_whose_embed_claim_is_gone_is_dropped(world):
    world.add("a", "kitchen lamp")
    world.perkeep.records[ref("a")]["trove-output-embed"] = ()

    assert world.searcher().search("kitchen", "lexical", 10)["results"] == []


def test_an_outdated_embedding_is_flagged_stale(world):
    world.add("a", "kitchen lamp", current=False)

    hit = world.searcher().search("kitchen", "lexical", 10)["results"][0]

    assert hit["stale"] is True


def test_find_similar_excludes_the_record_and_ranks_the_rest(world):
    source = world.add("a", "lamp", chunk_vector=(1.0, 0.0, 0.0))
    close = world.add("b", "bulb", chunk_vector=(0.9, 0.1, 0.0))
    far = world.add("c", "hose", chunk_vector=(0.0, 1.0, 0.0))

    result = world.searcher().find_similar(source, 10)

    assert refs(result) == [close, far]
    assert result["results"][0]["ranking"]["semanticRank"] == 1


def test_get_record_hides_trove_attributes_and_lists_derived_refs(world):
    world.add("a", "Receipt", ocr="lightbulb in the kitchen")
    world.perkeep.records[ref("a")]["notes"] = ("n" * 900,)

    record = world.searcher().get_record(ref("a"))

    assert record["attributes"]["title"] == ["Receipt"]
    assert len(record["attributes"]["notes"][0]) == 500
    assert not any(name.startswith("trove-") for name in record["attributes"])
    assert record["derivedRefs"]["ocr"] == [f"sha224-a{'o' * 55}"]
    assert record["seen"] == [IDENTITY]


def test_get_context_is_bounded_and_can_filter_by_source(world):
    world.add("a", "Receipt", ocr="x" * 300)

    full = world.searcher().get_context(ref("a"), None, 100)
    only = world.searcher().get_context(ref("a"), "attr:title", 100)

    assert sum(len(s["text"]) for s in full["sources"]) <= 100
    assert full["truncated"] is True
    assert [s["source"] for s in only["sources"]] == ["attr:title"]
    assert full["chunks"][0]["id"] == "chunk-a"
    assert full["envelopeRef"].startswith("sha224-a")
