import json
import tomllib
from pathlib import Path

root = Path(__file__).resolve().parents[2]
includes = []

for pyproject in sorted((root / "packages").glob("*/pyproject.toml")):
    package_dir = pyproject.parent
    if not (package_dir / "tests").is_dir():
        continue
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    project = data["project"]
    ci = data.get("tool", {}).get("trove-ci", {})
    includes.append(
        {
            "name": project["name"],
            "path": str(package_dir.relative_to(root) / "tests").replace("\\", "/"),
            "apt": " ".join(ci.get("apt", [])),
            "chromium": ci.get("chromium", False),
        }
    )

print(json.dumps({"include": includes}))
