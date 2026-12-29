# Build a deployment kit

Use `tools/build_workspace.py` for a reproducible build. It builds the SDK wheel from the current checkout and exports the selected host packages and AuroraView adapters at the Git commits in [integration-lock.json](../integration-lock.json). Start from a trusted, clean SDK checkout. Use a new output path for each build.

For the isolated [DCC Buddy motion candidate](motion-candidate.md), use the
separate offline builder. Its lock pins the merged Web source and a specific
local build. The original SDK release lock stays independent.

## Build from the source lock

On Windows x64, prepare CPython 3.12, Git, Node 24.11.1 and npm outside the DCC. Run the following once from the SDK repository in PowerShell.

```powershell
python -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install build==1.6.1 setuptools==84.2.1 wheel==0.48.0 hatchling==1.33.0
```

### Build the unified Agent UI

New workspace builds select the 0.1.11 integration build for scoped follow-ups, voice input, Code workspaces,
a responsive transcript, scoped reconnection and explicit file or scene links.
The lock pins the exact
web source, the reviewed ZIP and the matching Unreal adapter. Each target
uses the same archive. Omit the host argument for all five editor entry points.

```powershell
& $python -I -B tools/build_workspace.py --fetch --web-version 0.1.11 --output dcc-buddy-011.zip
& $python -I -B tools/build_workspace.py --fetch --host maya --web-version 0.1.11 --output maya-011.zip
```

