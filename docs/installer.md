# Install DCC Buddy offline

Use the standalone [installer.py](../src/dcc_assistant_host/installer.py) with
CPython 3.7 or later. It uses only the standard library. It installs the
extracted files and switches releases. It never registers a host, edits user
preferences, contacts a network service or starts DCC Buddy, a GUI or a DCC.

## Prepare a private installation

1. Obtain the installer itself from a trusted source. If the kit includes
   `installer.py`, verify the script independently **before** running it.
   An installer cannot authenticate itself after it has started. Keep a
   verified copy outside both trees for rollback and removal.
2. Obtain the SHA-256 of the **exact bytes of `DCC-Buddy/manifest.json`** from
   the release owner over an authenticated channel. Save it with the release
   record. The ZIP hash, the web hash and a digest calculated from an
   untrusted extraction cannot authenticate this manifest.
3. Use a trusted local Python installation. A regular user account is sufficient.
   The installer never requests elevation. A Windows studio shell that is already
   elevated may install only inside the current user's LocalAppData directory.
   The Windows installer creates each directory with a protected access list
   for the installing account, SYSTEM and Administrators. This lets a regular
   editor running as the same account open the files even if Windows assigns
   ownership to the Administrators group. The installer leaves existing
   access lists unchanged. If an older build passes an elevated doctor check
   but the editor cannot import the SDK or read its ZIP, install the fixed
   build under a fresh private prefix and test it from the editor.
   Close consumers of this installation before making changes. Choose a new
   directory under an existing private local parent writable only by you.
   Keep the source and prefix separate. Do not use shared storage, redirected
   folders, links, junctions, system directories or a synchronized workspace.
   Do not nest one installation inside another. Windows drive roots and
   common shared locations are rejected. You are responsible for the ACLs
   on your private parent directory. No particular user name, virtual
   environment, SDK installation or environment variable is required.

## Install and check

The following PowerShell example uses a trusted installer in the working
directory. Run each command separately and stop on a nonzero exit code.

```powershell
$source = Join-Path $HOME 'Downloads\DCC-Buddy'
$prefix = Join-Path $env:LOCALAPPDATA 'DCC Buddy'
$pin = Read-Host 'Trusted manifest SHA-256'
python -I -S -B .\installer.py install --source $source --manifest-sha256 $pin --prefix $prefix
python -I -S -B .\installer.py doctor --prefix $prefix --manifest-sha256 $pin
```

`python installer.py` also works. Prefer `-I -S -B` to isolate interpreter
startup from environment settings, site hooks and bytecode writes. Startup
hooks can run before any script has control. The installer never adds the kit
or installation to the Python search path and never imports the payload.

The same commands handle both package variants. The pinned manifest selects
the variant. A **Desktop-only** kit omits the native service. A **standalone**
kit includes the service and its digest marker. You can upgrade or roll back
between variants without retaining a stale service in the active directory.

On first install the prefix must be absent. The installer refuses to adopt
even an empty directory. The following example shows the standalone layout.

```text
<prefix>/
  .dcc-buddy.json
  current/
    manifest.json
    python/
      dcc_assistant_host/
        _native/dcc-buddy-service.exe
        _native/.service-sha256
        _web/index.html
      <host>_assistant/
  previous/                 (after an upgrade)
```

Give the separate host registration tool **`<prefix>/current/python`**.
Keep host configuration, logs and user data outside the prefix. The installer
preserves all listed files at their original relative paths.
These may include Python modules and package data, `unreal/dcc-assistant-web-<version>.zip`,
`launch/`, `licenses/`, `README.md` and `installer.py`. No wheel metadata is
required. Launchers and archives are copied as data.

## Change or remove a release

- **Upgrade** by running `install` again with the new kit and its independent
  manifest pin. The digest identifies the release. The installer keeps one
  previous release. Reinstalling the same digest rechecks both the source
  and installation without rotating either slot.
- **Inspect** with `doctor`. It reads both installed releases and the receipt
  without writing anything. The optional pin checks the active release against
  an external record.

```powershell
python -I -S -B .\installer.py doctor --prefix $prefix
```

### Roll back

Exchange the two verified releases. A second rollback reverses that exchange.
The extracted kit is unnecessary.

```powershell
python -I -S -B .\installer.py rollback --prefix $prefix
```

### Uninstall

Remove any host registrations separately first. Uninstall removes both
verified releases, the receipt and the private prefix. It leaves the source
and host configuration alone.

```powershell
python -I -S -B .\installer.py uninstall --prefix $prefix
```

