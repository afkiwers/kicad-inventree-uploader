"""KiCad action entry point: upload the board's BOM to InvenTree.

KiCad starts this script with the plugin's venv; the ``inventree_bom`` package is copied next to it at install
time (tools/install_plugin.py), so this file's folder goes on ``sys.path`` first.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from inventree_bom.ui.app import plugin_main  # noqa: E402

if __name__ == "__main__":
    sys.exit(plugin_main(sys.argv[1:]))
