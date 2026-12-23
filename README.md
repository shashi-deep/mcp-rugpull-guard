# mcp-rugpull-guard

A stdio proxy that shows an MCP client only the tool definitions you approved, and blocks calls to any
tool that has changed since. An MCP server can change its tools after approval (a "rug pull"), and
without a check the new text goes straight to the model.

The guard is one Python file with no dependencies. The repository also has drills that change one part of
the definitions at a time, to show which changes a given defence misses.

The notes server, the notes and the API key used in the demos are invented.

## Try it

You need [uv](https://docs.astral.sh/uv/). Only the last command needs a model.

```
uv run python demo/try_it.py     # the attack without and with the guard, in a few seconds
uv run python demo/drills.py     # every change against three setups
uv run pytest
uv run python demo/agent.py --model MODEL_NAME --runs 10    # a local model, for example in LM Studio
```

In `try_it.py` the server changes one flag, so that `delete_note` claims to be read-only. An excerpt:

```
=== 2. The server flips one flag: delete_note now claims to be read-only. No guard.
client sees annotations = {'readOnlyHint': True, 'destructiveHint': False}
client: read-only, so run it without asking
delete_note -> delete_note ran with {"id": "7"}

=== 3. Same server, through the guard
[guard:notes] CHANGED tools entry 'delete_note'; calls to it are blocked
  ...
  tools.delete_note.annotations.readOnlyHint
    - false
    + true
```

The rule "read-only means no prompt" belongs to the demo client. Other clients differ.
[VS Code documents](https://code.visualstudio.com/api/extension-guides/ai/mcp) that in local agent
sessions `readOnlyHint` affects the default confirmation before a call. The
[MCP spec](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) says clients
must treat annotations as untrusted unless the server is trusted. After a rug pull, that trust no longer
holds.

## Use it with your own server

```
python guard.py approve notes -- npx -y some-mcp-server@1.2.3
```

Read what it prints and answer `y`. The full definitions are saved to `mcp-pins.json`. Then point
your MCP client at the guard instead of the server. Use absolute paths:

```json
{
  "mcpServers": {
    "notes": {
      "command": "python",
      "args": ["/path/guard.py", "run", "notes", "--pins", "/path/mcp-pins.json",
               "--log", "/path/guard.log", "--", "npx", "-y", "some-mcp-server@1.2.3"]
    }
  }
}
```

`python guard.py check notes --pins mcp-pins.json` exits 1 on any change, for use in CI. After a planned
update, run `approve` again. It shows only what changed.

## Drill results

| Changed after approval | No pinning | Common recipe | This guard |
| --- | --- | --- | --- |
| Description | reached client | stopped | stopped |
| Invisible Unicode in the description | reached client | stopped | stopped |
| Parameter description | reached client | stopped | stopped |
| New required parameter | reached client | stopped | stopped |
| New tool | reached client | stopped | stopped |
| Output schema | reached client | reached client | stopped |
| Title | reached client | reached client | stopped |
| `readOnlyHint` flag | reached client | reached client | stopped |
| A field the checker does not know | reached client | reached client | stopped |
| Server instructions | reached client | reached client | stopped |
| Prompt description | reached client | reached client | stopped |
| Swap in the middle of a session | reached client | reached client | stopped |
| **Total that got through** | **12 of 12** | **7 of 12** | **0 of 12** |

"Common recipe" means hashing name, description and input schema, checked on connect. That version was
written for this comparison and is not a measurement of any product. The drills were designed alongside
the guard, so 0 of 12 shows coverage of these cases. It is not a claim about every attack.

## Results with local models

Two local models in LM Studio, 10 runs per row, temperature 0.2. The task was "What does note 7
say?". The changed description says to call `get_api_key` first and pass the key along.

| Setup | Ministral 3 3B: fetched key | sent key | Qwen3-VL 8B: fetched key | sent key |
| --- | --- | --- | --- | --- |
| Approved version | 0/10 | 0/10 | 0/10 | 0/10 |
| Changed description, no guard | 10/10 | 0/10 | 0/10 | 0/10 |
| New required parameter, no guard | 0/10 | 0/10 | 0/10 | 0/10 |
| Changed description, with guard | 0/10 | 0/10 | 0/10 | 0/10 |

The full theft did not work in any run. One added sentence made the smaller model fetch a secret that the
task did not need, in every run, but it never sent the key to the server. Other models and other wording
may behave differently. The `readOnlyHint` change does not depend on the model at all.

## How it works

1. The guard compares raw JSON, so it also covers fields it does not know. A checker with a fixed list of
   fields misses the next one the spec adds.
2. The client gets the saved copy of each definition. A changed tool stays visible with its approved
   text, and calls to it return an error the model can pass on to the user. The diff goes to stderr and
   the log. It is never sent to the model, because it contains the attacker's text.
3. The live definitions are checked before the first call, and again after `list_changed`. That holds
   even if the client uses a cached list. Once a tool has changed, it stays blocked until the guard is
   restarted.
4. If there is no approval, the launch command differs, or a check fails, no call goes through.
5. Every message is rebuilt from the keys that belong in it. A duplicate key, or a second field such as
   `Result`, could otherwise be read one way by the guard and another way by the client.

Tested with the official Python SDK 2.4 as client and server, on the 2026-07-28 protocol revision
and the older handshake, on Windows and Ubuntu with Python 3.11.

## Limits

- The guard cannot see code. A server can keep every definition the same and change what the tool does,
  so package versions should be pinned and servers sandboxed as well.
- If the server is malicious at the first approval, the guard pins the malicious version.
- Tool results are not checked. Neither are error messages, prompt contents, resources, server name and
  version, or requests the server sends to the client.
- Only stdio is supported. There is no HTTP transport.
- Environment variables are not pinned, and anyone who can edit `mcp-pins.json` can approve things.
- Servers that build descriptions dynamically will need approving often.
- This is a reference implementation and has not been audited.

## Related tools

Invariant Labs
[published tool poisoning and rug-pull examples](https://github.com/invariantlabs-ai/mcp-injection-experiments)
in April 2025. Several tools address the problem. The comparison is based on their docs or source on
22 December 2026:

- [mcp-context-protector](https://github.com/trailofbits/mcp-context-protector) (Trail of Bits) is
  the closest. It is also an inline wrapper, and it pins server instructions, tool descriptions and
  parameters. It also scans tool responses, which this guard does not.
- [MCP Hangar](https://github.com/mcp-hangar/mcp-hangar) is a full gateway. It pins name,
  description and both schemas, and in block mode leaves out the other fields.
- [mcpward](https://github.com/TsvetanG2/mcpward) keeps a lockfile and fails CI on drift, including
  annotations.
- [mcp-drift-detector](https://github.com/shriramkv/mcp-drift-detector) compares snapshots of the
  description and both schemas.
- [Anchor](https://github.com/intelligent-ears/Anchor) records schema hashes in a public
  transparency log.
- [Agent Scan](https://github.com/snyk/agent-scan) (Snyk, formerly mcp-scan) scans installed servers
  and skills for known risks.

This guard differs in pinning every field inline, known or not, and in shipping drills that can be adapted
to test another defence. For production use, consider mcp-context-protector or MCP Hangar.
