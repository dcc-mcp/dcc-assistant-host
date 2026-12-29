# DCC Buddy offline distribution

This tool wraps one reviewed inner DCC Buddy kit into a deterministic,
self-installing ZIP. The wrapper uses only Python's standard library.

## Build

The trusted builder supplies the exact inner kit and receipt. The receipt must
name that inner archive and pin its SHA-256, manifest, installer and Web
release.

    python -I -S -B tools/build_distribution.py ^
      --archive path\DCC-Buddy-0.1.11.zip ^
      --receipt path\receipt.json ^
      --output dist\DCC-Buddy-0.1.11-Desktop.zip

For a linked kit, pass its linked receipt. For a kit containing the native
service, pass the service receipt. The distribution mode is inferred from the
manifest. Use --distribution desktop, linked or standalone to require an
explicit mode. The output is deterministic because ZIP timestamps, ordering and
metadata are fixed.

Before publishing, independently hash the outer ZIP. The builder does not
contact a service, start a DCC, inspect a user installation or execute payload
code.

## Use

The outer ZIP contains the entry point, the trusted installer, the release
receipt, a short guide and the exact inner archive. It is executable directly.

    python -I -S -B DCC-Buddy-0.1.11-Desktop.zip verify
    python -I -S -B DCC-Buddy-0.1.11-Desktop.zip install --prefix C:\private\DCC-Buddy
    python -I -S -B DCC-Buddy-0.1.11-Desktop.zip doctor --prefix C:\private\DCC-Buddy
    python -I -S -B DCC-Buddy-0.1.11-Desktop.zip rollback --prefix C:\private\DCC-Buddy
    python -I -S -B DCC-Buddy-0.1.11-Desktop.zip uninstall --prefix C:\private\DCC-Buddy

verify checks the outer inventory, inner ZIP paths, duplicate names, link bits,
member limits, fixed manifest inventory, receipt digests and the installer
bytes. It writes nothing. install performs all of those checks before creating
or changing the prefix, extracts into a temporary source tree, then uses the
existing installer transaction functions. doctor, rollback and uninstall use
the existing installer verification and transaction functions.

No command starts a DCC, Desktop, Gateway or service. No command changes host
preferences, firewall rules, plugin trust or global startup settings. Keep
host consumers closed before rollback or uninstall.
