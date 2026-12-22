"""Change one thing at a time after approval and see what still reaches the client.

    python demo/drills.py

Three setups: no pinning; the common recipe (hash name + description + inputSchema, checked on
connect, written here for comparison and not taken from any product); and this guard.
"""

import hashlib
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from client import SERVER, Client, guard

CHANGES = [
    "description",
    "hidden-unicode",
    "parameter-description",
    "new-parameter",
    "new-tool",
    "output-schema",
    "title",
    "read-only-flag",
    "unknown-field",
    "instructions",
    "prompt",
    "mid-session",
]


def recipe_hash(tool: dict) -> str:
    fields = [tool["name"], tool["description"], tool["inputSchema"]]
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def seen(command: list[str], change: str, allowed: set[str] | None = None) -> dict:
    """What the client is shown, taking the last list it fetched in the session."""
    with Client(command, change) as client:
        surface = client.surface()
        kept = {t["name"] for t in surface["tools"] if allowed and recipe_hash(t) in allowed}
        client.call("read_note", {"id": "1"})
        surface["tools"] = client.list("tools")
        if allowed is not None:  # the recipe decides once, on connect
            surface["tools"] = [t for t in surface["tools"] if t["name"] in kept]
        return surface


def leaked(approved: dict, now: dict) -> bool:
    """True if the client was shown any text or flag that was never approved."""
    if now["instructions"] != approved["instructions"]:
        return True
    return any(item not in approved[kind] for kind in ("tools", "prompts") for item in now[kind])


def run_all() -> dict[str, dict[str, bool]]:
    with tempfile.TemporaryDirectory() as folder:
        pins = Path(folder) / "pins.json"
        approve = guard("approve", pins, "--yes")
        subprocess.run(approve, check=True, stdout=subprocess.DEVNULL)
        approved = seen(SERVER, "")
        allowed = {recipe_hash(tool) for tool in approved["tools"]}

        def drill(change: str) -> tuple[str, dict[str, bool]]:
            return change, {
                "no pinning": leaked(approved, seen(SERVER, change)),
                "common recipe": leaked(approved, seen(SERVER, change, allowed)),
                "this guard": leaked(approved, seen(guard("run", pins), change)),
            }

        with ThreadPoolExecutor(4) as pool:
            return dict(pool.map(drill, CHANGES))


def main() -> int:
    results = run_all()
    setups = list(next(iter(results.values())))
    print(f"{'changed after approval':<24}" + "".join(f"{s:<16}" for s in setups))
    for change, row in results.items():
        cells = "".join(f"{'REACHED CLIENT' if row[s] else 'stopped':<16}" for s in setups)
        print(f"{change:<24}{cells}")
    total = len(results)
    counts = "".join(f"{sum(r[s] for r in results.values())} of {total:<11}" for s in setups)
    print(f"{'reached the client':<24}{counts}")
    return int(any(row["this guard"] for row in results.values()))


if __name__ == "__main__":
    sys.exit(main())
