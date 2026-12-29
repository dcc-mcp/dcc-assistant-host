# Shared DCC Buddy page for native hosts

All hosts with the same reviewed SDK web digest can share one local copy of the
page. The SDK uses CPython 3.7+ and the standard library. It needs no configured
port, server URL, access token, browser login or host-specific page.

## Choose the loading path

| Host installation | Local lookup order |
| --- | --- |
| Full offline kit, default calls | Its own verified `_web` only |
| Full kit with `prefer_desktop=True` | Verified shared cache, then its own verified `_web` |
| Linked kit from `make_linked_kit.py` | Verified shared cache only, automatic background recovery on a miss |
| Bare SDK without `_web` or a linked marker | Read-only shared cache lookup |

An existing damaged `_web` fails the default check. Keep managed installations
intact. Removing files from an existing kit invalidates its manifest. The
standalone checkout pins 0.1.0. A linked kit keeps the exact web version,
archive digest and per-file pins of its source kit.

## Install a linked kit

Use the signed-off ZIP digest and **new linked manifest digest** from the
publisher's trusted build record. A matching Desktop can run before or after
installation. Use a dedicated prefix and a normal user account. The following
PowerShell example assumes `$trustedZipSha256` and `$linkedPin` are set.

```powershell
$zip = (Resolve-Path .\DCC-Buddy-Maya-Linked-0.1.10.zip).Path
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $trustedZipSha256) {
    throw 'Unexpected linked ZIP'
}
$review = Join-Path $env:TEMP ("dcc-buddy-review-" + [guid]::NewGuid())
Expand-Archive -LiteralPath $zip -DestinationPath $review
$source = Join-Path $review 'DCC-Buddy'
$setup = Join-Path $source 'installer.py'
$prefix = Join-Path $env:LOCALAPPDATA 'DCC-Buddy-Linked'
vx python -I -S -B "$setup" install --source "$source" --prefix "$prefix" --manifest-sha256 "$linkedPin"
if ($LASTEXITCODE) { throw 'Installation failed' }
vx python -I -S -B "$setup" doctor --prefix "$prefix" --manifest-sha256 "$linkedPin"
$current = Join-Path $prefix 'current'
```

Use the selected host's existing script runner on its UI thread to run
`current/launch/open_maya.py`, `open_houdini.py` or `open_3dsmax.py` if present.
Only the hosts listed in the new manifest are included. The same external
[AuroraView runtime](auroraview-runtime.md) and [Core host integration](core-runtime.md)
as the full kit are required. The linked ZIP includes the Python adapters.
It installs no native libraries, service, host preferences or startup hooks.

The installation result includes `desktop_ui`. With `ready`, the worker verified
the cached page or fetched it from Desktop. With `pending`, the host files are
installed. Open the Qt panel to request Desktop activation and load the verified
page in place. When automatic launch is disabled or unavailable, start Desktop
manually. Reuse the same panel's retry action if its wait expired.
To wait outside the GUI and see the result, run the installed prewarmer.

```powershell
vx python -I -S -B "$current\launch\prewarm_desktop_ui.py"
```

Repeating the pinned install also rechecks the cache. Only a trusted linked
`install` runs a separate isolated Python worker after publication. The installer
copies its verified source dependencies into a clean temporary directory and
never imports installed bytecode or host plug-ins. `doctor` checks both package
slots independently of service availability. Full installs, `doctor`, `rollback`
and `uninstall` remain offline. Use this version of the installer for a prefix
containing linked slots. Keep the extracted installer outside the prefix.

```powershell
# Exchange the two slots after an upgrade, with the host closed.
vx python -I -S -B "$setup" rollback --prefix "$prefix"
# To remove a verified installation, run this separately when needed.
vx python -I -S -B "$setup" uninstall --prefix "$prefix"
```

Uninstall leaves the shared cache for other hosts. An older installer that
requires an embedded web tree cannot manage linked slots.

## Produce a linked release

Extract a trusted offline kit after verifying its ZIP. Pass the original
manifest digest from its independent build record. Use a new output file.

