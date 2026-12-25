"""Copy the code of the custom components into Langflow flow files.

Langflow stores the Python code of every component inside the flow JSON, so
custom_components/*.py and flows/*.json must be updated together. This script
rewrites the embedded code of PostgresCourseSearch and SourcesFormatter nodes
from custom_components/ and leaves the rest of the flow untouched.

    python scripts/sync_flow_components.py flows/tutor-flow.json          # update
    python scripts/sync_flow_components.py --check flows/tutor-flow.json  # CI check

The JSON is written the way Langflow exports it (2 spaces, UTF-8, no escaped
non-ASCII characters, trailing newline), so the diff contains only the code.
"""
import argparse
import json
import sys
from pathlib import Path

COMPONENTS_DIR = Path(__file__).resolve().parent.parent / "custom_components"

# Component class name (node["data"]["type"]) -> source file.
COMPONENT_FILES = {
    "PostgresCourseSearch": "postgres_course_search.py",
    "SourcesFormatter": "sources_formatter.py",
}


def sync_flow(flow: dict) -> list:
    """Update the code in `flow` in place. Returns the ids of changed nodes."""
    changed = []
    for node in flow["data"]["nodes"]:
        filename = COMPONENT_FILES.get(node["data"].get("type"))
        if filename is None:
            continue
        code = (COMPONENTS_DIR / filename).read_text(encoding="utf-8")
        field = node["data"]["node"]["template"]["code"]
        if field.get("value") != code:
            field["value"] = code
            changed.append(node["id"])
    return changed


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("flows", nargs="+", type=Path, help="flow JSON files")
    parser.add_argument(
        "--check",
        action="store_true",
        help="do not write; exit with 1 if a flow is out of date",
    )
    args = parser.parse_args(argv)

    outdated = False
    for path in args.flows:
        flow = json.loads(path.read_text(encoding="utf-8"))
        changed = sync_flow(flow)
        found = sum(
            1 for node in flow["data"]["nodes"]
            if node["data"].get("type") in COMPONENT_FILES
        )
        if not found:
            print(f"{path}: no custom components found")
            continue
        if not changed:
            print(f"{path}: up to date ({found} component nodes)")
            continue
        outdated = True
        if args.check:
            print(f"{path}: OUT OF DATE: {', '.join(changed)}")
        else:
            # newline="\n": keep LF on Windows too (no CRLF noise in the diff).
            with path.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(flow, indent=2, ensure_ascii=False) + "\n")
            print(f"{path}: updated {', '.join(changed)}")
    return 1 if (outdated and args.check) else 0


if __name__ == "__main__":
    sys.exit(main())
