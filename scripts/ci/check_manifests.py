"""marketplace.json and every listed plugin's plugin.json parse, and name and version agree."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        sys.exit(f"{path.relative_to(ROOT).as_posix()}: {error}")


def main() -> int:
    plugins = load(ROOT / ".claude-plugin" / "marketplace.json").get("plugins")
    if not plugins:
        sys.exit(".claude-plugin/marketplace.json: no plugins listed")
    bad = 0
    for entry in plugins:
        manifest = load(ROOT / entry["source"] / ".claude-plugin" / "plugin.json")
        for key in ("name", "version"):
            listed, declared = entry.get(key), manifest.get(key)
            if not listed or listed != declared:
                print(f"{entry.get('name')}: {key} is {listed!r} in marketplace.json, {declared!r} in plugin.json")
                bad = 1
        if not bad:
            print(f"ok: {entry['name']} {entry['version']}")
    return bad


if __name__ == "__main__":
    sys.exit(main())
