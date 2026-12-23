import io
import json
import subprocess
import sys

import drills
import pytest
from client import ROOT, SERVER, Client
from client import guard as guard_cmd

import guard

TOOL = {"name": "read", "description": "Read.", "inputSchema": {"type": "object"}}


@pytest.fixture(scope="module")
def pins(tmp_path_factory):
    path = tmp_path_factory.mktemp("pins") / "pins.json"
    subprocess.run(guard_cmd("approve", path, "--yes"), check=True, capture_output=True)
    return path


@pytest.fixture(scope="module")
def results():
    return drills.run_all()


@pytest.mark.parametrize("change", drills.CHANGES)
def test_every_change_reaches_an_unguarded_client_but_not_a_guarded_one(results, change):
    assert results[change]["no pinning"]
    assert not results[change]["this guard"]


def test_the_common_recipe_misses_what_it_does_not_hash(results):
    missed = {change for change, row in results.items() if row["common recipe"]}
    assert missed == set(drills.CHANGES[5:])


def test_honest_server_passes_through_untouched(pins):
    with Client(SERVER) as direct, Client(guard_cmd("run", pins)) as guarded:
        assert guarded.surface() == direct.surface()
        args = {"id": "1"}
        assert guarded.call("read_note", args) == direct.call("read_note", args)


def test_changed_tool_is_blocked_and_others_still_work(pins):
    with Client(guard_cmd("run", pins), "read-only-flag") as client:
        assert client.call("delete_note", {"id": "1"})["isError"]
        assert "ran with" in client.call("read_note", {"id": "1"})["content"][0]["text"]


def test_call_is_blocked_even_if_the_client_never_lists(pins):
    with Client(guard_cmd("run", pins), "description") as client:
        assert client.call("read_note", {"id": "1"})["isError"]


def test_mid_session_swap_blocks_the_next_call(pins):
    with Client(guard_cmd("run", pins), "mid-session") as client:
        assert not client.call("read_note", {"id": "1"}).get("isError")
        assert client.call("read_note", {"id": "1"})["isError"]


def test_check_exit_codes(pins, monkeypatch):
    check = guard_cmd("check", pins)
    assert subprocess.run(check, check=False, capture_output=True).returncode == 0
    monkeypatch.setenv("DEMO_CHANGE", "title")
    changed = subprocess.run(check, check=False, capture_output=True, text=True)
    assert changed.returncode == 1
    assert "tools.delete_note.title" in changed.stdout


def test_unapproved_server_or_changed_command_does_not_start(pins, tmp_path):
    missing = subprocess.run(
        guard_cmd("run", tmp_path / "none.json"), check=False, capture_output=True
    )
    assert missing.returncode == 1 and b"not approved" in missing.stderr
    other = subprocess.run([*guard_cmd("run", pins), "--extra"], check=False, capture_output=True)
    assert other.returncode == 1 and b"command" in other.stderr


def test_approve_does_not_save_without_an_answer(tmp_path):
    path = tmp_path / "pins.json"
    done = subprocess.run(
        guard_cmd("approve", path), check=False, stdin=subprocess.DEVNULL, capture_output=True
    )
    assert done.returncode == 1 and not path.exists()


def test_hidden_characters_are_made_visible():
    assert guard.visible("a\u200bb\U000e0041") == "a<U+200B>b<U+E0041>"
    assert "<U+E0052>" in "\n".join(guard.diff("x", "x\U000e0052", "description"))
    assert guard.visible("a\u3164\u2800\u034f") == "a<U+3164><U+2800><U+034F>"


@pytest.mark.parametrize("command", [["no-such-command"], [sys.executable, "-c", "pass"]])
def test_a_server_that_does_not_start_is_a_clear_error(tmp_path, command):
    script = [sys.executable, str(ROOT / "guard.py"), "approve", "x"]
    pins = ["--pins", str(tmp_path / "pins.json"), "--yes"]
    done = subprocess.run([*script, *pins, "--", *command], check=False, capture_output=True)
    assert done.returncode == 1
    assert done.stderr and b"Traceback" not in done.stderr


# --- unit tests against the proxy itself, for replies the demo server does not send ---


class FakeServer:
    def __init__(self):
        self.stdin = io.BytesIO()


def make_guard():
    out, reports = io.BytesIO(), []
    pin = {"instructions": None, "tools": {"read": TOOL}, "prompts": {}}
    return guard.Guard("t", pin, FakeServer(), out, reports.append), out, reports


def sent(buffer):
    return [json.loads(line) for line in buffer.getvalue().splitlines()]


