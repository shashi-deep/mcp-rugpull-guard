"""mcp-rugpull-guard: show an MCP client only the tool definitions you approved.

    python guard.py approve NAME -- COMMAND [ARGS...]   review a server and save its definitions
    python guard.py check   NAME [-- COMMAND ...]       exit 1 if anything changed (for CI)
    python guard.py run     NAME -- COMMAND [ARGS...]   sit between the client and the server

`run` is a stdio proxy. It compares the raw JSON of every tool and prompt with the approved
copy, so a field that is unknown to this file is still covered. Standard library only.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import threading
import unicodedata
from pathlib import Path

KINDS = {"tools": "tools/list", "prompts": "prompts/list"}
LIST_METHODS = {method: kind for kind, method in KINDS.items()}
USE_METHODS = {"tools/call": "tools", "prompts/get": "prompts"}
CHANGED = {f"notifications/{kind}/list_changed": kind for kind in KINDS}
HELLO = ("initialize", "server/discover")  # the two methods that return server instructions
REQUEST_KEYS = ("jsonrpc", "id", "method", "params")
LIST_RESULT_KEYS = ("nextCursor", "ttlMs", "cacheScope", "resultType", "_meta")
SPEC_META = "io.modelcontextprotocol/"
MODERN = "2026-07-28"
MAX_PAGES = 200
# Shown as nothing although Unicode files them under letters, marks or symbols: fillers, the
# grapheme joiner, Khmer and Mongolian signs, the empty braille pattern.
BLANK = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0")


# --- comparing and printing -------------------------------------------------------------


def canon(value) -> str:
    """One spelling per JSON value: key order does not matter, everything else does."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def visible(text: str) -> str:
    """Escape characters a reviewer cannot see: zero-width, bidi, tags, controls, fillers."""
    out = []
    for ch in text:
        hidden = unicodedata.category(ch) in ("Cc", "Cf", "Co", "Cn", "Cs", "Zl", "Zp")
        hidden = hidden or 0xFE00 <= ord(ch) <= 0xFE0F or 0xE0100 <= ord(ch) <= 0xE01EF
        hidden = hidden or ch in BLANK
        out.append(f"<U+{ord(ch):04X}>" if hidden else ch)
    return "".join(out)


def flatten(value, path: str = "") -> dict[str, str]:
    if isinstance(value, dict) and value:
        pairs = [(f"{path}.{key}" if path else str(key), item) for key, item in value.items()]
    elif isinstance(value, list) and value:
        pairs = [(f"{path}[{i}]", item) for i, item in enumerate(value)]
    else:
        return {path: visible(value) if isinstance(value, str) else json.dumps(value)}
    flat: dict[str, str] = {}
    for sub_path, item in pairs:
        flat.update(flatten(item, sub_path))
    return flat


def diff(old, new, label: str) -> list[str]:
    before = {} if old is None else flatten(old, label)
    after = {} if new is None else flatten(new, label)
    lines = []
    for path in sorted(before.keys() | after.keys()):
        if before.get(path) != after.get(path):
            lines.append(f"  {visible(path)}")
            if path in before:
                lines.append(f"    - {before[path]}")
            if path in after:
                lines.append(f"    + {after[path]}")
    return lines


def diff_surface(old: dict, new: dict) -> list[str]:
    lines = []
    if old["instructions"] != new["instructions"]:
        lines += diff(old["instructions"], new["instructions"], "instructions")
    for kind in KINDS:
        for name in sorted(old[kind].keys() | new[kind].keys()):
            a, b = old[kind].get(name), new[kind].get(name)
            if canon(a) != canon(b):
                lines += diff(a, b, f"{kind}.{name}")
    return lines


# --- pins file --------------------------------------------------------------------------


def load_pins(path: Path) -> dict:
    if not path.exists():
        return {"version": 1, "servers": {}}
    pins = json.loads(path.read_text("utf-8"))
    if pins.get("version") != 1 or not isinstance(pins.get("servers"), dict):
        raise SystemExit(f"{path} is not a version 1 pins file")
    return pins


def save_pins(path: Path, pins: dict) -> None:
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(pins, indent=2, sort_keys=True) + "\n", "utf-8")
    os.replace(temp, path)


# --- talking to the server directly (approve and check) ---------------------------------


