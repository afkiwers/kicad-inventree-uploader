# KiCad InvenTree BOM uploader

A KiCad 10 plugin (IPC API, wxPython) that uploads a board's bill of materials to an
[InvenTree](https://inventree.org) server as the BOM of an assembly part.

Status: scaffold (milestone 1); the upload itself is not implemented yet.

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

A local throwaway InvenTree for tests lives in [dev/](dev/README.md); tests marked `server` need it.
The code must stay Python 3.11 compatible (KiCad bundles 3.11).

## License

MIT
