import json
from importlib.metadata import EntryPoint
from pathlib import Path
from types import SimpleNamespace

import pytest
import trove_feed
from trove_feed import handlers

EXAMPLES = Path(__file__).parent.parent / "examples" / "handlers"


def write(folder, name, content="export {}"):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def manifest(id_):
    return json.dumps({"api": 1, "id": id_, "match": {"attr": id_}})


def index(files):
    return json.loads(files["/handlers.json"])["handlers"]


@pytest.fixture
def packages(tmp_path, monkeypatch):
    """Register folders under ``tmp_path / "site"`` as handler packages."""
    site = tmp_path / "site"
    site.mkdir()
    monkeypatch.syspath_prepend(str(site))
    found = []
    monkeypatch.setattr(handlers, "entry_points", lambda group: found)

    def add(name, module):
        found.append(EntryPoint(name, module, handlers.GROUP))
        return site / module

    return add


def test_only_plain_files_of_allowed_kinds_inside_the_folder_are_served(
    tmp_path, packages
):
    folder = tmp_path / "owner"
    write(folder, "plant.js")
    write(folder, "art/icon.svg", "<svg/>")
    for refused in (".env.json", ".git/config.json", "tool.py", "a b.js"):
        write(folder, refused, "{}")
    write(folder, "big.js", " " * (handlers.MAX_BYTES + 1))
    secret = write(tmp_path, "secret.json", '{"api": 1}')
    (folder / "out.json").symlink_to(secret)
    (folder / "outdir").symlink_to(tmp_path, target_is_directory=True)
    (folder / "alias.js").symlink_to(folder / "tool.py")

    files = handlers.collect(str(folder))

    assert sorted(files) == [
        "/handlers.json",
        "/handlers/owner/art/icon.svg",
        "/handlers/owner/plant.js",
    ]
    assert index(files) == []


def test_bad_sources_are_left_out_and_the_rest_are_served(tmp_path, packages, capsys):
    folder = tmp_path / "owner"
    write(folder, "broken.json", '{"api": 1, "token": hunter2')
    write(folder, "nan.json", '{"api": NaN}')
    write(folder, "data.json", "[1]")
    write(folder, "good.json", manifest("good"))
    write(packages("crash", "crash_handlers"), "__init__.py", "raise RuntimeError")
    packages("gone", "no_such_handlers")

    files = handlers.collect(str(folder))

    assert [entry["file"] for entry in index(files)] == ["good.json"]
    assert "/handlers/owner/data.json" in files
    assert "/handlers/owner/broken.json" not in files
    log = capsys.readouterr().err
    assert "broken.json" in log and "crash" in log and "gone" in log
    assert "hunter2" not in log


def test_packages_follow_the_owner_and_may_not_take_its_name(tmp_path, packages):
    folder = tmp_path / "owner"
    write(folder, "z.json", manifest("z"))
    # With and without __init__.py.
    zed = packages("zed", "zed_handlers")
    write(zed, "__init__.py", "")
    write(zed, "sub/a.json", manifest("a"))
    write(packages("abc", "abc_handlers"), "b.json", manifest("b"))
    write(packages("owner", "usurper_handlers"), "c.json", manifest("c"))
    write(packages("..", "dots_handlers"), "d.json", manifest("d"))

    files = handlers.collect(str(folder))

    assert [(e["source"], e["base"], e["file"]) for e in index(files)] == [
        ("owner", "handlers/owner/", "z.json"),
        ("abc", "handlers/abc/", "b.json"),
        ("zed", "handlers/zed/sub/", "a.json"),
    ]
    assert not any(path.endswith(("c.json", "d.json", ".py")) for path in files)


def test_the_feed_serves_the_index_and_the_handler_files(
    tmp_path, monkeypatch, packages
):
    static = tmp_path / "static"
    write(static, "index.html", "<pk-app></pk-app>")
    monkeypatch.setattr(trove_feed, "STATIC", static)
    monkeypatch.setenv("TROVE_FEED_HANDLERS", str(EXAMPLES))
    [mount] = trove_feed.mounts(SimpleNamespace())

    def get(path):
        sent = {}
        body = mount.app(
            {"REQUEST_METHOD": "GET", "PATH_INFO": path},
            lambda status, headers: sent.update(headers, status=status),
        )
        return sent, b"".join(body)

    headers, body = get("/handlers.json")
    listed = json.loads(body)["handlers"]
    module_headers, _ = get("/handlers/owner/plant.js")

    assert [entry["file"] for entry in listed] == ["plant.json", "recipe.json"]
    assert headers["Content-Type"] == "application/json"
    assert module_headers["Content-Type"].startswith("text/javascript")
    for sent in (headers, module_headers):
        assert sent["Cache-Control"] == "no-cache"
        assert "default-src 'self'" in sent["Content-Security-Policy"]


def test_the_index_is_empty_without_sources(tmp_path, packages, capsys):
    assert index(handlers.collect("")) == []
    assert capsys.readouterr().err == ""

    assert index(handlers.collect(str(tmp_path / "missing"))) == []
    assert "not a folder" in capsys.readouterr().err
