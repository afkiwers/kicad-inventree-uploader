# KiCad InvenTree BOM uploader

A KiCad 10 plugin that pushes the bill of materials of the open board onto an assembly part in an
[InvenTree](https://inventree.org) server. It reads the footprints over KiCad's IPC API, matches each one to an
InvenTree part through a footprint field, shows the differences against the BOM already on the server, and
writes the new BOM only after you confirm. Nothing is ever written to the board.

Status: the window, upload and overwrite are implemented and tested against a dev server; runs in a live KiCad
are still being verified.

![The plugin window: an assembly with an existing BOM, the board's lines coloured by what an upload would change](docs/img/diff.png)

Contents: [Install](#install) | [First-time setup](#first-time-setup) | [How it works](#how-it-works) |
[What is kept on overwrite](#what-is-kept-on-overwrite) | [Built-in help](#built-in-help) |
[Security](#security-notes) | [Troubleshooting](#troubleshooting) | [Limitations](#limitations) |
[Development](#development)

## Install

KiCad 10 with the API enabled first: **Preferences > Plugins > Enable KiCad API**.

**Recommended: from the plugin repository.** In KiCad open **Plugin and Content Manager > Manage...**, press **+**
and add the repository URL

```
https://afkiwers.github.io/kicad-plugins/repository.json
```

then install **InvenTree BOM Uploader** from the list. KiCad offers new releases as updates.

**Alternative: from a file.** Download `inventree-bom-<version>-pcm.zip` from the
[latest release](https://github.com/afkiwers/kicad-inventree-uploader/releases/latest) and use
**Plugin and Content Manager > Install from File...**.

**Developers: from a checkout.**

```sh
python tools/install_plugin.py --dry-run   # show what would be copied
python tools/install_plugin.py             # copy
python tools/install_plugin.py --uninstall
```

The target is `<Documents>/KiCad/10.0/plugins/inventree-bom/` (the Documents folder may be redirected, for
example to OneDrive; the script finds it). Do not use it together with the package from the manager: the toolbar
would show the button twice.

After any of these, restart the PCB editor. On the first run KiCad builds the plugin's own virtual environment from
`plugin/requirements.txt` (kicad-python, wxPython, requests, keyring). This needs internet access and can take
a few minutes; the toolbar then has an **Upload BOM to InvenTree** button (PCB editor only).

## First-time setup

The first time (no server address stored) the window opens on the **Settings** tab with a welcome hint.

![Settings tab on first run, with the welcome hint](docs/img/first-run.png)

1. **Server URL**: your InvenTree address, e.g. `https://inventree.example.com`. A missing scheme becomes
   `https://`. Plain `http://` to a server that is not on this computer asks for a confirmation when you save,
   because the token would travel unencrypted.
2. **API token**: in InvenTree open your user menu > **Account settings** > **Access tokens** and create a token
   (the user needs permission to change parts and BOMs on the assemblies you will write to). Paste it into the
   field. It is stored in the operating system's credential store (Windows Credential Manager, macOS Keychain,
   Secret Service) through `keyring`, never in a file. The line under the field says where it is kept.
3. **Test connection** contacts the server and shows the InvenTree version and your user name.
4. **Save settings**. The window then loads the BOM page.

![Test connection succeeded](docs/img/connect-test.png)

After saving, the Settings tab looks like this; the token field shows that a token is stored, and **Remove
stored token** deletes it again.

![Settings tab of a configured plugin](docs/img/settings.png)

Settings:

- **InvenTree ID field** (default `InvenTree`): the footprint field that says which InvenTree part a footprint
  is. The drop-down lists the fields found on the open board. Put the field on the schematic symbol so it reaches
  the board. A plain number without leading zeros (`42`) is the InvenTree part ID (pk); anything else
  (`RES-10K`, `0603`) is an IPN.
- **Link unmatched parts by search**: lets you pick a part by hand for a board part that did not match
  (see [Unmatched parts](#unmatched-parts)). Off by default.
- **Include DNP parts**: parts marked Do Not Populate are part of the BOM when this is on. Off by default.
  The four upload options (link, include DNP, compress, validate) apply and are saved the moment you tick them;
  the address, token, ID field and connection settings need **Save settings**, and the page says *Unsaved
  changes* (with a banner on the BOM page) until you do.

  ![Unsaved Settings edits: the hint next to Save settings](docs/img/settings-unsaved.png)
  ![The BOM page's banner while Settings has unsaved edits](docs/img/unsaved-banner.png)
- **Compress references**: writes runs of three or more designators as a range (`R1-R4`) instead of
  `R1, R2, R3, R4`.
- **Validate BOM after upload**: marks the BOM as validated in InvenTree once every line went through.
- **Verify TLS certificate** (on) and **Timeout** (15 s): turn verification off only for a server with a
  self-signed certificate that you trust.

The small (i) buttons next to each setting open the matching part of the built-in help.

## How it works

### 1. The board is read

When the window opens it asks KiCad for the footprints of the open board. Each footprint becomes a line item
for the part its ID field names; footprints with the same part are grouped into one **BOM line** (quantity =
number of footprints, references = their designators). Skipped, and listed in the report:

- footprints marked **Exclude from BOM**,
- footprints that exist only on the board (**not in schematic**),
- **DNP** footprints, unless "Include DNP parts" is on.

The line above the table summarises it: parts on board, BOM lines, unmatched, DNP, excluded. The **Skipped**
filter lists every one of those parts, dimmed, with its reason and how to get it into the BOM. When a *Removed*
server line is really a skipped part (say a shield can marked "Exclude from BOM"), its Note says
*on the board as SH1 but excluded from BOM*. **Right-click** a skipped row (or such a Removed line, or press the menu
key / Shift+F10) and choose *Include in this upload anyway*: the part counts for this upload only, KiCad is not
changed, and *Don't include* takes it out again. Unmatched rows offer *Link part…*, any row *Copy reference*.

Parts that never have an InvenTree part (a solder jumper such as JP1, a test point) are handled with
**Ignore JP1 (no part in InvenTree)** in the same menu (also for several selected rows: *Ignore 3 parts*). Ignored
parts are no longer counted as unmatched, do not trigger the keep-existing default of the Overwrite confirmation, and
appear in the Skipped view as *Ignored*, in the confirmation and in the report under *Ignored*. The choice is stored
per board in `settings.json` (key `ignored_parts`, in your user settings folder, so it survives restarts and plugin
updates). *Stop ignoring* in the menu takes a part back; *Clear ignored parts (N)* in the Skipped view's menu clears
the board's list. If an ignored part later gets an InvenTree ID that resolves, it is uploaded and its line shows a
warning. KiCad is never changed.

![The Skipped filter: every board part left out of the BOM, with its reason and how to include it](docs/img/skipped.png)

![A Removed line explained by an excluded board part; its context menu offers Include U2 anyway](docs/img/context-menu.png)

![The details of that Removed line: why, and how to keep it](docs/img/removed-explained.png)
**Refresh from board** reads KiCad again after you changed the board or schematic.

### 2. IDs are resolved against InvenTree

Every ID found in the ID field is looked up on the server:

- a number without leading zeros is tried as the part's **pk** first; if no such part exists it is tried as an
  IPN (for shops with numeric IPNs);
- anything else is an **IPN**, compared case-insensitively;
- an IPN that matches several parts resolves only if exactly one is active (or exactly one matches the case
  exactly); otherwise it is **ambiguous** and the lookup says which parts it could be.

A footprint without the field, with an unknown ID or with an ambiguous one is **Unmatched**. A matched part that
is inactive, is not marked as a component, or whose footprints have different values or footprints, gets a
**Warning** (the upload is still allowed).

The **Problems** filter shows just these rows. The detail box under the table explains the selected row, here an
ambiguous IPN with the candidates.

![The Problems filter: unmatched board parts and warnings; the selected row is an ambiguous IPN](docs/img/problems.png)

Row colours: white = ready or unchanged, light yellow = warning or changed, green = added, red = removed,
grey with red text = unmatched.

### 3. Pick the target assembly

Type in the search box at the top (IPN, name or description). The drop-down lists matching assemblies as you
type (revisions are listed separately; a locked assembly carries a lock symbol); move with the arrow keys, pick with Enter or a
click, close with Esc.

![The live assembly search](docs/img/search.png)

The chosen assembly is remembered per board file and loaded again next time. The two badges next to the caption at the top left of the header do the rest:
**Change...** picks another assembly, **Open in InvenTree** opens it in your browser.

### 4. A new, empty assembly: Upload

When the assembly has no BOM yet, every board line is **Added** and the main button says **Upload BOM**.

![An assembly with no BOM yet: every line is Added, the button says Upload BOM](docs/img/empty-target.png)

### 5. An assembly that already has a BOM: review the differences

A yellow banner says the assembly already has a BOM, and every row is compared with it, matching lines by part:

- **Added** (green): the part is on the board and not in the server's BOM.
- **Changed** (yellow): the quantity or the *set* of designators differs (`R1-R3` equals `R1, R2, R3`).
- **Removed** (red): a server line whose part is not on the board.
- **Unchanged** (white): same quantity and designators; it is not touched.

The filters **All**, **Problems**, **Changes** (everything that an upload would write) and **Skipped** narrow
the table. Click
a row to see all designators and what exactly would change; the **Changes** view below has a removed line
selected.

![The Changes filter: one changed, several added and one removed line](docs/img/changes.png)

Lines that come from a parent template ("inherited") are listed apart and never removed.

The **Upload BOM / Overwrite BOM...** button always explains itself: hover over it, even when it is greyed out
(for example *Nothing to upload: the InvenTree BOM already matches the board*, *Choose the InvenTree assembly that gets
the BOM first*, or a block's reason), and the tooltip gives one sentence. When it is on, it says what will happen
(*Adds 30 lines to ...*, *Overwrites ...: +2 added, ~1 changed, −0 removed*). The status line at the bottom repeats the
reason for keyboard users.

### 6. The Overwrite confirmation

The button now says **Overwrite BOM...** and opens a confirmation instead of writing. It shows the unmatched
parts that will be skipped, the counts (added, changed, removed, kept, skipped) and every line that would change,
including reference changes such as `+R5, +R6`.

When some board parts are unmatched, a server line that "is not on the board" may really belong to one of them
(its ID is only missing or mistyped). So in that case the checkbox **Don't remove or reduce existing lines
(add and update only)** is **ticked by default**: nothing is deleted and no quantity or designator is lowered.

![Overwrite confirmation with the keep-existing box ticked](docs/img/confirm.png)

Untick it for a strict "the board is the truth" overwrite; the list and the counts follow the checkbox, so you
can compare both outcomes before you press **Overwrite**. With no unmatched parts the box is not shown unless
a server line would be removed, and then it starts unticked.

![The same confirmation with the box unticked: the line that is not on the board would be removed](docs/img/confirm-overwrite.png)

### 7. Blocking states

Some situations block the upload entirely. The button is greyed, a red banner says why, and nothing is written
until you fix it.

- **Duplicate or unannotated designators**: two footprints with one designator, or an unannotated one (`R?`).
  Fix the annotation in KiCad and press **Refresh from board**.

  ![Blocked: C2 is used by two footprints](docs/img/blocked.png)

- **Target is locked, inactive or not an assembly**: unlock or activate it in InvenTree, or pick another
  assembly.

  ![Blocked: the chosen assembly is locked in InvenTree](docs/img/locked.png)

- **A part would end up inside its own BOM**: an assembly cannot contain itself.
- **The BOM changed on the server since you loaded it**: just before writing, the target and its BOM are
  fetched again. If somebody changed them, nothing is written; the window shows the new differences with a
  yellow banner so you can review them and press the button again.

  ![The BOM changed on the server after it was loaded: the differences are shown again, nothing was written](docs/img/stale.png)

### Unmatched parts

An unmatched board part is **skipped** and listed in the upload report with its reason. With **Link unmatched
parts by search** turned on, select the unmatched row and press **Link part...**: search the InvenTree
components (IPN, name, description) and pick one.

![The link dialog: searching for the part of an unmatched board part](docs/img/link.png)

The link is used for this upload only; nothing is written back to KiCad. The row is then marked "linked" and
counts as matched; **Unlink** undoes it. To fix the cause for good, set the ID field in the schematic.

![After linking: R20 now belongs to the 1k resistor line](docs/img/link-done.png)

### 8. The upload report

After the upload a report lists every step: created, updated, deleted, unchanged, failed, and under
"Not uploaded" every skipped board part with its reason (no ID field, not found, ambiguous, DNP, excluded...).
Writing order is updates, then creations, then deletions, so a failure part-way never leaves the BOM emptier
than necessary; a failed line does not stop the others and its server message is in the report.

![The upload report](docs/img/report.png)

- **Copy as Markdown** and **Save as CSV...** keep the report (for a ticket or a release record).
- **Open in InvenTree** opens the assembly.

If "Validate BOM after upload" is on, the BOM is marked validated after a run in which nothing failed (the
report says so, or that validation is queued on the server). Afterwards the window reloads the BOM and shows
"The InvenTree BOM already matches the board". **Copy BOM as CSV** (bottom left) copies the board's table to the
clipboard at any time.

## What is kept on overwrite

An upload writes only what differs. For each changed line only the changed fields (quantity and / or
references) are sent, so a note, an optional flag or other data on that BOM line survives. Unchanged lines are not
touched at all. New lines are created with quantity and references only. Lines inherited from a template are
never removed.

In add-and-update-only mode a changed line gets the *larger* of the board's and the server's quantity (and at
least one piece per designator) and the *union* of both designator sets; whatever was left alone is listed as
"kept" in the confirmation and the report. A duplicate server line for the same part is kept too; in strict mode
the first is updated and the extra ones are removed.

Parts, categories and stock are never created or changed: only BOM lines of the target assembly.

## Built-in help

The round **?** icon at the right of the tabs (or F1) opens the help window, and the (i) buttons next to the settings jump to the matching
paragraph. It explains each part of the window in more detail, has a search box, and covers the settings, the
security notes, troubleshooting and the limitations.

![The built-in help window](docs/img/help.png)

## Security notes

- The API token is kept in the OS credential store through `keyring` and is never written to `settings.json`.
  It is never logged: the log redacts secrets. If a machine has no usable credential store, saving the token
  fails with a message; storing it unencrypted in a file is only possible as an explicit opt-in, so do not accept
  it on a shared computer.
- TLS certificates are verified by default. Turn **Verify TLS certificate** off only for a server whose
  self-signed certificate you trust.
- A plain `http://` address to a host that is not on this computer needs your confirmation (the token would
  cross the network unencrypted). `localhost` and 127.x addresses need none.
- The plugin reads the board through KiCad's API and never modifies it. All it writes to the server are BOM
  lines of the chosen assembly, after you confirmed.
- A token expired or without permission shows a red banner ("The server did not accept the API token") with
  **Open settings** and **Retry**.

![A rejected token: banner with Open settings and Retry](docs/img/error.png)

## Troubleshooting

- **"cannot reach KiCad's API server"**: enable **Preferences > Plugins > Enable KiCad API** and keep the PCB
  editor open. The plugin needs KiCad 10 or newer.
- **"KiCad is busy"**: KiCad refuses API requests while a dialog is open, a tool is active (press Esc) or a
  zone fill is running. The plugin retries for about 20 seconds; close the dialog or finish the tool and press
  **Refresh from board**.
- **Authentication error / banner "did not accept the API token"**: check that the token is correct, not
  expired, and belongs to a user allowed to edit the assembly's BOM. Press **Open settings**, paste a new token,
  **Test connection**, **Save settings**.
- **Parts are "no <field> field"**: the ID field name in Settings must match the footprint field name; the
  drop-down lists the fields found on the board. Put the field on the schematic symbol and update the PCB from
  the schematic.
- **Window does not appear / the button is missing**: check that the install script's target folder is the one
  KiCad uses and restart the PCB editor; the first start builds the plugin's virtual environment and can be slow.
- **One window per board**: a second launch for the same board says so and closes.
- **Log file**: `%LOCALAPPDATA%\InvenTreeBOM\plugin.log` on Windows (`~/Library/Application Support/InvenTreeBOM/`
  on macOS, `~/.config/inventree-bom/` on Linux). It records start-up steps and errors, never the token. Settings
  (without the token) are in `settings.json` in the same folder.

## Limitations

- **Not supported: KiCad design variants.** The BOM is built from the footprints as they are; a variant's own
  DNP / exclude settings are not applied.
- Only the BOM is written; parts, categories and stock are never created or changed. A board part that has no
  InvenTree part cannot be uploaded; create the part in InvenTree first.
- One BOM line per InvenTree part: the same part under two different IDs on the board is merged into one line.
- Quantities are the number of footprints; the plugin does not edit notes or other line options.
- Developed and tested on Windows; the macOS and Linux settings and plugin folders are supported in code but not tested.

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
  per state (these are the screenshots above; `--states help` saves the help window).
- `tools/dev/make_demo_board.py [FOLDER]` writes a small KiCad 10 project (default `out/live_demo/`) whose
  `InvenTree` fields match the dev server's seed, for a live test in KiCad.
- Code must stay Python 3.11 compatible (KiCad bundles 3.11).

## Releasing

1. Bump `version` in `pyproject.toml` and commit it.
2. Publish a GitHub release tagged `vX.Y.Z` (the same number). The **Release package** workflow builds
   `inventree-bom-X.Y.Z-pcm.zip` with `tools/make_pcm_package.py`, writes its `.pcm.json` entry and attaches both to
   the release (run it again from the Actions tab with the tag if needed).
3. The shared plugin repository collects the entry. If the Actions secret `PLUGINS_DISPATCH_TOKEN` is set (a token
   that may dispatch events to `afkiwers/kicad-plugins`), the workflow tells it at once; otherwise the site picks the
   release up at its daily run or a manual run.

Local build: `python tools/make_pcm_package.py [--working-tree]` writes `out/dist/inventree-bom-<version>-pcm.zip`.

## License

MIT
