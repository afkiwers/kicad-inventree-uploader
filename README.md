# KiCad InvenTree BOM uploader

A KiCad 10 plugin that uploads a board's bill of materials to an [InvenTree](https://inventree.org) server as the
BOM of an assembly part. It reads the footprints of the open board over KiCad's IPC API, matches each one to an
InvenTree part through a footprint field, shows the differences against the BOM already on the server, and writes
the new BOM only after you confirm.

Status: the window, upload and overwrite are implemented and tested against a dev server; runs in a live KiCad are
still being verified.

![Choose the target assembly and review the board's lines](docs/img/search.png)

## Install

1. KiCad 10 with the API enabled: **Preferences > Plugins > Enable KiCad API**.
2. Copy the plugin into KiCad's plugin folder (for now from a checkout):

   ```sh
   python tools/install_plugin.py --dry-run   # show what would be copied
   python tools/install_plugin.py             # copy
   python tools/install_plugin.py --uninstall
   ```

3. Restart the PCB editor. On the first run KiCad builds the plugin's own virtual environment from
   `plugin/requirements.txt` (kicad-python, wxPython, requests, keyring); this takes a minute. The toolbar then has
   an **Upload BOM to InvenTree** button.

## First-time setup

Open the **Settings** page:

- **Server URL**: your InvenTree address, e.g. `https://inventree.example.com`. Plain `http://` to a server that
  is not on this computer asks for a confirmation (the token would travel unencrypted).
- **API token**: in InvenTree, user menu > Account settings > Access tokens. The token is kept in the operating
  system's credential store (Windows Credential Manager, macOS Keychain, Secret Service), not in a file.
- **Test connection** checks both, then **Save settings**.

![Settings page](docs/img/settings.png)

### The ID field

Each footprint needs a field (default name `InvenTree`, changeable in Settings) that says which InvenTree part it
is. Put it on the schematic symbol so it reaches the board.

- A plain number without leading zeros (`42`) is the InvenTree **part ID** (pk).
- Anything else (`RES-10K`, `0603`) is an **IPN**. An IPN that matches several parts is reported as ambiguous.

## Using the BOM page

1. Search for the **target assembly** (name or IPN; revisions are listed separately) and pick it with Enter.
2. The table shows one line per InvenTree part (quantity and designators summed) with a status:
   **Ready** (white), **Warning** (yellow: e.g. inactive part, different values on one part), **Unmatched**
   (red: no field, not found, ambiguous), and **Added / Changed / Removed** (green / grey / red) against the BOM
   that is already on the server. Click a row for all designators and what an upload would change.
3. Filters: **All**, **Problems**, **Changes**. **Refresh from board** re-reads KiCad; **Copy BOM as CSV** copies
   the table.
4. **Link part...** (when "Link unmatched parts by search" is on in Settings) lets you pick an InvenTree part for
   an unmatched line, for this upload only. KiCad is not changed. **Unlink** undoes it.
5. **Upload BOM** (empty target) or **Overwrite BOM** (target already has lines) opens a confirmation listing the
   unmatched parts and every change. The report afterwards can be copied as Markdown or saved as CSV.

![The diff against the existing BOM](docs/img/diff.png)

Overwrite means "the board is the truth": lines the board does not have are removed, changed lines take the board's
quantity and designators, unchanged lines keep their notes. When parts are unmatched (and so skipped) some of the
lines to be removed may belong to them, so the confirmation offers **Don't remove or reduce existing lines (add and
update only)**, ticked by default in that case.

![The overwrite confirmation](docs/img/confirm.png)

Options in Settings: link unmatched parts by search, include DNP parts, compress references (`R1-R4`), validate the
BOM after upload.

## Safety checks and limitations

- The upload is blocked while two footprints share a designator, a footprint is not annotated (`R?`), the target
  is locked, inactive or not an assembly, or a part would end up inside its own BOM.
- Just before writing, the target and its BOM are fetched again; if somebody changed it since you loaded it,
  nothing is written and the new differences are shown.
- DNP and "exclude from BOM" footprints are skipped (DNP can be included in Settings) and listed in the report.
- One window per board; a second launch for the same board says so and closes.
- **Not supported: KiCad design variants.** The BOM is built from the footprints as they are; a variant's own
  DNP / exclude settings are not applied.
- Only the BOM is written; parts, categories and stock are never created or changed.

## Development

```sh
py -3.13 -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev,plugin]"
.venv/Scripts/python -m pytest -q
.venv/Scripts/ruff check src tests tools dev plugin
```

- A throwaway InvenTree in Docker lives in [dev/](dev/README.md); `dev/seed.py` fills it with parts and demo
  assemblies and writes a test token to the gitignored `dev/.env.test`. Tests marked `server` need it.
- `plugin/bom_action.py --parts-json tests/fixtures/demo_parts.json --board-name demo.kicad_pcb` opens the window on
  a fixture board without KiCad.
- `tools/dev/window_shot.py --states all --out out/shots` drives the window against the dev server and saves one PNG
  per state (the screenshots above).
- `tools/dev/make_demo_board.py [FOLDER]` writes a small KiCad 10 project (default `out/live_demo/`) whose
  `InvenTree` fields match the dev server's seed, for a live test in KiCad.
- Code must stay Python 3.11 compatible (KiCad bundles 3.11).

## License

MIT
