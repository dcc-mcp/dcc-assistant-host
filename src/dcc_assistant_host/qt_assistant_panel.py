"""Shared Qt wrapper for the reviewed DCC Buddy bundle."""

import sys
from time import monotonic

from .context import SourceContext

_MESSAGES = {
    "starting": (
        "Starting DCC Buddy Desktop…",
        "正在启动 DCC Buddy 桌面端…",
        "DCC Buddy デスクトップを起動中…",
    ),
    "waiting": (
        "Waiting for DCC Buddy Desktop…",
        "正在等待 DCC Buddy 桌面端…",
        "DCC Buddy デスクトップを待機中…",
    ),
    "downloading": ("Downloading chat files…", "正在下载对话文件…", "ファイルをダウンロード中…"),
    "verifying": ("Verifying chat files…", "正在校验对话文件…", "ファイルを検証中…"),
    "opening": ("Opening chat…", "正在打开对话…", "チャットを開いています…"),
    "connecting": (
        "Connecting to this scene…",
        "正在连接当前场景…",
        "現在のシーンに接続中…",
    ),
    "manual": (
        "Start DCC Buddy Desktop. The panel will open automatically.",
        "请启动 DCC Buddy 桌面端，面板会自动打开。",
        "DCC Buddy デスクトップを起動してください。パネルが自動で開きます。",
    ),
    "timeout": (
        "The panel took too long to load. Check that DCC Buddy Desktop is running and retry.",
        "面板加载超时。请确认 DCC Buddy 桌面端正在运行，然后重试。",
        "タイムアウトしました。DCC Buddy デスクトップの起動を確認し、再試行してください。",
    ),
    "verify": (
        "Could not verify the panel files. Check the DCC Buddy kit and Desktop version.",
        "面板文件未通过校验。请检查 DCC Buddy 套件和桌面端版本。",
        "パネルを検証できません。DCC Buddy キットとデスクトップのバージョンをご確認ください。",
    ),
    "view_failed": (
        "Chat could not open. Retry to create a new view.",
        "对话视图未能打开。请重试以重新创建视图。",
        "チャットを開けません。再試行してビューを作り直してください。",
    ),
    "view_timeout": (
        "Chat did not load in time. Retry to reopen it.",
        "对话加载超时。请重试。",
        "チャットの読み込みがタイムアウトしました。再試行してください。",
    ),
    "connect_timeout": (
        "Connection timed out. Check Desktop and the host plug-in, then retry.",
        "连接当前场景超时。请检查桌面端和宿主插件，然后重试。",
        "接続がタイムアウトしました。デスクトップとプラグインを確認し、再試行してください。",
    ),
    "failed": (
        "Could not open the DCC Buddy panel. Check the host integration and retry.",
        "无法打开 DCC Buddy 面板。请检查宿主集成，然后重试。",
        "DCC Buddy パネルを開けません。ホスト連携を確認し、再試行してください。",
    ),
    "cancelled": ("Panel loading cancelled.", "已取消加载面板。", "読み込みをキャンセルしました。"),
    "cancel": ("Cancel", "取消", "キャンセル"),
    "retry": ("Retry", "重试", "再試行"),
}


def read_server_context(module, dcc):
    getter = getattr(sys.modules.get(module), "get_server", None)
    try:
        server = getter() if callable(getter) else None
        value = getattr(server, "instance_id", None)
        if not getattr(server, "is_running", True):
            value = None
    except (AttributeError, RuntimeError):
        value = None
    return SourceContext(instance_id=value, source=f"{dcc}-panel", dcc=dcc)


