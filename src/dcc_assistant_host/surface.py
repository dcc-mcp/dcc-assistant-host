"""Mount the reviewed frontend and attach its native session when the host is registered."""

from time import monotonic

from . import bundle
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


class LinkedSurface:
    """Own the wait and the eventual child for one explicitly shown native panel."""

    def __init__(self, parent, timer_type, read_context, mount, status):
        self._parent = parent
        self._read_context = read_context
        self._mount = mount
        self._status = status
        self._child = None
        self._page = self._pending = None
        self._deadline = None
        self._closed = self._shown = self._polling = False
        self._timer = timer_type(parent)
        self._timer.timeout.connect(self._poll)
        parent.destroyed.connect(self._destroyed)

    def host_shown(self):
        if not self._closed and not self._shown:
            self._shown = True
            self.retry()

    @property
    def loading(self):
        return self._deadline is not None

    def retry(self):
        if self._closed or not self._shown or self._child is not None or self.loading:
            return
        self._deadline = monotonic() + 30
        self._status("preparing")
        # Let the native show stack unwind. The first lookup can then overlap
        # the editor's next frame instead of waiting for an offline poll.
        self._timer.start(1)

    def _poll(self):
        # Native construction and show() can pump events, including close and other ticks.
        if not self.loading or self._polling:
            return
        self._polling = True
        try:
            self._advance()
        except Exception as exc:
            self._stop("failed", exc)
        finally:
            self._polling = False

    def _advance(self):
        if monotonic() >= self._deadline:
            self._stop("timeout")
            return
        if self._pending is None and not self._parent.isVisible():
            self._timer.start(250)
            return
        if self._page is None:
            from .desktop_ui import LinkedPage

            source = self._read_context()
            if not self.loading:
                return
            self._page = LinkedPage(source)
        if self._pending is None:
            self._pending = self._page.submit()
            self._timer.start(32)
            return
        if not self._pending.done():
            return
        try:
            entry = self._pending.result()
        except bundle.NotReady:
            self._stop("verify")
            return
        self._pending = None
        if entry is None:
            self._status("manual" if self._page.start_manually else "waiting")
            self._timer.start(150)
            return
        self._timer.stop()
        page = self._page
        child = self._mount(entry)
        if self._page is not page:
            child.close()
            return
        self._child = child
        self._page = self._deadline = None
        child.host_shown()
        self._status(None)

    def _cancel_work(self):
        if self._page is not None:
            self._page.cancel()
        if self._pending is not None:
            self._pending.cancel()
        self._page = self._pending = self._deadline = None

    def _stop(self, reason, error=None):
        if self.loading:
            self._timer.stop()
            self._cancel_work()
            self._status(reason, error)

    def cancel(self):
        self._stop("cancelled")

    def _destroyed(self, *_):
        # Qt owns the timer and child. Never touch their native handles during destruction.
        self._closed = True
        self._cancel_work()

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._timer.stop()
        self._cancel_work()
        if self._child is not None:
            self._child.close()
            self._child = None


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
        if self._page_loaded:
            self._timer.start(1)

    def host_shown(self):
        """Called by the dock owner only after the native show stack has unwound."""
        self._host_shown = True
        if not self._closed:
            self._timer.start(1)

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
        # The fast tick is one-shot. In particular, never spin on an unregistered
        # editor or a WebView that did not finish its initial navigation.
        self._timer.start(500)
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
