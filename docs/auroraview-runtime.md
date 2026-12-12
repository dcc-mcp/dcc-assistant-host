# Stage AuroraView for Maya and 3ds Max on Windows x64

The private runtime `0.5.17+buddy.623765c8d3b1` combines the official
[AuroraView 0.5.17 wheel](https://github.com/try-auroraview/auroraview/releases/tag/auroraview-v0.5.17)
with eight reviewed Python files from [PR #580](https://github.com/try-auroraview/auroraview/pull/580)
and [PR #582](https://github.com/try-auroraview/auroraview/pull/582).
The native extension still reports `0.5.17`. This is a local test deployment.
No replacement wheel is built or published.

## Offline inputs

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

## Stage and verify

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
