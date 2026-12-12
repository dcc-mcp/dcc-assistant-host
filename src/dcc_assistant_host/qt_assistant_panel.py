"""Shared Qt wrapper for the reviewed DCC Buddy bundle."""

import sys

from .context import SourceContext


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


def create_panel(create_view, read_context, parent=None):
    from qtpy import QtCore, QtWidgets

    from .bundle import packaged_entry
    from .surface import AssistantSurface, create_child_view

    entry = packaged_entry()

    class AssistantPanel(QtWidgets.QWidget):
        assistant = None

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
    try:
        view = create_child_view(create_view, panel, entry)
        panel.assistant = AssistantSurface(view, QtCore.QTimer, read_context=read_context)
        layout.addWidget(view)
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
