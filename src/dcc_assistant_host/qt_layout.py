"""Shared sizing for native Qt panels, in the host's widget coordinates."""


def panel_sizes(logical_dpi, owner_width):
    # Some Qt 5 hosts report a device ratio of 1 on a 192 DPI monitor.
    # Qt 6 already accounts for device scaling in its logical coordinates.
    scale = max(1.0, logical_dpi / 96.0)
    minimum = round(260 * scale)
    preferred = min(round(380 * scale), max(minimum, owner_width // 3))
    return minimum, preferred


def fit_tool_window(panel, owner):
    scale = max(1.0, panel.logicalDpiX() / 96.0)
    # QWidget.screen() only exists on newer Qt builds.
    screen = owner.screen() if hasattr(owner, "screen") else owner.windowHandle().screen()
    area = screen.availableGeometry()
    margin = round(12 * scale)
    width = min(round(360 * scale), area.width() - 2 * margin)
    height = min(round(520 * scale), area.height() - 4 * margin)
    panel.resize(width, height)
    frame = owner.frameGeometry()
    x = max(area.left() + margin, frame.right() - width - margin)
    y = max(area.top() + 2 * margin, frame.top() + 2 * margin)
    panel.move(min(area.right() - width - margin, x), min(area.bottom() - height - margin, y))


def fit_initial_panel(dock, owner, core, resize_height=False):
    """Give the host first choice of layout, then recover a squeezed dock once."""
    minimum, preferred = panel_sizes(dock.logicalDpiX(), owner.width())
    if not dock.isFloating():
        owner.resizeDocks([dock], [preferred], core.Qt.Horizontal)
        if resize_height:
            height = min(2 * minimum, owner.height() // 2)
            owner.resizeDocks([dock], [height], core.Qt.Vertical)
        if dock.width() >= minimum and dock.height() >= minimum:
            return
        dock.setFloating(True)
    fit_tool_window(dock, owner)
