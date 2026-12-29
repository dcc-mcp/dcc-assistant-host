"""The only frontend this host may load is a reviewed build from dcc-mcp/dcc-assistant."""

import hashlib
import os
from html.parser import HTMLParser
from pathlib import Path
from typing import NamedTuple, Optional


class Release(NamedTuple):
    version: str
    sha256: str

    @property
    def filename(self):
        return "dcc-assistant-web-{}.zip".format(self.version)


# Set in a reviewed host update after the shared frontend is released and tested
# disconnected. Never derive this value from a download, env var or CLI flag.
PIN: Optional[Release] = Release(
    "0.1.0", "11b3018e1251218a355ab3ef6ded7e3ac9701762fc336c629fa2af58ee6892f2"
)


# The digest of the ZIP alone cannot authenticate unpacked, mutable files.
_ASSETS = {
    "LICENSE": ("996ccdd37e61acff5617165b3b209bf9f6b5ff8736c9af6b9fe5d13ef4eb215e"),
    "NOTICE": ("8f0bb06816092cfc7c385430863891af68d477e54f5d0ca20ee5182cad357852"),
    "TRADEMARKS.md": ("65be4a05a4815a880316193a8215483fb26244d352e9345fa8b2a1e3c2db49bb"),
    "assets/Markdown-DFW2187q.js": (
        "23b4639ddeb7b06cdad815b041a7854a9054a84919f9ce89cc19b5de8868804f"
    ),
    "assets/host-DLWrA0wM.js": ("f6aed57376116d71b8dbf5532b884974f2edf968c3d561bf201280563a9f206c"),
    "assets/index-D19MB-wU.js": (
        "f1ab1c4c3c990e090810bcd161affc2dc4197cc6a40b57b862263839533508e0"
    ),
    "assets/index-DG2wwwpw.css": (
        "404e3b0fd7af09cba044e8a48097ed2fe362197e2c33b376b4b2aca77e6709f9"
    ),
    "host.js": ("2976f36dc38fb62fd8d19a7d3ce1826cf5d8e44185dc5b9f0aaf9ba9947137be"),
    "index.html": ("d50f045fe7e63968f347b9ab207e8dbe8e2921eea2dbe5e8b783d1fed75507b0"),
    "legal/THIRD-PARTY-NOTICES.txt": (
        "5d80fb03edc47ccb92e213e5db5577f63aff36e25e315a90c1a59f4559b2c7e6"
    ),
    "legal/agent-ui-LICENSE": ("d65fdd984e839b976cd57e1d6a84b8ad3a1e1ee501592f7de9beea73a5f7325b"),
}


class NotReady(RuntimeError):
    pass


class _Styles(HTMLParser):
    """Keep the reviewed entry's stylesheet order. Never copy its executable markup."""

    def __init__(self):
        super().__init__()
        self.files = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag != "link" or values.get("rel") != "stylesheet":
            return
        name = values.get("href") or ""
        if name.startswith("./"):
            name = name[2:]
        if not (name.startswith("assets/") and name.endswith(".css") and name in _ASSETS):
            raise NotReady("Only pinned stylesheet assets are supported")
        self.files.append(name)


def _verify_assets(root):
    seen = set()
    for item in root.rglob("*"):
        if item.is_symlink() or item.resolve() != item:
            return False
        if item.is_dir():
            continue
        name = item.relative_to(root).as_posix()
        if name == ".release-sha256":
            continue
        if name not in _ASSETS or not item.is_file() or item.stat().st_size > 128 * 1024 * 1024:
            return False
        if hashlib.sha256(item.read_bytes()).hexdigest() != _ASSETS[name]:
            return False
        seen.add(name)
    return seen == set(_ASSETS)


def packaged_entry(*, prefer_desktop=False) -> Path:
    """Resolve a verified local entry. Never discover, launch or contact Desktop here."""
    if PIN is None:
        raise NotReady("No reviewed DCC Assistant web release is pinned in this installation.")
    root = Path(__file__).resolve().parent / "_web"
    linked = root.with_name("linked-ui.sha256")
    if __package__ and os.path.lexists(str(linked)):
        from .desktop_ui import linked_entry

        return linked_entry(linked)
    # A damaged full kit is not a thin installation. Keep the offline path
    # independent of Desktop, including when inspecting a standalone kit copy.
    thin = not os.path.lexists(str(root))
    if __package__ and (prefer_desktop is True or thin):
        from .desktop_ui import cached_entry

        try:
            return cached_entry()
        except NotReady:
            if thin:
                raise
    marker = root / ".release-sha256"
    entry = root / "index.html"
    try:
        if not root.is_symlink() and not entry.is_symlink() and entry.is_file():
            if (
                root.resolve() == root
                and not marker.is_symlink()
                and marker.read_text(encoding="ascii").strip() == PIN.sha256
                and _verify_assets(root)
            ):
                return entry
    except (OSError, UnicodeError):
        pass
    raise NotReady("The pinned web bundle is missing from this installation. Reinstall the wheel.")


def packaged_assets(*, prefer_desktop=False):
    """Return a fresh pinned manifest for renderers that recheck every asset at mount."""
    entry = packaged_entry(prefer_desktop=prefer_desktop)
    try:
        data = entry.read_bytes()
    except OSError:
        raise NotReady("The reviewed host entry changed. Retry opening DCC Buddy.") from None
    if "host.js" not in _ASSETS or hashlib.sha256(data).hexdigest() != _ASSETS["index.html"]:
        raise NotReady("The reviewed host entry could not be verified")
    styles = _Styles()
    styles.feed(data.decode("utf-8"))
    styles.close()
    return entry.parent, dict(_ASSETS), tuple(styles.files)
