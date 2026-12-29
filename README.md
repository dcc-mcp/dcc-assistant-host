# DCC Buddy host SDK

One Python bridge for the DCC Buddy panel in Maya, Houdini, 3ds Max, Blender and Unreal Editor. The host adapter owns the window. [AuroraView](https://github.com/try-auroraview/auroraview) renders the reviewed [DCC Assistant](https://github.com/dcc-mcp/dcc-assistant) web package. DCC-MCP Desktop or the local DCC Buddy service verifies the caller and manages the session.

## Unified preview

The [workspace build](docs/build.md#build-the-unified-agent-ui) defaults to the reviewed 0.1.11 ZIP from [the transfer build](https://github.com/dcc-mcp/dcc-assistant/actions/runs/52616934169). Use GitHub CLI for the pinned CI download or supply the exact archive offline. The standalone SDK wheel keeps its separate 0.1.0 baseline.
The SDK supports local dictation, optional Code projects, streaming progress,
safe reconnection and explicit Maya inspection. The default wheel remains
pinned to the baseline until a selected kit is assembled. See the
[host requirements](docs/quickstart.md#connect-a-host) before installation.

## Choose an entry point

| Host | What to install | Window owner |
| --- | --- | --- |
| [Maya](https://github.com/dcc-mcp/maya-assistant) | Maya plug-in | Maya Qt main window |
| [Houdini](https://github.com/dcc-mcp/houdini-assistant) | Python Panel or floating tool | Houdini Qt |
| [3ds Max](https://github.com/dcc-mcp/3dsmax-assistant) | MacroScript action | 3ds Max Qt |
| [Blender](https://github.com/dcc-mcp/blender-assistant) | Python add-on | BlenderSession |
| [Unreal 5](https://github.com/dcc-mcp/unreal-assistant) | Python editor menu and packaged dock plugin | Unreal Slate / AuroraView |
| [Unreal 4.18](https://github.com/dcc-mcp/unreal-assistant) | Separate native Win64 plugin | Unreal Editor / AuroraView FFI |

The Python SDK supports Python 3.7+. Importing it never loads a DCC, Qt or AuroraView, starts a server, or changes system preferences. The legacy UE4.18 implementation has its own native transport and uses the same protocol and web release.

## Install

[Build a kit from pinned commits](docs/build.md#build-from-the-source-lock) with `python -I tools/build_workspace.py --fetch --output dcc-buddy.zip` from a prepared build environment. Select one host with `--host maya` or omit it to include all five. For a prepared local release, use the [offline installation instructions](docs/installer.md) with a verified kit. Install a compatible DCC-MCP adapter and the native AuroraView components for your host. The Python SDK wheel by itself does not include the Windows service or a model runtime. Unstaged source wheels leave the panel disconnected until an approved web bundle is present.

- A [linked panel](docs/desktop-ui.md) can wake the matching Windows Desktop using the [installed launch protocol](docs/desktop-launch-protocol.zh-CN.md). Set `DCC_BUDDY_LAUNCH_DESKTOP=0` to start Desktop manually. Isolated test sessions and older compatible clients require `DCC_BUDDY_EMBEDDED_ASSISTANT=1`. Use `0` to disable the local broker.
- Run the [offline environment check](docs/quickstart.md#inspect-an-installation) to verify the installed files and locate missing native dependencies.
- For use inside a DCC without the desktop window, set `DCC_BUDDY_AUTOSTART=1` for that DCC process and install the packaged service. A read can start it when the descriptor is missing. Repeated reads in one host share a launch attempt.

Both options require the local DCC-MCP Gateway, the appropriate host adapter and a configured local model provider. The host and service must share the same per-user `CUEMESH_HOME`. The Windows service verifies the loopback TCP peer, user, host type, PID and full registered UUID. Chat grants remain in native memory. The bridge exposes bounded read, open, create, send and cancel operations. Losing registration or changing the selected session invalidates delivery. The service only admits the supported read-only scene tools.

## References and cross-instance handoffs

Web 0.1.0 and 0.1.1 share the same local composer fields. A turn can reference up to eight other sessions for the selected agent, one advertised Skill and up to eight attachments. The broker advertises byte limits. Text arrives as UTF-8 `text/plain` with `encoding: "text"`. The SDK accepts at most 4096 bytes per text attachment and one PNG, JPEG or WebP image per ordinary turn.

The [0.1.1 integration kit](docs/build.md#build-an-isolated-web-011-kit) can also use cross-instance handoffs when the broker returns integer `handoffVersion: 1` at bootstrap. Only that connection requests handoff metadata on snapshots. A missing or unsupported version keeps the local composer available.

| Selection in the latest idle session | What the SDK sends |
| --- | --- |
| Another instance | Its opaque `handoffTargetId` and a note of at most 2048 UTF-8 bytes, sent verbatim. Session references, Skills and attachments must be empty. |
| A received handoff | Its opaque `handoffId` with a local question, optionally one local Skill and text files. No session references or images. |

The SDK checks the recipient UUID, host and PID. It accepts empty-note locators and legacy summaries, removes legacy note text from the web view and validates optional `clientId`, `contextId`, `recordId` and `kind` fields. Only the broker resolves the record and authorizes the operation. An outgoing delivery requires a `delivered` receipt with a complete handoff UUID and SHA-256. Check the receipt before manually retrying an uncertain delivery.

## Active prompt follow-ups

A web release containing [DCC Assistant #18](https://github.com/dcc-mcp/dcc-assistant/pull/18)
can call the dedicated `postRunInput` callback. The existing web pins are unchanged.
The DCC Buddy broker must also support the following extension of `/assistant/v1`.

- Only the latest active `runs` row with matching `sessionId`, `runKey`, integer
  `attempt` and explicit `canSubmitInput: true` enables the composer capability.
  Older brokers and unconfirmed progress stay disabled.
- The authenticated `postRunInput` operation carries `{sessionId, runKey, attempt, body}`.
  The broker must recheck the grant, registration, conversation and current attempt,
  then POST only `{content, idempotency_key}` to its private CueMesh
  `/api/v1/runs/{id}/inputs`. This requires a CueMesh build supporting
  [run inputs](https://github.com/dcc-mcp/cuemesh/issues/120).
- The SDK returns only `run_id`, `outcome` and `reason`. A queued receipt can still
  require approval. An ambiguous reply never triggers an automatic retry, approval,
  cancellation or ordinary send. Explicit retries preserve the caller's key.

Run `python -m unittest discover -s tests -p test_run_input.py -v` for the
headless web gate and native broker protocol tests.

## Build and test

See the [deployment kit build guide](docs/build.md) for the Desktop-connected and standalone variants.

Run `vx just check` for the no-SDK unit and in-memory HTTP protocol tests. To build a standalone SDK wheel with the default 0.1.0 assets, run the following from a clean checkout with Python 3.11+ and the Python build frontend installed.

```sh
python tools/stage_web.py /path/to/dcc-assistant-web-0.1.0.zip
python -m build
```

The offline staging tool requires SHA-256 `11b3018e1251218a355ab3ef6ded7e3ac9701762fc336c629fa2af58ee6892f2`. The native host checks the staged marker and each unpacked file when opening the surface. Updating the release requires a source review of the archive and per-file pins. Never load a remote web app, forward raw credentials to JavaScript, select the foreground editor on behalf of a session or accept an arbitrary command.

## Scope

Session routing tests use synthetic replies and an in-memory HTTP recorder without a listening socket, editor or model. Validate a deployment with a real read-only scene request and compare the receipt to the registering process before using it in production.

[MIT license](LICENSE) · [Notices](NOTICE)
