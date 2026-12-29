# Stage AuroraView for DCC Buddy on Windows x64

## Current release for the 0.1.10 kit

Use the unmodified [AuroraView 0.5.24 release](https://github.com/try-auroraview/auroraview/releases/tag/auroraview-v0.5.24).
Maya and Houdini need both `register_host_package` and `QtHostAdapterMixin`
from `auroraview.adapter`. A previous panel can report a QtPy import failure
when an older AuroraView package shadows those exports. Check the first
AuroraView package in the host's search path before reinstalling Qt.

The [verified release commit](https://github.com/try-auroraview/auroraview/commit/c73ff37981246df40415fd87b4817b2f661115ca)
matches the SDK's `native.auroraview-core` lock. The tag has no GitHub
release attestation. The wheel pins come from the individual GitHub release
asset digests and the official `SHA256SUMS` file, whose SHA-256 is
`31bef55569fbdfba2b5948814b81821a57e05021e0fb508d573baebd37bf3982`.
The offline tool checks fixed values from the SDK. A checksum file next to
a wheel cannot override them.

| Host CPython x64 | Official wheel | SHA-256 |
| --- | --- | --- |
| 3.7 | `auroraview-0.5.24-cp37-cp37m-win_amd64.whl` | `9c30624f80f04c80356bddf8910db01840d4eb04704a1ce3b350aad47ac43677` |
| 3.8 through 3.14, regular GIL builds | `auroraview-0.5.24-cp38-abi3-win_amd64.whl` | `c71b4d3ffcdb4a8b4d6dc5f13b424d047c207428652488819816a2e6d0107f19` |

### Stage and verify the official wheel

Run the following in PowerShell from the trusted SDK checkout. Use the
editor's exact Python minor version, independently of the builder's Python.
The example targets Maya 2022 in Python 3 mode. For Maya 2024 use `3.10`
with its regular Win64 CPython. Confirm the Python version for custom hosts.
Choose an absent destination under a private, existing local parent.

```powershell
$target = '3.7'
$tag = if ($target -eq '3.7') { 'cp37-cp37m' } else { 'cp38-abi3' }
$name = "auroraview-0.5.24-$tag-win_amd64.whl"
$wheelhouse = Join-Path $env:LOCALAPPDATA 'DCC-Buddy-wheelhouse'
$runtime = Join-Path $env:LOCALAPPDATA "DCC-Buddy-AV-0.5.24-py$target"
# Skip the next two lines when the exact wheel is already available offline.
gh release download auroraview-v0.5.24 --repo try-auroraview/auroraview --pattern $name --dir $wheelhouse
if ($LASTEXITCODE) { throw 'Release download failed' }
$wheel = Join-Path $wheelhouse $name
$report = python -I -S -B tools/stage_auroraview_runtime.py stage --official --wheel $wheel --target-python $target --output $runtime
if ($LASTEXITCODE) { throw 'Runtime staging failed' }
$digest = ($report | ConvertFrom-Json).manifest_sha256
python -I -S -B tools/stage_auroraview_runtime.py verify --official --root $runtime --target-python $target --manifest-sha256 $digest
if ($LASTEXITCODE) { throw 'Runtime verification failed' }
```

Save the manifest digest separately. Reuse that trusted digest when verifying
the staged tree. An official stage preserves all 140 files under `python/`,
including the native extension, original distribution metadata, license,
SBOM and RECORD. It requires no Git clone, overlay, network or module import.
The release inventory and native DLL are independently pinned. The verifier
rejects changed files, added files, links and a different declared target,
including another minor version that uses the same ABI3 wheel.

### Check search order before starting the editor

Use the SDK checkout's checker for kits built before this check was added.
Supply the exact kit manifest SHA-256 from the trusted build receipt. It is
distinct from the runtime manifest digest. List module roots in the order the
editor will use them after the kit's own Python directory. Pass extra roots
for QtPy, the host's PySide binding and other dependencies when appropriate.

```powershell
$kit = Join-Path $env:LOCALAPPDATA 'DCC-Buddy\current'
$kitDigest = Read-Host 'Trusted kit manifest SHA-256'
$avPython = Join-Path $runtime 'python'
python -I -S -B tools/check_environment.py --kit $kit --manifest-sha256 $kitDigest --host maya --mode desktop --target-python $target --module-root $avPython --require-auroraview 0.5.24
if ($LASTEXITCODE) { throw 'Inspect the AuroraView compatibility result before opening the panel' }
```

The strict check requires the first AuroraView package to match the official
RECORD, every listed file and the target ABI. It reports `missing_adapter_apis`
with the missing exports, `wrong_abi` for a different Python ABI, or
`unverified_release` for an unknown or modified installation. The QtPy and
PySide fields report file presence separately. This check never loads a DLL,
opens a view or contacts Desktop. `runtimeVerified` stays false.

Use `$avPython` ahead of any old AuroraView directory in the launcher's
process-local environment, before the first AuroraView import. Keep QtPy and
the host-provided PySide binding separate. Disable bytecode writes for the
staged directory. The CPython 3.7 support dependency is described below.
The Unreal native plugin has its own runtime and does not use this Python check.

To exercise both original wheels in the offline tests, set
`DCC_BUDDY_TEST_AV_WHEEL_DIR` to their common folder and run
`python -I -S -B tests/test_auroraview_runtime.py -v`.

## Legacy Qt overlay for earlier kits

The private runtime `0.5.17+buddy.623765c8d3b1` combines the official
[AuroraView 0.5.17 wheel](https://github.com/try-auroraview/auroraview/releases/tag/auroraview-v0.5.17)
with eight reviewed Python files from [PR #580](https://github.com/try-auroraview/auroraview/pull/580)
and [PR #582](https://github.com/try-auroraview/auroraview/pull/582).
The native extension still reports `0.5.17`. This is a local test deployment.
No replacement wheel is built or published.

### Legacy offline inputs

Run from a trusted SDK checkout. Keep both staging scripts under `tools/`
and the private directory helper in `src/dcc_assistant_host/installer.py`.
Use a trusted Python 3.7+ interpreter, Git on PATH and a private local parent
directory. No pip, uv, build backend, Qt or DCC installation is required to
stage or verify. Use a separate new directory for each target.

Supply a self-contained local clone of
[try-auroraview/auroraview](https://github.com/try-auroraview/auroraview)
containing both commits. The checked-out branch and working files are ignored.
The release and integration branch can be fetched on a connected preparation machine before
transferring the clone and wheels to the offline builder.

- The [release commit](https://github.com/try-auroraview/auroraview/commit/c3f4ba27d00fe8b64735c0da7708ede5ec54e3fd)
  is `c3f4ba27d00fe8b64735c0da7708ede5ec54e3fd`.
- The [pinned integration commit](https://github.com/try-auroraview/auroraview/commit/623765c8d3b135501670a27f0909ce4db2c5c24e)
  is `623765c8d3b135501670a27f0909ce4db2c5c24e`. It combines Qt child initialization, IPC-only dispatch, visibility-aware geometry, reduced hidden-tab IPC wakeups and Houdini owner-thread delivery.

| Host CPython | Official Win64 release wheel | SHA-256 |
| --- | --- | --- |
| 3.7 | `auroraview-0.5.17-cp37-cp37m-win_amd64.whl` | `4a144c03a405896ed18e53ef832e09e3e2f233502f1612e822d7df3c3c9293ef` |
| 3.8–3.14, regular GIL builds | `auroraview-0.5.17-cp38-abi3-win_amd64.whl` | `ef80d46bc25866fbbe959d2ae3e894cfcaad9c6b4c5878636dda80ab76aeb2b2` |

Choose the **host** Python version. The script does not probe the DCC.
Use the original wheel name and a regular file with a single link. Copy a
cached wheel to a private location if needed. Never edit a linked install.

For example, prepare a fresh clone and wheelhouse on a connected machine.
If the branch has moved, retain the pinned commit above in the transferred clone.

```powershell
git clone --no-checkout https://github.com/try-auroraview/auroraview.git .\sources\auroraview
git -C .\sources\auroraview fetch --no-auto-maintenance origin refs/heads/task/buddy-qt-compatibility:refs/heads/av-buddy
git -C .\sources\auroraview cat-file -t 623765c8d3b135501670a27f0909ce4db2c5c24e
gh release download auroraview-v0.5.17 --repo try-auroraview/auroraview --pattern 'auroraview-0.5.17-*-win_amd64.whl' --dir .\wheelhouse
```

### Stage and verify the legacy overlay

From the SDK repository root in PowerShell, adjust the paths to your inputs.
For CPython 3.7 select the other wheel and change both the output and target.

```powershell
$repo = '.\sources\auroraview'
$wheel = '.\wheelhouse\auroraview-0.5.17-cp38-abi3-win_amd64.whl'
$root = Join-Path $env:LOCALAPPDATA 'auroraview-buddy-py311'
$result = python -I -S -B .\tools\stage_auroraview_runtime.py stage --wheel $wheel --core-repo $repo --target-python 3.11 --output $root
if ($LASTEXITCODE -ne 0) { throw 'Staging failed' }
$receipt = $result | ConvertFrom-Json
$receipt
python -I -S -B .\tools\stage_auroraview_runtime.py verify --root $root --manifest-sha256 $receipt.manifest_sha256
if ($LASTEXITCODE -ne 0) { throw 'Verification failed' }
```

Store the emitted manifest SHA-256 separately in a trusted deployment record.
Supply that independent pin when verifying a copy or rechecking before launch.
Verification rejects extra files, bytecode, missing files, modified contents,
links and unexpected directories. Keep other writers out of the staging parent.
Discard an incomplete operation only after checking directory ownership.

The builder checks the archive and native SHA-256, wheel layout, ABI tag,
AMD64 PE header, RECORD hashes, license and Git object digests. The eight
release files must match the wheel byte for byte. The replacement list covers adapter registration, the Qt controller, lifecycle, embedding, event processing, the Windows backend and the Houdini thread dispatcher. The active
`.dist-info` retains the dependency declarations and license, uses the local
version and has a new RECORD. `upstream/` preserves the original metadata and
SBOM outside the import path. `manifest.json` records the inputs, replacements
and all other files. No input code, setup scripts or installers run.

## Host retest

Use the launcher to put `<root>/python` first for the target process before
its first AuroraView import. Keep the tree read-only or disable bytecode
writes for that process. Supply the corresponding AuroraView host adapter,
QtPy, the host's own PySide binding and the WebView2 runtime separately.
CPython 3.7 requires `typing-extensions>=4.0.0`. If missing, install the
`4.7.1` wheel into a separate fresh support directory and add that
directory to the same process's Python path. Verify the support wheel
separately against SHA-256
`440d5dd3af93b060174bf433bccd69b0babc3b15b1a8dca43789fd7f61514b36`.

```powershell
uv --offline --no-config pip install --no-index --no-deps --link-mode copy --target .\py37-support .\wheelhouse\typing_extensions-4.7.1-py3-none-any.whl
```

Run `python -I -S -B tests/test_auroraview_runtime.py -v` for offline fixture
tests. For a separate trusted import probe, disable automatic warmup with
`AURORAVIEW_DISABLE_WARMUP=1` in the test process. Confirm the loaded
`auroraview._core` path and `HostRegistry.get_entry()` without creating a view.

In Maya and 3ds Max, check registration and unload, first show, repeated
open, dock/float, resize and close. Confirm the host stays responsive and
there are no recursive creation or Win32 positioning errors. Offline checks
cannot establish real Qt or WebView2 behavior. To roll back, close the hosts
and restore their previous launcher paths. Keep the original environments intact.
