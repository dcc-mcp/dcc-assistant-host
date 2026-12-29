# DCC Buddy integration preview for Windows x64

## Install a private copy

Use the ZIP checksum and manifest checksum from your trusted release record. Check the ZIP **before** extracting or executing code. The installer uses Python 3.7 or later and the standard library. Run in a normal user terminal.

```powershell
$archive = ".\dcc-buddy.zip" # Select the downloaded archive.
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $trustedArchiveSHA256) {
    throw "Wrong archive"
}
Expand-Archive -LiteralPath $archive -DestinationPath .\review
$source = (Resolve-Path .\review\DCC-Buddy).Path
$prefix = Join-Path $env:LOCALAPPDATA "DCC-Buddy"
python -I -S "$source\installer.py" install --source "$source" --manifest-sha256 $trustedManifestSHA256 --prefix "$prefix"
if ($LASTEXITCODE) { throw "Installation stopped" }
python -I -S "$source\installer.py" doctor --prefix "$prefix"
```

Use the same installer and a fresh trusted manifest for upgrades. Close the panels before upgrading. The stable entry point is `$prefix\current`. See [installer operations](docs/installer.md) for rollback, repair and removal.

## Match the native runtime

The selected source commits are in `integration-lock.json`. Follow [the Core guide for Maya](core-runtime.md) and [the AuroraView guide for Qt hosts](auroraview-runtime.md). The 0.1.10 kit uses the official AuroraView 0.5.24 wheel for the editor's Python ABI. Verify the first AuroraView package on the editor's search path if the panel reports missing QtPy despite an existing Qt binding. Prepare these dependencies outside the installed kit. See the [source repository](https://github.com/dcc-mcp/dcc-assistant-host) for the build tools.

### Maya with a preloaded Core

If Maya already imported an older Core, changing `PYTHONPATH` can leave
that copy cached. Follow [Stage the private Maya adapter](core-runtime.md#stage-the-private-maya-adapter)
in the SDK checkout or see `docs/core-runtime.md` in the extracted kit.
Use the trusted Core manifest digest and the actual
target CPython version. Keep the private module outside the DCC Buddy kit.

1. Run `tools/stage_maya_adapter.py stage` with a new output directory for
   each target. Maya 2022 with CPython 3.7 uses `python37`. CPython 3.10 uses
   `python` with its own verified ABI3 Core.
2. Save the returned `manifest_sha256` externally and run `verify` against
   it before launch. Provision the compatible sidecar separately.
3. In a fresh Maya test process load the **absolute plug-in path** returned
   as `plugin`, ending in `plug-ins/dcc_mcp_maya_plugin.py`. Check that
   both packages resolve under the returned `python_root` and the current
   sidecar confirms a full instance UUID before opening DCC Buddy.

The staging command never registers a plug-in, starts a service or changes
Maya preferences. Leave the original plug-in and installation untouched.

## Connect a host

The kit includes the host packages named in `manifest.json`. Use one mode per launch. No administrator, system PATH edit, firewall change or public listener is required.

- Choose `Desktop` and start the matching Windows client. For older compatible builds and isolated test clients set `DCC_BUDDY_EMBEDDED_ASSISTANT=1` before launch. Use `0` to disable the listener.
- Choose `Standalone` for a kit that contains the DCC Buddy service. This starts the local service on the first panel read without opening the Desktop main window.

Install the DCC's matching DCC-MCP adapter, local Gateway, AuroraView runtime and host adapter where required. Configure a signed-in Claude Code command on the PATH of the service. Set the same per-user `CUEMESH_HOME` and `DCC_MCP_GATEWAY_PORT` on the service and host. The Gateway default is 9765. A service-free kit requires the Desktop option.

```powershell
& "$prefix\current\launch\environment.ps1" -HostName maya -Mode Standalone
```

Use a new terminal for each environment. Start the host from this terminal with your usual studio launcher. The script only changes process environment variables and prints the entry file. For a running host with compatible dependencies already configured, run its entry script directly on the host UI thread. No need to launch a second instance.

| Host | Required integration | UI-thread entry under current/launch |
| --- | --- | --- |
| Maya | DCC-MCP Maya with get_current_instance_id, AuroraView Maya with create_frontend, matching PySide and QtPy | open_maya.py |
| Houdini | DCC-MCP Houdini, AuroraView Houdini with create_frontend, matching PySide and QtPy | open_houdini.py or the DCC Buddy Python Panel |
| 3ds Max | DCC-MCP 3ds Max with UI pump, AuroraView 3ds Max, matching PySide and QtPy | open_3dsmax.py via python.ExecuteFile |
| Blender 4/5 | DCC-MCP Blender and AuroraView Blender with BlenderSession | open_blender.py |
| Unreal 5.5 | PythonScriptPlugin, DCC-MCP Unreal embedded adapter with get_server, packaged AuroraView dock plugin | open_unreal.py |
| Unreal 4.18 | Separate matching Win64 editor plugin, WebView2 and native adapter | Use its native menu. No Python entry. |

Activate the adapter in the current process before opening the panel. Only the 3ds Max standalone macro can start the adapter itself. Example from an interactive host's Python console after configuring the host environment:

```python
from pathlib import Path
import os, runpy

root = Path(os.environ["LOCALAPPDATA"]) / "DCC-Buddy" / "current"
runpy.run_path(str(root / "launch" / "open_maya.py"))
```

## Reconnect a linked panel

On Windows the matching Desktop installer registers the per-user
`dcc-buddy://launch` handler if the protocol is free. Open the assistant
inside the editor. When Desktop is absent, the panel can request one
background launch. To keep startup manual, set
`DCC_BUDDY_LAUNCH_DESKTOP=0` in the editor process before loading the panel.
If Windows has no handler, open the matching Desktop yourself. Cancel or
retry from the native startup controls. Relaunching Desktop lets the panel
recheck its existing registration without restarting the editor.

The protocol starts or reveals Desktop. It grants no access to a scene.
An editor must still prove its process ID and complete instance UUID.
Check the displayed target before sending or selecting an object. A previous
write is never replayed after a restart. If an earlier result is uncertain,
inspect that scene before deciding whether to issue a new command.

## Choose an engine and model

In the linked Desktop workbench, open the model button below the message.
The list belongs to the selected agent. A manifest with an explicit
`models` list restricts the picker to those entries. To use local discovery
for the built-in Claude runner, use `discover_models: true` without a
`models` field. Configure the account in its own client. Never place
tokens in a launch URL, chat message or project file.

Choose an available engine for the current conversation or open a separate
chat with a compatible registered agent. DCC actions require a runtime that
can enforce the editor binding. A text-only engine cannot take over a scene.
A live execution model affects the next task after confirmation. Real-time
speech settings apply when connecting or reconnecting. Dictation is separate.
Packaged chat and standalone installs expose only the capabilities advertised
by their broker and host adapter.

## Inspect an installation

Use the release's trusted installer and run `doctor` before invoking installed scripts.
From the release checkout, supply the absolute path of the installed `current` slot.
The release's external manifest SHA-256 pins the active slot. Repeat `--module-root`
for each additional directory that will be on the host's Python path.

```powershell
$kit = Join-Path $env:LOCALAPPDATA 'DCC-Buddy\current'
python -I -S -B tools/check_environment.py --kit $kit --host maya --mode desktop --manifest-sha256 $manifestSha256 --module-root $mayaPython --module-root $auroraPython
```

The kit includes the same checker at `launch/check_environment.py`. It verifies
the receipt, installed files, web marker, service and host entry points. The
report lists available, missing or unknown dependencies, checks the Win64
extension headers and parses the local discovery file without connecting.
A standalone service is available on demand. The check does not load a native
module, open a DCC, validate a license or sign in to the model provider.
A healthy result still needs an in-host read against the intended scene.

## Using the unified composer

From web 0.1.6, the workbench supplies the chat font, public activity visibility,
fallback theme and preferred dictation language. Explicit host themes and local
input policy have priority. A saved preference cannot unlock speech, attach files
or switch another editor into Code mode. The model choice is read from the
local CueMesh agent. Keep both processes on the same `CUEMESH_HOME`.
When a standalone broker idles out, a running Desktop takes over discovery.
The host checks the same process and registration before granting a new session.

For web 0.1.5 or later and a matching broker, the project picker appears in Code mode
after selecting a conversation. Start without a folder or choose one with the
native picker. The project remains local to this session. Only a small list of
permitted entry names accompanies a Code turn. Selecting a project does not
authorize source edits. You can still attach a specific text file or an image.

A voice button appears when the broker advertises an installed local recognizer.
Start listening deliberately. Stop to put the last transcript in the draft, or
cancel to discard it. Review the draft before sending. The read-aloud action
uses a local voice when available. Realtime call settings stay in Desktop.

While a turn is running, `read` exposes a bounded public activity projection in
`pending`. It contains a phase and, for MCP or CUA calls, `publicDetails` with
only the status, protocol, kind, opaque call token and attempt. Incremental
`progress` returns the same fields with `activityChanged: true` whenever a tool
or approval event changes. A cleared activity list is returned as an empty
`publicDetails` array, so a host can remove stale indicators without reading
private arguments, results, paths or model metadata.

A compatible Maya adapter exposes read-only scene structure and model
inspection. Select a single target or supply its exact path. A structural
check can include a field and its upstream and downstream connections. The
seven mesh projections carry no information about materials or lighting.
Only the separately identified viewport sample contains actual viewport pixels.

If Desktop closes, keep the panel open. The next successful read after service
discovery negotiates a new grant for this same editor. The panel cannot reuse
a stale selection or retry an earlier send. Restore unsent text explicitly
into an empty replacement conversation. Reattach files and select the
workspace again. If the host process or its registration changed, use the
panel belonging to that new registration.

## Verify and remove

In an isolated scene, create a conversation and choose the current-scene inspection action. Check the returned scene and match its tool receipt to the original host PID and full registered UUID. The installer verifies file integrity only. A successful doctor check does not verify a license, render a view, authenticate a provider or grant access to a scene.

Close the panels and their owning application before removing an installation. The scripts do not edit project files or persistent startup preferences. Remove studio-managed hooks separately if you created them. Run `python -I -S "$source\installer.py" uninstall --prefix "$prefix"` from outside the installation. Keep a trusted copy of the installer for this operation.
