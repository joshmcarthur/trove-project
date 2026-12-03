import argparse
import re
import tomllib
from pathlib import Path
from typing import Any

DEBIAN_DEPENDENCY = re.compile(r"^dep:deb/debian/(?P<name>[a-z0-9][a-z0-9+.-]*)$")


def debian_packages(workspace: Path) -> list[str]:
    packages: set[str] = set()
    manifests = sorted((workspace / "packages").glob("*/pyproject.toml"))

    for manifest in manifests:
        data = tomllib.loads(manifest.read_text())
        dependencies = _external_dependencies(data, manifest)
        for dependency in dependencies:
            match = DEBIAN_DEPENDENCY.fullmatch(dependency)
            if match is None:
                raise ValueError(
                    f"{manifest}: unsupported external dependency {dependency!r}; "
                    "expected dep:deb/debian/<apt-package>"
                )
            packages.add(match.group("name"))

    return sorted(packages)


def _external_dependencies(data: dict[str, Any], manifest: Path) -> list[str]:
    external = data.get("external")
    if external is None:
        return []
    if not isinstance(external, dict):
        raise ValueError(f"{manifest}: [external] must be a table")

    dependencies = external.get("dependencies", [])
    if not isinstance(dependencies, list) or not all(
        isinstance(dependency, str) for dependency in dependencies
    ):
        raise ValueError(
            f"{manifest}: [external].dependencies must be an array of strings"
        )
    return dependencies


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Print Debian apt packages from PEP 725 external dependencies."
    )
    parser.add_argument(
        "workspace",
        nargs="?",
        type=Path,
        default=Path("."),
        help="workspace root containing packages/*/pyproject.toml",
    )
    args = parser.parse_args()

    try:
        packages = debian_packages(args.workspace)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    for package in packages:
        print(package)


if __name__ == "__main__":
    main()