The current kit uses the [verified transfer build](https://github.com/dcc-mcp/dcc-assistant/actions/runs/52616934169)
at `ed455f5122b34e882160a9a89942da3c117eb083`. The artifact name uses the reviewed merge commit `cc46d01750b7b80f6efe3b2d9a30de29dee1f5d4`.
This is an integration build. The archive has 112 members. Another build used the same version
and a different hash. `--fetch` uses an authenticated GitHub CLI to check
the source and download this exact artifact. Local Vite chunk names and
contents can differ across platforms. Preserve a verified copy of the ZIP
for use after CI artifact expiry. Supply it via `--archive` with matching
local clones for an offline build. The archive
SHA-256 is `4ba4a5cc1c541926db4e7aa1d2cbd92a4133796758f3921d9fc2af4d03cb88e0`.
Older locks remain available for earlier integrations.

```powershell
& $python -I -B tools/build_workspace.py --source-root $clones --web-version 0.1.11 --archive "$release\dcc-assistant-web-0.1.11.zip" --output offline-011.zip
```

### Verify a Desktop-linked build

For a release check, pass a local Desktop Git repository containing the
[locked workbench revision](https://github.com/dcc-mcp/dcc-mcp-desktop/commit/c816a45a333ace0322f7c427ed5008c5aae4fe04).
The builder reads Git objects at that commit. The current branch and uncommitted
edits do not affect verification. No Desktop or editor process is required.

```powershell
& $python -I -B tools/build_workspace.py --source-root $clones --desktop-source $desktopSource --archive "$release\dcc-assistant-web-0.1.11.zip" --output desktop-011.zip
```

This check compares the [Desktop build pin](https://github.com/dcc-mcp/dcc-mcp-desktop/blob/c816a45a333ace0322f7c427ed5008c5aae4fe04/docs/assistant-build-pin.json)
with the SDK source revision, CI run, version, filename and ZIP digest. It also
checks all 105 public asset hashes, the stylesheet and the embedded CueMesh
revision from Cargo.lock. Mismatches stop the build before any wheel is built.
The receipt includes a `desktop` object only after this check passes. The
service-free kit records these native inputs without bundling the binaries.
This Desktop revision embeds the [CueMesh integration build](https://github.com/dcc-mcp/cuemesh/commit/e382d06aa3e86e2d5ebb30266716f85225efd9d4).
It includes bound editor reads, call model selection, scoped Maya link hints
and range streaming. Use the [linked kit builder](desktop-ui.md#produce-a-linked-release)
on the resulting full kit when a thin Qt installation is needed.

The package lock checks built wheel names and versions. The current kit pins
the [Maya dock](https://github.com/dcc-mcp/maya-assistant/pull/8) and
[Unreal companion](https://github.com/dcc-mcp/unreal-assistant/pull/8).
The 3ds Max assistant requires the
[0.1.2 adapter](https://github.com/try-auroraview/auroraview-3dsmax/tree/auroraview-3dsmax-v0.1.2).
Older web selections keep their original package revisions. Omit
`--desktop-source` when building those earlier selections.

The [Maya adapter](https://github.com/dcc-mcp/dcc-mcp-maya/commit/37899454aa982cb3a6279548aecde9db1d111e5a)
is pinned separately. Use the [AuroraView 0.5.24 wheel](https://github.com/try-auroraview/auroraview/releases/tag/auroraview-v0.5.24)
matching the host Python ABI. This kit includes AuroraView Maya 0.1.1,
Houdini 0.1.1 and 3ds Max 0.1.2. Blender uses its separately pinned beta
source and needs Python 3.10 or newer. The 4.18 Unreal companion needs a separate native
build. The Python launcher targets UE 5.5.

When the local broker exits, the host invalidates its grant and continues
read-only discovery. After a restart it obtains a fresh grant, including
when the operating system reuses a TCP port. A user may recover an
unsent text draft in an empty replacement conversation. Files, workspace
permissions, voice input and requests are never replayed. To reproduce
the integration test, close only the isolated broker, leave Maya open,
and compare the registration, grant rotation and session list after the
next successful read. Keep tokens out of logs.

### Build an isolated web 0.1.1 kit

Build the **0.1.1 handoff candidate** for all five hosts in one command. The lock supplies the web revision, ZIP SHA-256 and matching Unreal wheel source.

```powershell
& $python -I -B tools/build_workspace.py --fetch --web-version 0.1.1 --output dcc-buddy-011.zip
```

Use `--web-version 0.1.0` to request the original SDK baseline explicitly.

```powershell
& $python -I -B tools/build_workspace.py --fetch --web-version 0.1.0 --output dcc-buddy-010.zip
```

With `--fetch`, the builder fetches missing public commits through Git. For older locks without a CI run and no supplied archive, it verifies the front-end package version, runs `npm ci` from the committed lockfile with lifecycle scripts disabled, runs the Node unit tests and rebuilds the static ZIP. It checks the ZIP digest before building the wheels. This path does not launch a browser or require a prebuilt web ZIP.

Pass `--host maya` for a single host or repeat `--host` to build a subset. Use `--external-adapters` only when the studio supplies the matching AuroraView adapters separately.

### Rebuild offline

Prepare the Python build environment above, the verified ZIP and local clones containing the selected commits. Set `$clones` to a parent of the repositories and `$release` to the directory containing the named ZIPs. Repeat `--source-root` for additional clone parents. Omit `--fetch` to use only local Git objects and skip Node and npm.

```powershell
& $python -I -B tools/build_workspace.py --source-root $clones --web-version 0.1.1 --archive "$release\dcc-assistant-web-0.1.1.zip" --output offline-011.zip
& $python -I -B tools/build_workspace.py --source-root $clones --archive "$release\dcc-assistant-web-0.1.0.zip" --output offline-010.zip
```

With `--archive` alone the exact filename selects the locked version. An explicit `--web-version` must agree with that filename. The optional `--web-sha256` on the workspace command requires `--archive` and can only confirm the locked digest. An unknown version, conflicting digest or changed ZIP stops the build. No sidecar checksum file is read.

### Standalone service

To use the assistant without the Desktop window, also supply `--service $service --service-sha256 $serviceSha --service-licenses $desktopSource`. The source lock records a Desktop revision with the required broker. Build that revision's Windows `dcc-buddy-service.exe` with `vx cargo build --manifest-path src-tauri/Cargo.toml --release --locked --features assistant-service --bin dcc-buddy-service` from a prepared Desktop checkout. Use a trusted release or a controlled source build for the broker. Record the full SHA-256 of the exact executable supplied.

Use the emitted ZIP, manifest and installer checksums in the [offline installation steps](quickstart.md). The service-free archive contains the same chat and host code. The old UE 4.18 editor uses a [separate native plugin and external interpreter](https://github.com/dcc-mcp/unreal-assistant/tree/main/legacy/ue418).

### Prepare the matching native runtimes

The generic kit includes pure-Python host entry points and the verified frontend. Native wheels, licensed applications, Qt bindings, Gateway, DCC-MCP adapters and model credentials stay outside the kit. Match each runtime to the Python ABI inside its DCC.

- [Maya Core staging](core-runtime.md) supplies the launch identity API absent from the original 0.22.5 distribution. The staging tool verifies every changed file and leaves the official wheel intact.
- For the 0.1.11 kit, [stage the official AuroraView 0.5.24 runtime](auroraview-runtime.md#stage-and-verify-the-official-wheel) and check the editor's module order before launch. The earlier 0.5.17 overlay is a separate deployment.
- [Blender](https://github.com/dcc-mcp/blender-assistant/blob/main/docs/offline-blender.md) has its own dependency set. Houdini and 3ds Max also require different Core version ranges. Use separate Python directories and never overwrite a shared wheel cache. With uv, specify `--link-mode copy` before staging anything that will be changed.
- The [external Unreal 4.18 launcher](https://github.com/dcc-mcp/unreal-assistant/blob/main/docs/python-sidecar.md) runs with a native 64-bit CPython and verified local wheels. The older frozen reference is unnecessary.

## Verify the selected release

The current set and earlier overrides are listed in `web_variants`. The tables below document the original two builds. The top-level `web` and `packages` entries remain the baseline. The `web_variants["0.1.1"]` entry replaces only the web source and Unreal package for the candidate. Other package and native runtime revisions stay unchanged.

| Web version | dcc-mcp/dcc-assistant commit | dcc-mcp/unreal-assistant commit |
| --- | --- | --- |
| 0.1.0 | `4ffb0219b993012e86cd180c9955167a1ae3ffde` | `bc212a8543fd9f4ab2f189ef89120038a17b0ed2` |
| 0.1.1 | `73429b9cdfff7d90fe6f62c9f792bf4c0c8d7d01` | `a4a6c30a22762a831f442b33f6d9aa29ba106073` |

| Web ZIP | Locked SHA-256 |
| --- | --- |
| `dcc-assistant-web-0.1.0.zip` | `11b3018e1251218a355ab3ef6ded7e3ac9701762fc336c629fa2af58ee6892f2` |
| `dcc-assistant-web-0.1.1.zip` | `1bf9693a9fd971499b52313561ef4fd1358c7122b7d63d7e6197fe7e024b7a2f` |

The kit builder verifies the archive again when staging, compares every staged asset with its expected digest and checks the SDK wheel against the checkout. Only the candidate kit's copy of `bundle.py` receives candidate pins. The SDK source, published wheel and `tools/stage_web.py` keep their 0.1.0 default. The kit includes both source sets in `integration-lock.json`. Check the `web` entry in `manifest.json` for the selected version and digest. The Unreal wheel keeps its Python package version 0.1.0 in both builds. Its source commit determines which web releases it accepts.

Use the builder's `sha256` for the kit ZIP and its separate `manifest_sha256` for [install and doctor](installer.md#install-and-check). Point hosts at the installed `current\python` directory. To check the installed candidate in a fresh interpreter without opening a host or starting a broker, run the following from the SDK checkout.

```powershell
$lock = Get-Content -Raw .\integration-lock.json | ConvertFrom-Json
$sha011 = $lock.web_variants.'0.1.1'.web.sha256
& $python -I -S -B -c "import sys; sys.path.insert(0, sys.argv[1]); from dcc_assistant_host.bundle import PIN, packaged_entry; assert PIN.sha256 == sys.argv[2]; print(PIN.filename, packaged_entry())" "$prefix\current\python" $sha011
if ($LASTEXITCODE) { throw 'Installed web verification failed' }
```

For the baseline use `$lock.web.sha256`. Cross-instance selections require a compatible broker advertising integer `handoffVersion: 1`.

## Prepare prebuilt wheels

Start with a clean checkout of each selected project. Build the shared SDK and one or more assistant wheels with `python -m build --wheel --outdir <wheelhouse>` in each checkout. Use the matching AuroraView host adapter wheels when your studio does not already deploy them. Keep native runtime wheels specific to the host Python ABI in a separate location. Never share a CPython 3.7 native module with Python 3.11.

## Assemble

The lower-level `tools/build_kit.py` takes prebuilt wheels and an existing archive. It does not select Git revisions or read the workspace lock to constrain a caller-supplied 0.1.1 digest. For the candidate, supply the matching wheels from the table above and pass `--web-sha256 $sha011` with the 0.1.1 archive. Prefer the one-command workspace build for release reproduction.

Here is a minimal Desktop-connected build for Maya with the AuroraView components provisioned by the host. The command runs in the SDK repository.

```powershell
$inputs = @(
    "--wheel", "$wheelhouse\dcc_assistant_host-0.1.0-py3-none-any.whl",
    "--wheel", "$wheelhouse\maya_assistant-0.1.0-py3-none-any.whl",
    "--archive", "$release\dcc-assistant-web-0.1.0.zip"
)
python -I tools/build_kit.py @inputs --output "$release\maya-desktop.zip"
```

For a standalone kit, build the DCC Buddy service in the [Desktop repository](https://github.com/dcc-mcp/dcc-mcp-desktop) with the `assistant-service` feature. Include the exact service license directory and its trusted SHA-256. Review third-party redistribution terms and attribution before distributing a build.

```powershell
python -I tools/build_kit.py @inputs --service "$bin\dcc-buddy-service.exe" --service-sha256 $serviceSha256 --service-licenses $desktopSource --output "$release\maya-standalone.zip"
```

The script emits ZIP, manifest and installer checksums, the selected hosts and the precise web version. Supply the checksums via a channel trusted by the recipient. The archive contains no project files, credentials, application installers, Gateway, model or DCC SDK. The supported activation paths and per-host prerequisites are in [the quick start](quickstart.md).

## Validate a candidate

Install from a new path with a non-ASCII character and a space. Reinstall the same build. Run doctor, upgrade to the alternate mode, roll back, run doctor again and uninstall. Verify the installation does not rely on any checkout. For the native smoke tests, keep at most one disposable editor alive except for the explicit Maya A/B routing test. Close only fixtures you can identify as your own.
