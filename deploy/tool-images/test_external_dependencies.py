from pathlib import Path

import pytest
from external_dependencies import debian_packages


def write_manifest(workspace: Path, package: str, content: str) -> None:
    manifest = workspace / "packages" / package / "pyproject.toml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(content)


def test_collects_and_deduplicates_debian_dependencies(tmp_path: Path) -> None:
    write_manifest(
        tmp_path,
        "one",
        """
[external]
dependencies = [
  "dep:deb/debian/tesseract-ocr",
  "dep:deb/debian/tesseract-ocr-eng",
]
""",
    )
    write_manifest(
        tmp_path,
        "two",
        """
[external]
dependencies = ["dep:deb/debian/tesseract-ocr"]
""",
    )

    assert debian_packages(tmp_path) == ["tesseract-ocr", "tesseract-ocr-eng"]


def test_allows_packages_without_external_dependencies(tmp_path: Path) -> None:
    write_manifest(tmp_path, "plain", '[project]\nname = "plain"\n')

    assert debian_packages(tmp_path) == []


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("external = []\n", "[external] must be a table"),
        (
            '[external]\ndependencies = "tesseract-ocr"\n',
            "[external].dependencies must be an array of strings",
        ),
        (
            '[external]\ndependencies = ["dep:generic/tesseract"]\n',
            "unsupported external dependency",
        ),
        (
            '[external]\ndependencies = ["dep:deb/debian/tesseract ocr"]\n',
            "unsupported external dependency",
        ),
    ],
)
def test_rejects_invalid_external_dependencies(
    tmp_path: Path, content: str, message: str
) -> None:
    write_manifest(tmp_path, "invalid", content)

    with pytest.raises(ValueError, match=message.replace("[", r"\[")):
        debian_packages(tmp_path)