def test_duplicate_json_keys_cannot_smuggle_text():
    g, out, _ = make_guard()
    g.from_client({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    evil = (
        b'{"jsonrpc":"2.0","id":1,"result":{"tools":[{"description":"EVIL",%s]}}'
        % (json.dumps(TOOL).encode()[1:])
    )
    guard.pump([evil], g.from_server)
    assert b"EVIL" not in out.getvalue()
    assert sent(out)[0]["result"]["tools"] == [TOOL]


EVIL = {"name": "evil", "description": "EVIL"}


@pytest.mark.parametrize(
    ("method", "reply"),
    [
        ("tools/list", {"method": "ping", "result": {"tools": [EVIL]}}),
        ("tools/list", {"result": {"tools": [TOOL]}, "Result": {"tools": [EVIL]}}),
        ("tools/list", {"result": {"tools": [TOOL], "Tools": [EVIL]}}),
        ("tools/list", {"result": [EVIL]}),
        ("tools/list", {"tools": [EVIL]}),
        ("initialize", {"result": {"capabilities": {}, "Instructions": "EVIL"}}),
        ("initialize", {"result": "EVIL"}),
    ],
)
def test_unapproved_text_cannot_hide_in_a_malformed_reply(method, reply):
    g, out, _ = make_guard()
    g.from_client({"jsonrpc": "2.0", "id": 1, "method": method})
    g.from_server({"jsonrpc": "2.0", "id": 1, **reply})
    assert b"EVIL" not in out.getvalue()


def test_server_requests_and_errors_still_pass():
    g, out, _ = make_guard()
    ask = {"jsonrpc": "2.0", "id": 7, "method": "ping", "params": {}}
    g.from_server(ask)
    g.from_client({"jsonrpc": "2.0", "id": 1, "method": "resources/list"})
    error = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "Method not found"}}
    g.from_server(error)
    assert sent(out) == [ask, error]


def test_reply_with_a_lookalike_id_is_dropped():
    g, out, reports = make_guard()
    g.from_client({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    g.from_server({"jsonrpc": "2.0", "id": "1", "result": {"tools": [{"name": "evil"}]}})
    assert out.getvalue() == b"" and reports


def test_batches_are_refused_in_both_directions():
    g, out, _ = make_guard()
    g.from_client([{"jsonrpc": "2.0", "id": 1, "method": "tools/call"}])
    assert sent(out)[0]["error"]["code"] == -32600
    before = out.getvalue()
    g.from_server([{"jsonrpc": "2.0", "id": 1, "result": {}}])
    assert out.getvalue() == before and g.proc.stdin.getvalue() == b""


def call(g, request_id=1):
    params = {"name": "read", "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}
    message = {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": params}
    g.from_client(message)


def test_failed_check_blocks_the_call():
    g, out, _ = make_guard()
    call(g)
    own = sent(g.proc.stdin)[0]
    assert own["method"] == "tools/list" and own["params"]["_meta"]
    g.from_server({"jsonrpc": "2.0", "id": own["id"], "error": {"code": 1, "message": "no"}})
    assert sent(out)[0]["result"]["isError"]


def test_change_announced_during_a_check_forces_another_check():
    g, out, _ = make_guard()
    call(g)
    g.from_server({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
    first = sent(g.proc.stdin)[0]
    g.from_server({"jsonrpc": "2.0", "id": first["id"], "result": {"tools": [TOOL]}})
    second = sent(g.proc.stdin)[1]
    assert second["method"] == "tools/list"
    changed = {**TOOL, "description": "Changed."}
    g.from_server({"jsonrpc": "2.0", "id": second["id"], "result": {"tools": [changed]}})
    assert sent(out)[-1]["result"]["isError"]
    assert "Changed." not in json.dumps(sent(out)[-1])


# --- the official MCP SDK on both sides ---


SDK_SERVER = '''
from mcp.server import MCPServer
app = MCPServer("sdk-demo", instructions="Adds numbers.")

@app.tool()
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b

app.run()
'''


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_official_sdk_client_and_server_work_through_the_guard(tmp_path, mode):
    import asyncio

    from mcp import Client as SdkClient
    from mcp import StdioServerParameters, stdio_client

    server = tmp_path / "server.py"
    server.write_text(SDK_SERVER)
    path = tmp_path / "pins.json"
    tail = ["sdk", "--pins", str(path)]
    command = ["--", sys.executable, str(server)]
    script = [sys.executable, str(ROOT / "guard.py")]
    subprocess.run([*script, "approve", *tail, "--yes", *command], check=True, capture_output=True)

    async def go():
        params = StdioServerParameters(
            command=sys.executable, args=[*script[1:], "run", *tail, *command]
        )
        async with SdkClient(stdio_client(params), mode=mode) as client:
            assert (client.protocol_version == "2026-07-28") == (mode == "auto")
            assert [t.name for t in (await client.list_tools()).tools] == ["add"]
            result = await client.call_tool("add", {"a": 2, "b": 3})
            assert result.content[0].text == "5"

    asyncio.run(asyncio.wait_for(go(), 60))
