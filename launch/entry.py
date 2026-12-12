"""Run this file through the target host's Python script runner on its UI thread."""

import importlib
import os
import sys
from pathlib import Path

HOST = globals().get("DCC_BUDDY_HOST")
ROOT = Path(__file__).resolve().parent.parent
PYTHON = ROOT / "python"
PACKAGES = {
    "maya": "maya_assistant",
    "houdini": "houdini_assistant",
    "3dsmax": "max_assistant",
    "blender": "blender_assistant",
    "unreal": "unreal_assistant",
}


def local_module(name):
    module = importlib.import_module(name)
    if Path(module.__file__).resolve().parent != PYTHON / name:
        raise RuntimeError("Another copy of {} is loaded. Restart with this kit.".format(name))
    return module


def open_assistant():
    """Use the existing host without changing startup files or launching another DCC."""
    if HOST not in PACKAGES:
        raise RuntimeError("Choose a DCC Buddy host entry point.")
    if str(PYTHON) not in sys.path:
        sys.path.insert(0, str(PYTHON))
    sdk = local_module("dcc_assistant_host")
    module = local_module(PACKAGES[HOST])
    if sdk.__version__ != getattr(module, "__version__", None):
        raise RuntimeError("Install the matching SDK and host package.")
    if os.environ.get("DCC_BUDDY_AUTOSTART") == "1":
        service = PYTHON / "dcc_assistant_host" / "_native" / "dcc-buddy-service.exe"
        if not service.is_file():
            raise RuntimeError("Standalone mode requires a kit containing the DCC Buddy service.")
    if HOST == "maya":
        from maya import cmds

        if cmds.about(batch=True):
            raise RuntimeError("DCC Buddy requires interactive Maya.")
        plugin = str(module.plugin_path())
        if not (
            cmds.pluginInfo(plugin, query=True, registered=True)
            and cmds.pluginInfo(plugin, query=True, loaded=True)
        ):
            cmds.loadPlugin(plugin, quiet=True)
        from maya_assistant.host import open_panel

        return open_panel()
    if HOST == "3dsmax":
        return module.open_assistant()
    if HOST == "unreal":
        from dcc_mcp_unreal import get_server

        from dcc_assistant_host.bundle import PIN

        archive = ROOT / "unreal" / PIN.filename
        module.register_menu(archive, get_server)
        server = get_server()
        if server is None:
            raise RuntimeError("Start the in-process Unreal adapter, then use Tools > DCC Buddy.")
        return module.show(archive, server)
    if HOST == "blender":
        module.register()
    return module.show()


open_assistant()