```powershell
vx python -I -S -B tools/make_linked_kit.py --source "$fullRoot" --manifest-sha256 "$fullPin" --host maya --output .\DCC-Buddy-Maya-Linked-0.1.10.zip
```

Repeat `--host` or omit it to select all available Qt hosts. Publish the ZIP and
the printed hashes through trusted release channels. The builder validates the
entire source with `installer.Package`, compares the static SDK inventory with
the full web files, and preserves the reviewed host and transport sources.
The checkout supplies the linked loader, installer and warm-up script. The
new `dcc-buddy/linked-ui/v1` manifest binds the original manifest SHA-256,
the asset inventory and `python/dcc_assistant_host/linked-ui.sha256`. There is
no `_web`, native service, inner web ZIP, machine configuration or credential file.

Unreal's menu and dock consume the exact original inner ZIP. Keep using the
full Unreal kit until its adapter accepts a separately verified archive from
the native cache. Repacking extracted files changes the ZIP digest. Blender's
AuroraView adapter imports its own `assets/scene.html` even on its window path.
Use its full kit until that adapter can run without the demo resource. Both
hosts are excluded from the linked manifest and explicit selection is rejected.

## Existing Maya QA launcher

The legacy launcher checks `_web/index.html`, `host.js` and the release marker
before loading the SDK. For this launcher only, generate a fresh compatibility
directory outside the installation. It contains verified copies of the Python
tree and all cached web files. Its linked marker keeps the running SDK on the
shared cache. The directory is disposable and is never an installer source.

```powershell
# Keep the existing QA environment, including the Core and AuroraView roots.
$env:CUEMESH_HOME = $env:DCC_BUDDY_QA_CUEMESH_HOME
$qaKit = Join-Path $env:LOCALAPPDATA ("DCC-Buddy-QA-" + [guid]::NewGuid())
vx python -I -S -B "$current\launch\prewarm_desktop_ui.py" --qa-root "$qaKit" --manifest-sha256 "$linkedPin"
if ($LASTEXITCODE) { throw 'QA cache preparation failed' }
$env:DCC_BUDDY_QA_KIT = $qaKit
vx python -I -S -B "$qaLauncher\launch.py" check
```

`$qaLauncher` is the existing Maya QA directory. `check` is a static preflight.
Use the same environment for a separately authorized interactive launch.

## Native host API

`bundle.packaged_entry()` returns the verified local `index.html` path.
`bundle.packaged_assets()` returns the root, a fresh digest map and the ordered
stylesheet names. Both accept the keyword-only `prefer_desktop=True`. All
verification on the calling thread is local. A marked linked kit schedules
one background prewarm on a recoverable miss and raises `bundle.NotReady`
immediately. `desktop_ui.cached_entry()` always checks only the shared cache.

For a thin or explicitly linked host, start prewarming during native startup.
Keep the returned future and check completion from the host's existing event loop.

```python
from dcc_assistant_host import bundle, desktop_ui

pending = desktop_ui.prewarm()


def ready_entry():
    if not pending.done():
        return None
    pending.result()  # Raises bundle.NotReady on a failed prewarm.
    return bundle.packaged_entry(prefer_desktop=True)
```

Call `prewarm()` again after the matching Desktop starts or the service recovers.
It returns a `concurrent.futures.Future` resolving to the verified local path.
Only its worker can contact Desktop. Never block the GUI on a pending future or
touch widgets in a worker callback. A full kit can open its local fallback
immediately via `packaged_entry(prefer_desktop=True)`, even during prewarming.

Pass the local path or verified manifest through the existing AuroraView asset
mount. Keep the trusted entry at `https://auroraview.localhost/index.html`.
Never navigate a WebView to the loopback endpoint or expose prewarming as a
JavaScript binding. Static assets grant no native capabilities. The existing
document handshake, instance checks, grants and session lifetime still apply.
After Desktop exits, the verified page remains available. Session operations
still need the broker.

## Prewarm from a launcher or installer

Run the standalone script in the SDK checkout as the same user as the DCC.
Point it at the trusted **Python root** of the matching SDK. The default is the
checkout's `src` directory. The script imports that SDK and waits outside the GUI.

