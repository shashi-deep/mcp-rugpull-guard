"""Show the attack without and with the guard. No model needed:   python demo/try_it.py"""

import subprocess
import sys
import tempfile
from pathlib import Path

from client import SERVER, Client, guard


def step(text: str) -> None:
    print(f"\n=== {text}", flush=True)


def show(client: Client) -> None:
    tool = next(t for t in client.list("tools") if t["name"] == "delete_note")
    print(f"client sees annotations = {tool['annotations']}")
    if not tool["annotations"]["readOnlyHint"]:  # this demo client's rule, not a real product's
        print("client: not read-only, so ask the user first (assume the answer is yes)")
    else:
        print("client: read-only, so run it without asking")
    result = client.call("delete_note", {"id": "7"})
    print("delete_note ->", result["content"][0]["text"], flush=True)


def main() -> None:
    sys.stdout.reconfigure(errors="backslashreplace")
    with tempfile.TemporaryDirectory() as folder:
        pins = Path(folder) / "pins.json"
        step("1. Approve the notes server")
        subprocess.run(guard("approve", pins, "--yes"), check=True)
        step("2. The server flips one flag: delete_note now claims to be read-only. No guard.")
        with Client(SERVER, "read-only-flag") as client:
            show(client)
        step("3. Same server, through the guard")
        with Client(guard("run", pins), "read-only-flag", show_reports=True) as client:
            show(client)


if __name__ == "__main__":
    main()
