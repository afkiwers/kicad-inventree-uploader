"""KiCad action entry point: upload the board's BOM to InvenTree.

KiCad starts this script with the plugin's venv; the ``inventree_bom`` package is copied next to it at install
time (tools/install_plugin.py), so this file's folder goes on ``sys.path`` first.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Per-monitor DPI awareness first, before wx is imported and any window exists: otherwise Windows stretches
# the window's bitmap at a display scaling above 100 % (blurry). Needs only ctypes; a no-op off Windows.
from inventree_bom.ui.dpi import enable_dpi_awareness  # noqa: E402

enable_dpi_awareness()

from inventree_bom.ui.app import plugin_main  # noqa: E402

if __name__ == "__main__":
    sys.exit(plugin_main(sys.argv[1:]))