def linked_panel(parent, layout, timer_type, read_context, mount, *, language="", diagnose=None):
    """Leave ordinary kits on their synchronous offline path without importing Qt."""
    from . import desktop_ui

    if desktop_ui.is_linked() is False:
        return None

    from qtpy import QtCore, QtWidgets

    from .surface import LinkedSurface

    locale = (language or QtCore.QLocale.system().name()).lower().replace("-", "_").split("_")[0]
    if locale == "cn":
        locale = "zh"
    index = {"zh": 1, "ja": 2}.get(locale, 0)
    label = button = row = previous = None
    changed = 0.0

    def controls():
        # One stable, wrapping row above the native HWND. A short cache hit
        # changes neither the layout nor the text before the child appears.
        notice = QtWidgets.QLabel(parent)
        notice.setTextFormat(QtCore.Qt.PlainText)
        notice.setWordWrap(True)
        notice.setMinimumWidth(0)
        action = QtWidgets.QPushButton(parent)
        action.setAutoDefault(False)

        def clicked(*_):
            if action is not button:
                return
            if panel.loading:
                panel.cancel()
            else:
                panel.retry()

        action.clicked.connect(clicked)
        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(12, 8, 12, 8)
        bar.setSpacing(8)
        bar.addWidget(notice, 1)
        bar.addWidget(action)
        layout.insertLayout(0, bar)
        layout.setAlignment(bar, QtCore.Qt.AlignTop)
        return notice, action, bar

    def remove_controls():
        for widget in (label, button):
            widget.hide()
            row.removeWidget(widget)
            widget.deleteLater()
        layout.removeItem(row)
        row.deleteLater()

    def status(state, error=None):
        nonlocal previous, changed, label, button, row
        if state == "preparing":
            if previous == "opening":
                changed = monotonic()
                return
            if row is not None:
                # A retry gets its own action so queued clicks on the failed
                # attempt cannot cancel a new one.
                remove_controls()
                label = button = row = None
            state = "opening"
        if previous == state:
            return
        if state is None:
            remove_controls()
            label = button = row = previous = None
            changed = 0.0
            return
        now = monotonic()
        # Suppress transient text changes, never delay mounting or a failure.
        if state in ("downloading", "verifying", "waiting", "connecting") and now - changed < 0.18:
            return
        if row is None:
            label, button, row = controls()
        previous, changed = state, now
        # Only the host's closed diagnostic vocabulary may replace the generic message.
        message = diagnose(error, locale) if error is not None and diagnose else None
        label.setText(message or _MESSAGES[state][index])
        action = "cancel" if panel.loading or state == "opening" else "retry"
        button.setText(_MESSAGES[action][index])

    def notify(timer):
        def completed(future):
            # Queue onto the parent's Qt thread, including when add_done_callback
            # runs inline. The owned single-shot timer is also the watchdog.
            if not future.cancelled():
                try:
                    QtCore.QMetaObject.invokeMethod(timer, "timeout", QtCore.Qt.QueuedConnection)
                except (RuntimeError, TypeError):
                    pass  # Parent already deleted, or a binding without this overload.

        return completed

    panel = LinkedSurface(parent, timer_type, read_context, mount, status, notify=notify)
    status("preparing")
    return panel


def create_panel(create_view, read_context, parent=None):
    from qtpy import QtCore, QtWidgets

    from .bundle import packaged_entry
    from .surface import AssistantSurface, LinkedSurface, create_child_view

    class AssistantPanel(QtWidgets.QWidget):
        assistant = None

        def showEvent(self, event):
            super().showEvent(event)
            # A host-owned Python pane can be shown without the floating window helper.
            if isinstance(self.assistant, LinkedSurface):
                self.assistant.host_shown()

        def dispose(self):
            assistant = self.assistant
            self.assistant = None
            if assistant is not None:
                assistant.close()

        def closeEvent(self, event):
            self.dispose()
            super().closeEvent(event)

    panel = AssistantPanel(parent)
    layout = QtWidgets.QVBoxLayout(panel)
    layout.setContentsMargins(0, 0, 0, 0)

    def mount(entry):
        view = create_child_view(create_view, panel, entry)
        child = None
        try:
            child = AssistantSurface(view, QtCore.QTimer, read_context=read_context)
            layout.addWidget(view)
            if panel.isVisible():
                view.show()
            return child
        except Exception:
            try:
                (child if child is not None else view).close()
            finally:
                view.deleteLater()
            raise

    try:
        panel.assistant = linked_panel(panel, layout, QtCore.QTimer, read_context, mount)
        if panel.assistant is None:
            panel.assistant = mount(packaged_entry())
        return panel
    except Exception:
        panel.dispose()
        panel.deleteLater()
        raise


def configure_tool_window(panel, title, on_destroyed):
    from qtpy import QtCore

    panel.setWindowFlag(QtCore.Qt.Tool)
    panel.setAttribute(QtCore.Qt.WA_DeleteOnClose)
    panel.destroyed.connect(on_destroyed)
    panel.setWindowTitle(title)