### Read the result

On success, exit code `0` accompanies one JSON object on stdout. Archive it
outside the prefix if you need an audit trail. It includes `action`, `prefix`,
`current` and `previous`. The last two fields hold manifest SHA-256 values
or `null` for absent slots. `doctor` also reports `cache_files` across both
slots. Exit code `1` signals a refusal or an I/O failure. Exit code `2`
signals a command-line error. Diagnostics go to stderr.

## Release contract

- Supply an extracted directory containing a UTF-8 JSON object in
  `manifest.json` (up to 8 MiB). Its `files` object maps each relative file
  path to a 64-digit hexadecimal SHA-256. List every payload file exactly
  once, excluding the manifest itself. Duplicate JSON keys are invalid.
  Additional metadata stays in the authenticated manifest and cannot choose
  installation paths or run hooks.
- Use printable UTF-8 relative names and forward slashes, up to 32,768 files,
  512 characters per path and 64 components per path. Interior spaces are
  allowed. Device names, trailing spaces or dots, Windows reserved characters,
  case or Unicode normalization collisions, file/directory conflicts,
  traversal, bytecode and cache paths are invalid. Only the two exact SDK
  marker paths described below may contain a dot-prefixed component.
- Both variants include a nonempty `python/dcc_assistant_host/_web/index.html`.
  When web metadata is present, `web.sha256` must match the listed
  `python/dcc_assistant_host/_web/.release-sha256`. The manifest pins each
  extracted asset separately. For a [0.1.1 integration build](build.md#build-an-isolated-web-011-kit),
  use the kit's own `manifest_sha256` for install and doctor. Both 0.1.0
  and 0.1.1 use the same installer. Keep the installed SDK and its web
  directory together when switching versions. Host registration and runtime
  compatibility checks belong to the host deployment tools.
- For **Desktop-only**, set `"service": null` explicitly. Omit the entire
  `python/dcc_assistant_host/_native` directory, including empty directories.
- For **standalone**, set `service.sha256` to the lowercase SHA-256 of
  `python/dcc_assistant_host/_native/dcc-buddy-service.exe`. If specified,
  `service.name` must be `dcc-buddy-service.exe`. Write
  `python/dcc_assistant_host/_native/.service-sha256` with exactly the same
  64 lowercase ASCII hex digits followed by one LF byte. Use binary output
  to avoid a BOM or Windows CRLF translation. List both the nonempty EXE
  and the marker in `files`. The marker's file digest covers all 65 bytes.
  Missing service metadata, mixed variants and marker mismatches are rejected.
- Only plain files and directories are accepted. The installer rejects
  missing, changed or extra entries, links, hard-linked files and Windows
  reparse points. It checks every directory component before resolving paths.
  The only disposable entries are ordinary CPython `__pycache__` files beside
  matching listed Python modules under `python/`. Cache recognition checks
  the module name, CPython tag and bytecode header shape. It cannot establish
  the authenticity of executable bytecode. The installer never copies or
  imports caches. It discards them before reactivating an older slot and
  when removing a release. A same-release check leaves them in place.

## Failure handling and trust boundary

The local receipt binds the canonical prefix and filesystem directory identity
to the manifest pins for both slots. Rewriting a payload and its manifest
cannot update the receipt. Protect the entire private directory, including
its parent. A writer able to replace both the receipt and payload can forge
local state. Compare the reported pins to the external release record before
trusting a recovered installation. Keep other writers out during an operation.

The installer stages and hashes a fresh copy inside the prefix, verifies it
again on disk, checks the existing slots and uses same-volume renames. It
replaces the receipt last. Ordinary errors before that commit unwind the
renames. Deletion uses only verified names. No command forces an overwrite
of user changes or recursively deletes an unknown tree.

A sequence of renames and deletions cannot be atomic across a power loss.
An interrupted operation or a cleanup failure can leave
`.dcc-buddy-transaction` in place. Further operations then refuse to proceed.
If anything looks wrong, preserve the tree for review. Close other consumers,
check the diagnostics and retry `doctor`. For a damaged or interrupted
installation, use a verified kit and a fresh private prefix. Keep the old
tree until you have accounted for all user files. Never bypass a refusal by
editing the receipt or deleting a transaction directory blindly.

## Test the installer in isolation

From the SDK checkout, run the standalone suite in a regular user shell.
It uses disposable fixtures with inert service bytes. It never loads a host.

```powershell
python -I -S -B .\tests\test_installer.py -v
```
