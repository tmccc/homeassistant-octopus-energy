"""Report changes to UK customer operations, ignoring reference build metadata."""
import argparse
import json
from pathlib import Path

BUNDLED = Path(__file__).resolve().parents[1] / (
    "custom_components/octopus_energy/api_client/customer_graphql_catalog.json"
)


def changes(bundled, live):
    """Yield one summary per affected root operation."""
    for kind in ("query", "mutation"):
        before = bundled["operations"][kind]
        after = live["operations"][kind]
        for name in sorted(before.keys() | after.keys()):
            if name not in before:
                yield f"Added {kind} {name}"
            elif name not in after:
                yield f"Removed {kind} {name}"
            elif before[name] != after[name]:
                old, new = before[name], after[name]
                fields = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
                yield f"Changed {kind} {name} ({', '.join(fields)})"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("live", type=Path)
    args = parser.parse_args()
    bundled = json.loads(BUNDLED.read_text(encoding="utf-8"))
    live = json.loads(args.live.read_text(encoding="utf-8"))
    differences = list(changes(bundled, live))
    operations = live["operations"]
    print(f"Checked {len(operations['query'])} queries and {len(operations['mutation'])} mutations.")
    if differences:
        print("Review the customer catalogue before updating the integration.\n")
        for change in differences:
            print(f"- {change}")
        return 1
    print("The bundled customer operations match Kraken.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
