# Build a deployment kit

The builder consumes trusted **pure-Python wheels**, an independently pinned web archive, and optionally the private Windows service build. It checks wheel RECORD hashes and rejects native payloads in Python packages. It never installs a wheel or fetches code. Build wheels with a modern Python build environment, even when their target is an older embedded interpreter.

## Build from the source lock

For Windows x64 use a fresh build environment outside any DCC. Use CPython 3.12, Git, Node 24.11.1 and npm. Start in a trusted checkout of this SDK. The integration lock identifies the exact commits used for the five assistant packages and their AuroraView adapters. A candidate commit may be ahead of its public release. The builder exports committed files to a private scratch directory. It never installs packages into an artist's interpreter.

```powershell
python -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install build==1.6.1 setuptools==84.2.1 wheel==0.48.0 hatchling==1.33.0
& $python -I tools/build_workspace.py --fetch --output dcc-buddy.zip
```

This connected preparation step fetches public Git revisions and installs the exact JavaScript dependency tree with lifecycle scripts disabled. It runs the web unit tests, rebuilds the ZIP and validates its previously reviewed SHA-256. Pass `--host maya` for a single host, or repeat `--host` to build a subset. Use `--external-adapters` only if your studio supplies the matching AuroraView adapters separately.

For an offline preparation machine, keep the selected Git repositories under one or more local parent directories with their original names. The repositories must contain the commits in [integration-lock.json](../integration-lock.json). Supply the approved web ZIP and omit `--fetch`. The builder uses no network access in this mode.

```powershell
& $python -I tools/build_workspace.py --source-root $clones --archive $archive --host maya --output maya-desktop.zip
```

To use the assistant without the Desktop window, also supply `--service $service --service-sha256 $serviceSha --service-licenses $desktopSource`. The source lock records a Desktop revision with the required broker. Build that revision's Windows `dcc-buddy-service.exe` with `vx cargo build --manifest-path src-tauri/Cargo.toml --release --locked --features assistant-service --bin dcc-buddy-service` from a prepared Desktop checkout. Use a trusted release or a controlled source build for the broker. Record the full SHA-256 of the exact executable supplied.

