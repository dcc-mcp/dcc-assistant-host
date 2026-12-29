"""Warm the current user's DCC Buddy UI cache from the matching running Desktop."""

import argparse
import hashlib
import sys
from contextlib import ExitStack
from pathlib import Path


def _qa_copy(installer, package, entry, assets, destination):
    """Give the legacy Maya preflight a separate, fully verified offline asset tree."""
    target, exists = installer._local_directory(destination, allow_new=True)
    cache = entry.parent.parent
    if exists or package.root in target.parents or cache in target.parents:
        raise ValueError("Choose a new QA directory outside the installation and UI cache")
    installer._private_prefix(target, exists)
    files = {
        name: (package.root / name, digest)
        for name, digest in package.files.items()
        if name.startswith("python/")
    }
    for name, digest in assets.items():
        files[installer.WEB + name] = (entry.parent / name, digest)
    files[installer.MARKER] = (
        entry.parent / ".release-sha256",
        hashlib.sha256((package.web_pin + "\n").encode("ascii")).hexdigest(),
    )
    with ExitStack() as undo:
        for directory in installer._inventory(files):
            folder = target / directory
            installer._mkdir_private(folder)
            undo.callback(folder.rmdir)
        for name, (source, digest) in files.items():
            installer._transfer(source, digest, target / name, undo)
        undo.pop_all()
    return target


def main():
    base = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--sdk-root",
        type=Path,
        default=base / ("python" if Path(__file__).parent.name == "launch" else "src"),
        help="Trusted Python root containing dcc_assistant_host (defaults to this kit or checkout)",
    )
    parser.add_argument("--qa-root", type=Path, help="New compatibility directory for Maya QA")
    parser.add_argument("--manifest-sha256", help="Trusted linked manifest digest for --qa-root")
    args = parser.parse_args()
    if bool(args.qa_root) != bool(args.manifest_sha256):
        parser.error("Use --qa-root and --manifest-sha256 together")
    root = args.sdk_root.resolve()
    if not (root / "dcc_assistant_host" / "desktop_ui.py").is_file():
        parser.error("Expected a DCC Buddy SDK with desktop_ui.py under --sdk-root")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(root))
    from dcc_assistant_host import bundle, desktop_ui, installer

    try:
        if args.qa_root:
            source, _ = installer._local_directory(root.parent)
            package = installer.Package(source, args.manifest_sha256)
            package.verify()
            if not package.linked or "maya" not in package.meta["hosts"]:
                raise ValueError("Expected a linked kit with Maya")
        entry = desktop_ui.prewarm().result()
        if args.qa_root:
            entry = _qa_copy(installer, package, entry, bundle._ASSETS, args.qa_root)
    except (bundle.NotReady, OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(entry)
    return 0


if __name__ == "__main__":
    sys.exit(main())
