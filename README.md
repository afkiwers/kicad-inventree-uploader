# KiCad InvenTree BOM uploader

A KiCad 10 plugin (IPC API, wxPython) that uploads a board's bill of materials to an
[InvenTree](https://inventree.org) server as the BOM of an assembly part.

Status: window, upload and overwrite are implemented; real-KiCad runs are still to be verified.

The window has a **BOM** page (search the target assembly, review the board's lines against the existing InvenTree
BOM, upload or overwrite) and a **Settings** page (server URL, API token, ID field, options). Board parts without a
known InvenTree ID are always flagged; with "Link unmatched parts by search" on you can pick a part for such a line
(for that upload only).

## Install

```sh
python tools/install_plugin.py --dry-run   # show what would be copied
python tools/install_plugin.py             # copy into KiCad's plugin folder
python tools/install_plugin.py --uninstall
```

## Development

```sh
py -3.13 -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev,plugin]"
.venv/Scripts/python -m pytest -q
.venv/Scripts/ruff check
```

GUI work without KiCad: `plugin/bom_action.py --parts-json tests/fixtures/demo_parts.json --board-name demo.kicad_pcb`
opens the window on a fixture board. `tools/dev/window_shot.py --states all --out out/shots` drives the window
against the dev server (temporary settings folder, in-memory keyring) and saves one PNG per state.

A local throwaway InvenTree for tests lives in [dev/](dev/README.md); tests marked `server` need it.
The code must stay Python 3.11 compatible (KiCad bundles 3.11).

## License

MIT
