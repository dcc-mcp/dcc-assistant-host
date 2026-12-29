"""Shared Qt wrapper for the reviewed DCC Buddy bundle."""

import sys

from .context import SourceContext

_MESSAGES = {
    "preparing": (
        "Preparing the DCC Buddy panel…",
        "正在准备 DCC Buddy 面板…",
        "DCC Buddy のパネルを準備しています…",
    ),
    "waiting": (
        "Waiting for DCC Buddy Desktop. The panel will open automatically.",
        "正在等待 DCC Buddy 桌面端启动，面板会自动打开。",
        "DCC Buddy デスクトップの起動後、パネルが自動で開きます。",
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

    if not desktop_ui.is_linked():
        return None

    from qtpy import QtCore, QtWidgets

    from .surface import LinkedSurface

    locale = language or QtCore.QLocale.system().name().partition("_")[0]
    index = {"zh": 1, "ja": 2}.get(locale, 0)
    label = QtWidgets.QLabel(parent)
    label.setTextFormat(QtCore.Qt.PlainText)
    label.setAlignment(QtCore.Qt.AlignCenter)
    label.setWordWrap(True)
    label.setMargin(16)
    button = QtWidgets.QPushButton(parent)
    button.setAutoDefault(False)
    layout.addWidget(label)
    layout.addWidget(button, 0, QtCore.Qt.AlignHCenter)

    previous = None

    def status(state, error=None):
        nonlocal previous
        if previous == state:
            return
        previous = state
        if state is None:
            for widget in (label, button):
                widget.hide()
                layout.removeWidget(widget)
                widget.deleteLater()
            return
        # Only the host's closed diagnostic vocabulary may replace the generic message.
        message = diagnose(error, locale) if error is not None and diagnose else None
        label.setText(message or _MESSAGES[state][index])
        button.setText(_MESSAGES["cancel" if panel.loading else "retry"][index])

    panel = LinkedSurface(parent, timer_type, read_context, mount, status)

    def clicked(*_):
        if panel.loading:
            panel.cancel()
        else:
            panel.retry()

    button.clicked.connect(clicked)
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
