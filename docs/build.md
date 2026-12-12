# Build a deployment kit

The builder consumes trusted **pure-Python wheels**, an independently pinned web archive, and optionally the private Windows service build. It checks wheel RECORD hashes and rejects native payloads in Python packages. It never installs a wheel or fetches code. Build wheels with a modern Python build environment, even when their target is an older embedded interpreter.

## Prepare inputs

Start with a clean checkout of each selected project. Build the shared SDK and one or more assistant wheels with `python -m build --wheel --outdir <wheelhouse>` in each checkout. Use the matching AuroraView host adapter wheels when your studio does not already deploy them. Keep native runtime wheels specific to the host Python ABI in a separate location. Never share a CPython 3.7 native module with Python 3.11.

Copy the approved `dcc-assistant-web-0.1.0.zip` to a local release directory. Its SHA-256 must be `11b3018e1251218a355ab3ef6ded7e3ac9701762fc336c629fa2af58ee6892f2`. The SDK installer has no flag to replace this pin. The Unreal 5 dock reads that ZIP; the other Python panels use verified assets staged from it.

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