Use the emitted ZIP, manifest and installer checksums in the [offline installation steps](quickstart.md). The service-free archive contains the same chat and host code. The old UE 4.18 editor uses a [separate native plugin and external interpreter](https://github.com/dcc-mcp/unreal-assistant/tree/main/legacy/ue418).

### Prepare the matching native runtimes

The generic kit includes pure-Python host entry points and the verified frontend. Native wheels, licensed applications, Qt bindings, Gateway, DCC-MCP adapters and model credentials stay outside the kit. Match each runtime to the Python ABI inside its DCC.

- [Maya Core staging](core-runtime.md) supplies the launch identity API absent from the original 0.22.5 distribution. The staging tool verifies every changed file and leaves the official wheel intact.
- [AuroraView Qt staging](auroraview-runtime.md) supplies the child-window fixes and the non-probing registry lookup. The official native extension remains byte-identical.
- [Blender](https://github.com/dcc-mcp/blender-assistant/blob/main/docs/offline-blender.md) has its own dependency set. Houdini and 3ds Max also require different Core version ranges. Use separate Python directories and never overwrite a shared wheel cache. With uv, specify `--link-mode copy` before staging anything that will be changed.
- The [external Unreal 4.18 launcher](https://github.com/dcc-mcp/unreal-assistant/blob/main/docs/python-sidecar.md) runs with a native 64-bit CPython and verified local wheels. The older frozen reference is unnecessary.

## Prepare prebuilt wheels

Start with a clean checkout of each selected project. Build the shared SDK and one or more assistant wheels with `python -m build --wheel --outdir <wheelhouse>` in each checkout. Use the matching AuroraView host adapter wheels when your studio does not already deploy them. Keep native runtime wheels specific to the host Python ABI in a separate location. Never share a CPython 3.7 native module with Python 3.11.

The default build accepts `dcc-assistant-web-0.1.0.zip` with SHA-256 `11b3018e1251218a355ab3ef6ded7e3ac9701762fc336c629fa2af58ee6892f2` and the SDK's reviewed per-file hashes. The Unreal 5 dock reads the versioned ZIP. Other Python panels use verified assets staged from it.

## Build an isolated web 0.1.1 kit

Use a new output directory for integration testing. Keep the SDK package version and published 0.1.0 wheel unchanged. The example below uses the trusted SHA-256 for the 0.1.1 handoff build. For a later 0.1.1 rebuild, obtain its exact digest from the release owner independently. The builder never reads a sidecar or discovers a digest from the supplied path.

Run in the SDK checkout with the prepared build interpreter in `$python`. Set `$clones` to the parent of the local `maya-assistant` clone and `$web011` and `$web010` to the two ZIP paths. The workspace builder makes a fresh SDK wheel from the current SDK sources and exports the host from the locked Git revision. This example assumes the studio provides the AuroraView adapter.

```powershell
$out = Join-Path $PWD ("build\maya-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $out | Out-Null
$sha011 = '1bf9693a9fd971499b52313561ef4fd1358c7122b7d63d7e6197fe7e024b7a2f'
$argsMaya = @('-I', '-B', 'tools/build_workspace.py', '--source-root', $clones,
              '--host', 'maya', '--external-adapters')
$candidate = & $python @argsMaya --archive $web011 --web-sha256 $sha011 --output "$out\maya-011.zip"
if ($LASTEXITCODE) { throw '0.1.1 build failed' }
$baseline = & $python @argsMaya --archive $web010 --output "$out\maya-010.zip"
if ($LASTEXITCODE) { throw '0.1.0 build failed' }
$candidate | Set-Content -Encoding utf8 "$out\maya-011.json"
$baseline | Set-Content -Encoding utf8 "$out\maya-010.json"
```

To use wheels you already built, point `$wheelhouse` at the fresh SDK and host wheels, then use the same archive arguments with `tools/build_kit.py`. Choose unused output names.

```powershell
$wheels = @('--wheel', "$wheelhouse\dcc_assistant_host-0.1.0-py3-none-any.whl",
            '--wheel', "$wheelhouse\maya_assistant-0.1.0-py3-none-any.whl")
& $python -I -B tools/build_kit.py @wheels --archive $web011 --web-sha256 $sha011 --output "$out\candidate.zip"
if ($LASTEXITCODE) { throw '0.1.1 kit failed' }
& $python -I -B tools/build_kit.py @wheels --archive $web010 --output "$out\baseline.zip"
if ($LASTEXITCODE) { throw '0.1.0 kit failed' }
```

Only `dcc-assistant-web-0.1.1.zip` accepts a separate pin. Its digest is mandatory. A different digest for 0.1.0 is rejected. The kit builder checks the archive before extraction, independently hashes each member of the verified ZIP and compares the complete file set and hashes against the staged bytes. It verifies the input SDK wheel against the checkout before generating the two static pin declarations in the kit copy of `bundle.py`. The wheel, source pins, source lock and `tools/stage_web.py` default stay unchanged. The kit manifest's `web` entry identifies the selected web build. The enclosed source lock still describes the baseline checkout.

Use the builder's `sha256` to verify the kit ZIP before extraction. Use its separate `manifest_sha256` for [install and doctor](installer.md#install-and-check). Point both Python hosts at the installed `current\python` directory. An earlier SDK already loaded in a process can retain its old pins. The following check runs in a fresh interpreter without opening a host or starting the broker.

```powershell
& $python -I -S -B -c "import sys; sys.path.insert(0, sys.argv[1]); from dcc_assistant_host.bundle import PIN, packaged_entry; assert PIN.sha256 == sys.argv[2]; print(PIN.filename, packaged_entry())" "$prefix\current\python" $sha011
if ($LASTEXITCODE) { throw 'Installed web verification failed' }
```

For a baseline check use the 0.1.0 digest in place of `$sha011`. A compatible broker must advertise integer `handoffVersion: 1` for cross-instance selections. Installing a web ZIP alone cannot enable the feature.

## Assemble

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
