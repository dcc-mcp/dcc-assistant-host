"""Mount the reviewed frontend and attach its native session when the host is registered."""

from .desktop import DesktopSession
from .web_bridge import WebBridge


def assistant_entry_url():
    """Match the fixed origin returned by Core's get_auroraview_entry_url on all hosts."""
    return "https://auroraview.localhost/index.html"


def create_child_view(create_frontend, parent, entry, **options):
    """Pass the verified entry to the host adapter before the widget is shown.

    The adapters create Core's QtWebView directly. No create_webview window API
    or generic command bindings are installed on this child.
    """
    return create_frontend(
        parent=parent,
        frontend=entry,
        embed_mode="child",
        debug=False,
        context_menu=False,
        allow_file_protocol=False,
        allow_new_window=False,
        capture_file_drop=False,
        **options,
    )


class AssistantSurface:
    def __init__(self, view, timer_type, read_context):
        self._view = view
        self._read_context = read_context
        self._bridge = None
        self._closed = False
        self._page_loaded = False
        self._navigation_observed = False
        self._host_shown = False
        view.destroyed.connect(self._detach)
        view.loadStarted.connect(self._start_navigation)
        view.loadFinished.connect(self._finish_navigation)
        self._timer = timer_type(view)
        self._timer.timeout.connect(self._attach)
        self._timer.start(500)

    def _start_navigation(self):
        if self._closed:
            return
        self._timer.start(500)
        self._navigation_observed = True
        self._page_loaded = False

    def _finish_navigation(self, success):
        if self._closed:
            return
        self._navigation_observed = True
        self._page_loaded = success and self._view.current_url in ("", assistant_entry_url())

    def host_shown(self):
        """Called by the dock owner only after the native show stack has unwound."""
        self._host_shown = True

    def _can_attach(self):
        if self._navigation_observed:
            return self._page_loaded
        # Maya 2022's child WebView can omit both navigation events. Only
        # challenge a visible initial document after show() has returned.
        # JS still checks the exact asset URL before using the one-time nonce.
        return (
            self._host_shown
            and self._view.isVisible()
            and not self._view.is_loading
            and self._view.current_url in ("", assistant_entry_url())
        )

    def _attach(self):
        # Qt can run timers reentrantly while creating the native WebView.
        # Wait for the initial document before binding or evaluating JS.
        if self._closed:
            return
        # Broker recovery belongs to the verified document. Stop polling Qt
        # view properties after its handshake, including when the tab is hidden.
        if self._bridge is not None and self._bridge.document_ready is True:
            self._timer.stop()
            return
        if not self._can_attach():
            return
        if self._bridge is not None:
            self._bridge.bootstrap()
            return
        source = self._read_context()
        if source.instance_id is None:
            return
        self._bridge = WebBridge(
            self._view,
            assistant_entry_url(),
            source.instance_id,
            DesktopSession(source.instance_id, dcc_type=source.dcc),
            read_context=self._read_context,
            host_surface=source.dcc,
        )
        self._bridge.install()

    def close(self):
        if self._closed:
            return
        self._timer.stop()
        self._detach()
        self._view.close()

    def _detach(self, *_):
        self._closed = True
        if self._bridge is not None:
            self._bridge.close()
            self._bridge = None