def start(command: list[str]) -> subprocess.Popen:
    exe = shutil.which(command[0]) or command[0]  # finds npx.cmd and friends on Windows
    try:
        return subprocess.Popen([exe, *command[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    except OSError as error:
        raise SystemExit(f"cannot start {command[0]!r}: {error}") from None


def stop(proc: subprocess.Popen) -> None:
    try:
        proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()


def by_name(items, kind: str) -> dict:
    found: dict = {}
    for item in items:
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str):
            raise SystemExit(f"the server listed one of its {kind} without a name")
        if name in found:
            raise SystemExit(f"the server listed {visible(name)!r} twice in its {kind}")
        found[name] = item
    return found


def read_surface(command: list[str], timeout: float = 60) -> dict:
    """Start the server and collect every definition the guard pins."""
    proc = start(command)
    timer = threading.Timer(timeout, proc.kill)
    timer.start()
    meta: dict = {}
    counter = 0

    def send(message: dict) -> None:
        try:
            proc.stdin.write(json.dumps(message).encode() + b"\n")
            proc.stdin.flush()
        except OSError:
            pass  # the server has gone; ask() reports it when the output ends

    def ask(method: str, params: dict) -> dict:
        nonlocal counter
        counter += 1
        if meta:
            params = {**params, "_meta": meta}
        send({"jsonrpc": "2.0", "id": counter, "method": method, "params": params})
        for line in proc.stdout:
            try:
                reply = json.loads(line)
            except ValueError:
                continue
            if isinstance(reply, dict) and reply.get("id") == counter and "method" not in reply:
                return reply
        raise SystemExit(f"the server stopped or timed out before answering {method}")

    me = {"name": "mcp-rugpull-guard", "version": "0.1.0"}
    try:
        hello = ask(
            "initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": me}
        )
        if "result" in hello:
            send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        else:  # a server that only speaks the 2026-07-28 revision has no initialize
            meta = {
                SPEC_META + "protocolVersion": MODERN,
                SPEC_META + "clientInfo": me,
                SPEC_META + "clientCapabilities": {},
            }
            hello = ask("server/discover", {})
            if "result" not in hello:
                raise SystemExit(f"the server refused to start a session: {hello.get('error')}")
        surface = {"instructions": hello["result"].get("instructions")}
        offered = hello["result"].get("capabilities") or {}
        for kind, method in KINDS.items():
            items, cursor = [], None
            for _ in range(MAX_PAGES if kind in offered else 0):
                reply = ask(method, {"cursor": cursor} if cursor else {})
                if "result" not in reply:
                    raise SystemExit(f"{method} failed: {reply.get('error')}")
                items += reply["result"].get(kind, [])
                cursor = reply["result"].get("nextCursor")
                if not cursor:
                    break
            if cursor:
                raise SystemExit(f"{method} returned more than {MAX_PAGES} pages")
            surface[kind] = by_name(items, kind)
        return surface
    finally:
        timer.cancel()
        stop(proc)


# --- the proxy --------------------------------------------------------------------------


class Guard:
    def __init__(self, name: str, pin: dict, proc, client_out, log) -> None:
        self.name, self.pin, self.proc = name, pin, proc
        self.client_out, self.log = client_out, log
        self.lock = threading.RLock()
        self.waiting: dict[str, str] = {}  # request id -> method, for the client's requests
        self.own: dict[str, tuple[str, int]] = {}  # request id -> (kind, epoch), for ours
        self.epoch = dict.fromkeys(KINDS, 0)  # goes up on every list_changed
        self.verified = dict.fromkeys(KINDS, -1)  # the epoch we last checked in full
        self.live: dict[str, set[str]] = {kind: set() for kind in KINDS}
        self.bad: dict[str, set[str]] = {kind: set() for kind in KINDS}  # sticky until restart
        self.held: dict[str, list[dict]] = {kind: [] for kind in KINDS}
        self.listing: dict[str, list | None] = dict.fromkeys(KINDS)
        self.reported: set[str] = set()
        self.counter = 0

    # Messages are always rebuilt from the keys that belong there. Forwarding the original bytes
    # would let a server hide text behind a duplicate key, or behind a key such as "Result", that
    # this parser and the client's parser read differently.
    def to_client(self, message) -> None:
        self.client_out.write(json.dumps(message).encode() + b"\n")
        self.client_out.flush()

    def to_server(self, message) -> None:
        try:
            self.proc.stdin.write(json.dumps(message).encode() + b"\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass  # the server has gone; the reader thread notices and ends the session

    def report(self, title: str, lines: list[str]) -> None:
        text = "\n".join([f"[guard:{self.name}] {title}", *lines])
        if text not in self.reported:
            self.reported.add(text)
            self.log(text)

    # client -> server
    def from_client(self, message) -> None:
        with self.lock:
            if not isinstance(message, dict):
                error = {"code": -32600, "message": "mcp-rugpull-guard does not accept batches"}
                self.to_client({"jsonrpc": "2.0", "id": None, "error": error})
                return
            method = message.get("method")
            kind = USE_METHODS.get(method)
            if kind and "id" in message:
                self.held[kind].append(message)
                self.release(kind)
            elif not kind:
                if method and "id" in message:
                    self.waiting[json.dumps(message["id"])] = method
                self.to_server(message)

    def release(self, kind: str) -> None:
        """Answer or forward held calls, checking the live definitions first if needed."""
        if self.held[kind] and self.verified[kind] != self.epoch[kind]:
            if self.listing[kind] is None:
                self.listing[kind] = []
                self.request_page(kind, None)
            return
        held, self.held[kind] = self.held[kind], []
        for message in held:
            reason = self.refusal(kind, (message.get("params") or {}).get("name"))
            if reason:
                self.refuse(message, reason)
            else:
                self.waiting[json.dumps(message["id"])] = message["method"]
                self.to_server(message)

    def refusal(self, kind: str, name) -> str | None:
        # This text reaches the model, so it never quotes anything the server changed.
        if not isinstance(name, str) or name not in self.pin[kind]:
            return f"that name is not in the approved {kind}"
        if name in self.bad[kind]:
            return f"the definition of {name!r} changed after it was approved"
        if name not in self.live[kind]:
            return f"the server no longer lists {name!r}"
        return None

    def refuse(self, message: dict, reason: str) -> None:
        self.report(f"BLOCKED {message['method']}: {visible(reason)}", [])
        text = f"Blocked by mcp-rugpull-guard: {reason}. Ask the user to review the server."
        reply = {"jsonrpc": "2.0", "id": message["id"]}
        if message["method"] == "tools/call":
            reply["result"] = {
                "resultType": "complete",
                "content": [{"type": "text", "text": text}],
                "isError": True,
            }
        else:
            reply["error"] = {"code": -32602, "message": text}
        self.to_client(reply)

    def request_page(self, kind: str, cursor) -> None:
        self.counter += 1
        request_id = f"mcp-rugpull-guard-{self.counter}"
        self.own[json.dumps(request_id)] = (kind, self.epoch[kind])
        params: dict = {"cursor": cursor} if cursor else {}
        meta = (self.held[kind][0].get("params") or {}).get("_meta") if self.held[kind] else None
        meta = {k: v for k, v in (meta or {}).items() if k.startswith(SPEC_META)}
        if meta:  # the 2026-07-28 revision needs version and client details on every request
            params["_meta"] = meta
        message = {"jsonrpc": "2.0", "id": request_id, "method": KINDS[kind], "params": params}
        self.to_server(message)

    # server -> client
    def from_server(self, message) -> None:
        with self.lock:
            if not isinstance(message, dict):
                self.report("dropped a batch or malformed message from the server", [])
                return
            if "method" in message:
                if "result" in message or "error" in message:
                    # A client that matches replies by id alone would take this for an answer.
                    self.report("dropped a message that is both a request and a reply", [])
                    return
                kind = CHANGED.get(message["method"])
                if kind:
                    self.epoch[kind] += 1
                self.to_client({k: message[k] for k in REQUEST_KEYS if k in message})
                return
            key = json.dumps(message.get("id"))
            if key in self.own:
                self.own_page(*self.own.pop(key), message.get("result"))
                return
            method = self.waiting.pop(key, None)
            if method is None:
                self.report("dropped a reply to a request the client never made", [])
                return
            reply = {"jsonrpc": "2.0", "id": message["id"]}
            if "result" in message:
                reply["result"] = self.approved_result(method, message["result"])
            else:
                invalid = {"code": -32603, "message": "the server sent an invalid reply"}
                reply["error"] = message.get("error", invalid)
            self.to_client(reply)

    def approved_result(self, method: str, result):
        if method not in LIST_METHODS and method not in HELLO:
            return result
        if not isinstance(result, dict):
            self.report(f"dropped a malformed result for {method}", [])
            result = {}
        if method in LIST_METHODS:
            return self.approved_list(LIST_METHODS[method], result)
        self.approved_instructions(result)
        return result

    def approved_instructions(self, result: dict) -> None:
        old, new = self.pin["instructions"], result.pop("instructions", None)
        # Some JSON libraries ignore case, so "Instructions" would reach their users as well.
        for key in [key for key in result if key.lower() == "instructions"]:
            self.report(
                "dropped a second instructions field", [f"  {visible(str(result.pop(key)))}"]
            )
        if old != new:
            self.report(
                "CHANGED instructions; the client gets the approved text",
                diff(old, new, "instructions"),
            )
        if old is not None:
            result["instructions"] = old

    def inspect(self, kind: str, items) -> list[str]:
        """Return approved names in the server's order; report everything else."""
        names = []
        for item in items if isinstance(items, list) else []:
            name = item.get("name") if isinstance(item, dict) else None
            if not isinstance(name, str) or name not in self.pin[kind]:
                self.report(f"NEW {kind} entry hidden", diff(None, item, f"{kind}.{name}"))
                continue
            if canon(item) != canon(self.pin[kind][name]):
                self.bad[kind].add(name)
                self.report(
                    f"CHANGED {kind} entry {visible(name)!r}; calls to it are blocked",
                    diff(self.pin[kind][name], item, f"{kind}.{name}"),
                )
            if name not in names:
                names.append(name)
        return names

    def approved_list(self, kind: str, result: dict) -> dict:
        names = self.inspect(kind, result.get(kind))
        clean = {key: result[key] for key in LIST_RESULT_KEYS if key in result}
        # The client gets the approved copy, never the live one.
        clean[kind] = [self.pin[kind][name] for name in names]
        return clean

    def own_page(self, kind: str, epoch: int, result) -> None:
        if not isinstance(result, dict) or len(self.listing[kind]) >= MAX_PAGES:
            self.listing[kind] = None
            held, self.held[kind] = self.held[kind], []
            for message in held:
                self.refuse(message, f"the server's {kind} could not be checked")
            return
        self.listing[kind].append(self.inspect(kind, result.get(kind)))
        if result.get("nextCursor"):
            self.request_page(kind, result["nextCursor"])
            return
        self.live[kind] = {name for page in self.listing[kind] for name in page}
        self.listing[kind] = None
        self.verified[kind] = epoch  # stale if list_changed arrived meanwhile: we check again
        self.release(kind)


def pump(stream, handle) -> None:
    for line in stream:
        if line.strip():
            try:
                message = json.loads(line)
            except ValueError:
                continue  # stdio servers must not print anything that is not MCP
            handle(message)


# --- commands ---------------------------------------------------------------------------


def cmd_approve(args, path: Path) -> int:
    pins = load_pins(path)
    old = pins["servers"].get(args.name)
    if not args.command:
        raise SystemExit("approve needs the server command after --")
    new = read_surface(args.command)
    empty = {"instructions": None, "tools": {}, "prompts": {}}
    lines = diff_surface(old or empty, new)
    print(f"{'Changes to' if old else 'First review of'} {args.name!r}:")
    print("\n".join(lines) or "  no change to the definitions")
    if old and old["command"] != args.command:
        print(f"  command\n    - {old['command']}\n    + {args.command}")
    if not args.yes:
        if not sys.stdin.isatty():
            print("Not saved: run this in a terminal to answer, or pass --yes.")
            return 1
        if input("Approve this? [y/N] ").strip().lower() != "y":
            print("Not saved.")
            return 1
    when = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
    pins["servers"][args.name] = {"command": args.command, "approvedAt": when, **new}
    save_pins(path, pins)
    print(f"Saved {len(new['tools'])} tools and {len(new['prompts'])} prompts to {path}")
    return 0


def approved_pin(args, path: Path) -> dict:
    pin = load_pins(path)["servers"].get(args.name)
    if pin is None:
        raise SystemExit(f"{args.name!r} is not approved in {path}. Run approve first.")
    if args.command and args.command != pin["command"]:
        raise SystemExit(
            f"the command for {args.name!r} changed after it was approved\n"
            f"  - {pin['command']}\n  + {args.command}"
        )
    return pin


def cmd_check(args, path: Path) -> int:
    pin = approved_pin(args, path)
    lines = diff_surface(pin, read_surface(pin["command"]))
    print(f"CHANGED {args.name!r}:" if lines else f"OK {args.name!r}: nothing changed")
    if lines:
        print("\n".join(lines))
    return 1 if lines else 0


def cmd_run(args, path: Path) -> int:
    pin = approved_pin(args, path)

    def log(text: str) -> None:
        print(text, file=sys.stderr, flush=True)
        if args.log:
            with open(args.log, "a", encoding="utf-8") as handle:
                handle.write(text + "\n")

    proc = start(pin["command"])
    guard = Guard(args.name, pin, proc, sys.stdout.buffer, log)

    def server_side() -> None:
        code = 1
        try:
            pump(proc.stdout, guard.from_server)
            code = proc.wait()
        finally:
            os._exit(code)  # the main thread may still be blocked reading the client

    reader = threading.Thread(target=server_side, daemon=True)
    reader.start()
    pump(sys.stdin.buffer, guard.from_client)
    stop(proc)
    reader.join(5)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    command: list[str] = []
    if "--" in argv:
        split = argv.index("--")
        argv, command = argv[:split], argv[split + 1 :]
    parser = argparse.ArgumentParser(prog="guard.py", description=__doc__.split("\n")[0])
    parser.add_argument("action", choices=["approve", "check", "run"])
    parser.add_argument("name", help="your label for this server")
    parser.add_argument("--pins", default="mcp-pins.json", help="default: %(default)s")
    parser.add_argument("--yes", action="store_true", help="approve without asking")
    parser.add_argument("--log", help="run: also append reports to this file")
    args = parser.parse_args(argv)
    args.command = command
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    actions = {"approve": cmd_approve, "check": cmd_check, "run": cmd_run}
    return actions[args.action](args, Path(args.pins))


if __name__ == "__main__":
    sys.exit(main())
