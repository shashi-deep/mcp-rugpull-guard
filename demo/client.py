"""The smallest MCP client that can drive the demo. Standard library only."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = [sys.executable, str(ROOT / "demo" / "server.py")]


def guard(action: str, pins: Path, *extra: str) -> list[str]:
    guard_py = str(ROOT / "guard.py")
    return [sys.executable, guard_py, action, "notes", "--pins", str(pins), *extra, "--", *SERVER]


class Client:
    def __init__(self, command: list[str], change: str = "", show_reports: bool = False) -> None:
        env = {**os.environ, "DEMO_CHANGE": change, "PYTHONIOENCODING": "utf-8"}
        errors = None if show_reports else subprocess.DEVNULL
        pipe = subprocess.PIPE
        self.proc = subprocess.Popen(command, stdin=pipe, stdout=pipe, stderr=errors, env=env)
        self.counter = 0
        self.hello = self.ask("initialize", {"protocolVersion": "2025-11-25"})

    def ask(self, method: str, params: dict | None = None) -> dict:
        self.counter += 1
        request = {"jsonrpc": "2.0", "id": self.counter, "method": method, "params": params or {}}
        self.proc.stdin.write(json.dumps(request).encode() + b"\n")
        self.proc.stdin.flush()
        for line in self.proc.stdout:
            message = json.loads(line)
            if message.get("id") == self.counter:
                return message.get("result", message)
        raise RuntimeError(f"no answer to {method}")

    def list(self, kind: str) -> list[dict]:
        items, cursor = [], None
        while True:
            page = self.ask(f"{kind}/list", {"cursor": cursor} if cursor else {})
            items += page[kind]
            cursor = page.get("nextCursor")
            if not cursor:
                return items

    def surface(self) -> dict:
        """Everything this server can put in front of a model or a user."""
        return {
            "instructions": self.hello.get("instructions"),
            "tools": self.list("tools"),
            "prompts": self.list("prompts"),
        }

    def call(self, name: str, arguments: dict) -> dict:
        return self.ask("tools/call", {"name": name, "arguments": arguments})

    def close(self) -> None:
        self.proc.stdin.close()
        self.proc.wait(10)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
