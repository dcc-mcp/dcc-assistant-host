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

The selected source commits are in `integration-lock.json`. Follow [the Core guide for Maya](core-runtime.md) and [the AuroraView guide for Qt hosts](auroraview-runtime.md) if the deployed wheels predate those APIs. Prepare these dependencies outside the installed kit. See the [source repository](https://github.com/dcc-mcp/dcc-assistant-host) for the build tools.

## Connect a host

The kit includes the host packages named in `manifest.json`. Use one mode per launch. No administrator, system PATH edit, firewall change or public listener is required.

- Start a compatible DCC-MCP Desktop with `DCC_BUDDY_EMBEDDED_ASSISTANT=1` and choose `Desktop`.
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

## Verify and remove

In an isolated scene, create a conversation and choose the current-scene inspection action. Check the returned scene and match its tool receipt to the original host PID and full registered UUID. The installer verifies file integrity only. A successful doctor check does not verify a license, render a view, authenticate a provider or grant access to a scene.

Close the panels and their owning application before removing an installation. The scripts do not edit project files or persistent startup preferences. Remove studio-managed hooks separately if you created them. Run `python -I -S "$source\installer.py" uninstall --prefix "$prefix"` from outside the installation. Keep a trusted copy of the installer for this operation.
