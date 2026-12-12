# Stage a private Core runtime for Maya on Windows x64

Use `tools/stage_core_runtime.py` when a Maya deployment needs both
`dcc_mcp_core.deployment.confirm_sidecar_registration` and
`dcc_mcp_core._runtime.instance_reuse`. The official 0.22.5 native wheels
lack these APIs. The tool creates a **private directory for one target
interpreter**. It never publishes or builds a replacement wheel, launches a
host or server, runs pip, or changes an existing Python environment.

The [Maya supervisor at a9b13d0](https://github.com/dcc-mcp/dcc-mcp-maya/blob/a9b13d0a1f7b178e750eb085eded1d8e7b987b96/src/dcc_mcp_maya/sidecar/_supervisor.py)
uses the confirmation API. Its [GUI bootstrap](https://github.com/dcc-mcp/dcc-mcp-maya/blob/a9b13d0a1f7b178e750eb085eded1d8e7b987b96/src/dcc_mcp_maya/gui_bootstrap.py)
uses the reuse decision. Check the actual Maya adapter revision. For example,
[the supervisor at c1b2d97](https://github.com/dcc-mcp/dcc-mcp-maya/blob/c1b2d977443bdd0911bf1e534b0fdf715b5edf2f/src/dcc_mcp_maya/sidecar/_supervisor.py)
does not call the confirmation helper. Staging Core alone cannot enable a
missing call site.

## Prepare the offline inputs

Use trusted copies of the script, a current CPython build interpreter
(recommended 3.12 or later) and Git on a trusted absolute PATH entry. The
tool uses the Python standard library and local Git object reads. The build
interpreter may differ from Maya's Python. No compiler, Maya SDK, Python
build backend, network connection or account is needed during staging.

1. Supply a self-contained local clone of
   [dcc-mcp/dcc-mcp-core](https://github.com/dcc-mcp/dcc-mcp-core) containing
   [9d5ba939444a31ed891da42c3cc9a3727834ff4c](https://github.com/dcc-mcp/dcc-mcp-core/commit/9d5ba939444a31ed891da42c3cc9a3727834ff4c).
   A linked worktree is supported. The checked-out branch may differ. Do
   not use a clone that relies on an alternate object store or lazy fetch.
2. Obtain the matching unmodified wheel from the
   [v0.22.5 release](https://github.com/dcc-mcp/dcc-mcp-core/releases/tag/v0.22.5)
   or [PyPI 0.22.5](https://pypi.org/project/dcc-mcp-core/0.22.5/#files).
   Keep the original filename. The release commit is
   `b4a43959623d0e74b9e644834e7be4de170edea8`.
3. Choose an existing, private local parent directory under your control.
   Use a fresh output name, ordinary directories and single-link files.
   Keep other writers out of the inputs and output during staging and use.

| Target CPython in Maya | Official wheel | SHA-256 |
| --- | --- | --- |
| 3.7, including Maya 2022 | `dcc_mcp_core-0.22.5-cp37-cp37m-win_amd64.whl` | `10eb73923ae8152b33cba19c4be5b62930ef23b16f2600ee783114d36c30c1a3` |
| 3.8 through 3.14, regular GIL builds | `dcc_mcp_core-0.22.5-cp38-abi3-win_amd64.whl` | `373a4e4d4ae0ba61db92ba57e580d8d4cd6296812ef23d01b7944b46dcc2417b` |

This is an ABI selection table. Verify support for the actual Maya release
separately. Debug, free-threaded, ARM64 and 32-bit interpreters are outside
this contract. The tool checks the declared target, never probes Maya and
does not infer its ABI from the build machine.

## Stage and verify

Run from the SDK repository root in PowerShell with the paths adjusted to
your local inputs. The example uses the CPython 3.7 wheel. For 3.11, select
the `cp38-abi3` wheel, set `--target-python 3.11` and choose a different root.

```powershell
$wheel = '.\wheelhouse\dcc_mcp_core-0.22.5-cp37-cp37m-win_amd64.whl'
$repo = '.\sources\dcc-mcp-core'
$root = Join-Path $env:LOCALAPPDATA 'maya-core-37-private'
$result = python -I -S -B .\tools\stage_core_runtime.py stage --wheel $wheel --core-repo $repo --target-python 3.7 --output $root
if ($LASTEXITCODE -ne 0) { throw 'Staging failed' }
$receipt = $result | ConvertFrom-Json
$receipt
python -I -S -B .\tools\stage_core_runtime.py verify --root $root --manifest-sha256 $receipt.manifest_sha256
if ($LASTEXITCODE -ne 0) { throw 'Verification failed' }
```

Save the emitted `manifest_sha256` **outside the tree** in a trusted deployment
record. Use that trusted value after copying, before activation and whenever
checking for drift. A hash computed from an untrusted copy of the manifest
provides no provenance. Success returns one JSON object and exit code 0.
A refusal returns 1 and a diagnostic on stderr. CLI usage errors return 2.

## What is staged

- `python/dcc_mcp_core/` holds the wheel's original Python package, native
  `_core.pyd` and third-party notices with exactly four pinned Python files
  from the source commit. Only `deployment/__init__.py` replaces a release
  file. The other three files are `deployment/sidecar_registration.py`,
  `_runtime/instance_identity.py` and `_runtime/instance_reuse.py`.
- `python/dcc_mcp_core-0.22.5+maya.9d5ba939444a.dist-info/` identifies this
  private composition, preserves `licenses/LICENSE` and `licenses/NOTICE`,
  and contains a fresh RECORD covering the active Python tree. The native
  version remains `0.22.5`. Diagnostics comparing it literally with the local
  metadata may report a difference. Confirm the manifest before accepting it.
- `upstream/` keeps the wheel's original metadata, RECORD, entry point
  declarations and SBOM as evidence. These describe the release input.
  No console scripts are installed.
- `manifest.json` identifies the release, native digest, ABI, source revision,
  source SHA-256 values and replaced baseline digest. It lists every other
  file by relative path, byte length and SHA-256. It contains no build-machine
  paths or timestamps. The same inputs and target reproduce the same pin.

The [upstream diff](https://github.com/dcc-mcp/dcc-mcp-core/compare/v0.22.5...9d5ba939444a31ed891da42c3cc9a3727834ff4c)
also includes unrelated features. This runtime keeps the release launch
contract and its compatible UUID normalizer. It does not add the optional
metadata-file writer, exchange package, newer server logic or native changes.
Both the release and pinned project declare version 0.22.5.

The [official Maya assembler](https://github.com/dcc-mcp/dcc-mcp-maya/blob/a9b13d0a1f7b178e750eb085eded1d8e7b987b96/packaging/assemble_mod.py)
binds the original wheel bytes to module provenance. Its checks should
continue to reject a modified module ZIP. Core's
[lite wheel builder](https://github.com/dcc-mcp/dcc-mcp-core/blob/9d5ba939444a31ed891da42c3cc9a3727834ff4c/scripts/build_py37_pure_wheel.py)
omits native code. This separate staging path uses the official native wheel
directly and checks its RECORD without executing packaging scripts from
the clone. It does not create a Maya module ZIP or a DCC Buddy kit.

## Trust and operation

The script checks the entire wheel size and SHA-256 before parsing its ZIP,
the package identity, tag, member names, types, sizes, RECORD, AMD64 PE header,
native digest and legal files. It queries Git through a temporary object
database view without the clone's config, checkout, hooks or replace refs.
The commit, project metadata and each selected blob are pinned by SHA-256.
There is no input switch to replace those pins. The staging process never
imports the supplied package or executes its files.

The output name is reserved exclusively. An ordinary failure unwinds files
created by this invocation. After interruption, quarantine any partial tree
and choose another new name. Verification rejects changed, missing or extra
files, links, unexpected directories and bytecode caches. For a managed
launch, expose only `<root>/python` to the matching Maya process before its
first Core import. Keep other Core copies out of the launch search path.
Use a read-only runtime or disable bytecode writes for that process.

Provide the matching Maya adapter and a compatible `dcc-mcp-server` separately.
The wheel declares `dcc-mcp-server>=0.18.17,<1.0.0`. Verify the actual sidecar
supports the registration fields and heartbeat used by the adapter. ABI3
builds also need a compatible `python3.dll` in the host's DLL search path.
On Python 3.7, metadata-only probes before the native module loads may need
the `importlib_metadata` backport. The tool does not install dependencies,
create services or edit Maya profiles.

## Acceptance and rollback

Run `python -I -S -B tests/test_core_runtime.py -v` for the offline fixture
suite. After verifying the external pin, set `$matchingPython` to the absolute
path of a trusted standalone CPython executable matching the target. Keep
the same `$root` variable. This separate acceptance step loads the trusted
extension and checks both APIs.

```powershell
$probe = @'
import sys
from pathlib import Path

runtime = Path(sys.argv[1]).resolve() / "python"
sys.path.insert(0, str(runtime))
import dcc_mcp_core
from dcc_mcp_core.deployment import confirm_sidecar_registration
from dcc_mcp_core.deployment.native_core import verify_native_core
from dcc_mcp_core._runtime.instance_reuse import decide_instance_reuse

assert Path(dcc_mcp_core.__file__).resolve().parent == runtime / "dcc_mcp_core"
report = verify_native_core()
assert report["success"] and report["native_version"] == "0.22.5", report
assert Path(sys.modules["dcc_mcp_core._core"].__file__).resolve() == runtime / "dcc_mcp_core/_core.pyd"
assert callable(confirm_sidecar_registration) and callable(decide_instance_reuse)
print(report["reason"], report["native_version"])
'@
& $matchingPython -I -S -B -c $probe $root
if ($LASTEXITCODE -ne 0) { throw 'Core load failed' }
```

In a separate licensed Maya test, check that the exact
host PID, sidecar PID and full UUID agree, stale or duplicate rows fail,
an existing session is reused, and shutdown releases registration. Test both
target ABI families before deployment.

To roll back, stop the consumers and restore their previous launcher path.
Retire only the private staging tree after checking its pin and ownership.
Keep the original wheel, clone and deployment record. Prefer a verified
official wheel containing both APIs when one becomes available.