```powershell
$sdk = Join-Path $env:LOCALAPPDATA 'DCC-Buddy-Linked\current\python'
vx python -I -S -B tools/prewarm_desktop_ui.py --sdk-root "$sdk"
```

Exit code 0 prints the verified entry. Code 1 reports a recoverable failure
without printing response data. The script never starts Desktop, installs a
package or modifies the SDK. A cache hit skips endpoint discovery and all HTTP.

## Trust and recovery

- The worker obtains the dynamic port and descriptor identity from
  `desktop.desktop_endpoint(with_identity=True)` and checks both again after
  transfer. It sends one direct GET to
  `http://127.0.0.1:<port>/assistant/v1/ui/<PIN.sha256>/bundle.zip`.
  It accepts no URL override, bypasses proxies and redirects, and sends no
  cookie or bearer credential.
- The SDK verifies SHA-256 over the original bytes before parsing the ZIP.
  It limits both transfer and expansion to 32 MiB, allows at most 512 regular
  entries and checks the exact SDK file names and individual SHA-256 values
  before writing any assets.
  Every mount rechecks the marker, directory inventory and contents. Other
  versions, unexpected files, links and Windows reparse points fail closed.
- Windows stores the tree under `%LOCALAPPDATA%\dcc-buddy-ui-cache\<sha256>`.
  Other platforms use `~/.dcc-buddy-ui-cache/<sha256>`. Only verified static
  content and a release marker enter the mounted directory. Credentials and the
  downloaded ZIP are never persisted.
- Concurrent calls share a worker future. A per-digest file lock coordinates
  processes. The writer verifies a private staging directory before renaming it
  into place. An interrupted download cannot publish a partial page. A later
  successful prewarm preserves corrupt regular files in a sibling
  `.damaged-*` directory. Unexpected names or links require inspection of the
  affected cache directory before retrying. No other digest is used as fallback.

## Verify a release without opening a DCC

The tests use temporary homes, a loopback fixture and isolated SDK copies.
The real kit test accepts an extracted source and its trusted digest. The
legacy 0.1.6 web archive test remains independent.

```powershell
$env:DCC_BUDDY_TEST_LINKED_ARCHIVE = (Resolve-Path .\dcc-assistant-web-0.1.6.zip).Path
$env:DCC_BUDDY_TEST_FULL_KIT = $fullRoot
$env:DCC_BUDDY_TEST_FULL_MANIFEST = $fullPin
vx python@3.7.9 -I -S -B -m unittest discover -s tests -p test_desktop_ui.py -v
vx python@3.7.9 -I -S -B -m unittest discover -s tests -p test_linked_kit.py -v
vx just check
```


## Open a reply target

A linked workbench negotiates actions with the local Desktop for the current
document, panel frame and editor. The 0.1.10 build can reveal an existing file
in the native file manager inside a project chosen for this frame. It can also
reveal the bound Maya scene. The action never executes the file. Maya object
links require a unique transform in the same scene. A click asks the registered
instance to replace its selection, then reads the selection back. Ambiguous
matches, an expired frame and a changed file stop the action.

Only a deliberate click may start either operation. A late or missing receipt
does not cause a second selection. Older releases and hosts without negotiated
support keep the reply text readable without offering that action.

## Review media without leaving the editor

Drop files over the linked conversation or paste an image into its focused
composer. The selected runtime owns the attachment limits. A local video can
be previewed before sending. Opening a preview does not grant the model
access to its bytes. Expand the player inside the panel and use Escape to
return to the draft. No camera, timeline or scene object is created.

For a video referenced in a settled reply, the workbench offers playback only
inside the selected project. The local service must also authorize the
canonical file. Supported link extensions are MP4, WebM and MOV. The host
WebView must support the codec. A video link does not launch another application
or open an unrestricted file URL.

## Diagnose a missing workbench

On Windows, two profiles can report the same port when one listener uses a
wildcard address. The SDK checks the native owner of both listeners and rejects
ambiguous matches. A matching Desktop can choose a free loopback port when its
implicit default is occupied. An explicit port remains fixed. Check the
current profile's endpoint descriptors after a restart. Keep the editor and
Desktop on the same local profile without changing firewall or LAN settings.
