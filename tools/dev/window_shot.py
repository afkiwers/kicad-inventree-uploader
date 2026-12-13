"""Drive the plugin window into named states against the dev InvenTree and save PNG screenshots.

    .venv/Scripts/python tools/dev/window_shot.py --states diff,report --out out/shots

States: settings, first-run, search, empty-target, diff, problems, changes, skipped, removed-explained,
included, context-menu, ignore-menu, ignored, tooltip, tooltip-enabled, unsaved, link, confirm, report, error,
help (``--states all`` runs them all). ``tooltip*`` and the menus are screen grabs (a tooltip and a popup
menu are windows of their own; the real mouse pointer is moved onto the button).
PRIVACY RULE: a screenshot may only ever contain this plugin's own windows. Normal states use PrintWindow (the
window's own pixels). The screen-grab states (popups, tooltips) run inside ``ScreenGuard``: a neutral
backdrop frame of this process behind the window covers the grab area, both are made topmost,
``shot_privacy.verify_private`` samples the area with WindowFromPoint and aborts (no file written) if any
point belongs to another process, and the picture is cropped to the plugin window plus its own popups.
Never add a bare ``ImageGrab.grab`` call.
``--dark``: the system's dark appearance. ``help`` needs no server:
it saves the help window in both modes (modern browser view and the classic wx.html fallback)
and both themes as help-<mode>-<theme>.png.
Safety: the settings live in a TEMPORARY folder (INVENTREE_BOM_CONFIG_DIR), the token of
dev/.env.test reaches the window only through an in-memory keyring backend, nothing is written next to the
user's real settings, and the scratch states (report, locked, stale) create demo assemblies that look like
real ones (marked by a hidden keyword) and delete them again (the
seeded assemblies are never written).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

# The same DPI awareness as the plugin itself (before wx): shots are crisp, at the display's real scaling,
# and their pixel coordinates are the window's, the screen DC's and the layout's.
from inventree_bom.ui.dpi import enable_dpi_awareness  # noqa: E402

enable_dpi_awareness()

import keyring  # noqa: E402
import keyring.backend  # noqa: E402
import keyring.errors  # noqa: E402
import shot_privacy  # noqa: E402  (tools/dev, next to this script)
import wx  # noqa: E402

from inventree_bom import settings as st  # noqa: E402
from inventree_bom.inventree_api import InvenTreeClient  # noqa: E402
from inventree_bom.ui import dialogs  # noqa: E402
from inventree_bom.ui import viewmodel as vm  # noqa: E402
from inventree_bom.ui.dpi import px  # noqa: E402
from inventree_bom.ui.main_frame import MainFrame, StartOptions  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "demo_parts.json"
BOARD = "demo-board.kicad_pcb"
ALL_STATES = [
    "settings",
    "first-run",
    "search",
    "empty-target",
    "diff",
    "problems",
    "changes",
    "skipped",
    "removed-explained",
    "included",
    "context-menu",
    "ignore-menu",
    "ignored",
    "tooltip",
    "tooltip-enabled",
    "unsaved",
    "link",
    "confirm",
    "report",
    "connect",
    "error",
    "blocked",
    "locked",
    "stale",
    "help",
]
OFFLINE_STATES = {"help"}  # states that never talk to the dev server


class MemoryKeyring(keyring.backend.KeyringBackend):
    """In-memory keyring: the token never touches the disk or the user's credential store."""

    priority = 1

    def __init__(self) -> None:
        """Start empty."""
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        """Return the stored secret or None."""
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        """Store a secret."""
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        """Delete a secret."""
        if self.store.pop((service, username), None) is None:
            raise keyring.errors.PasswordDeleteError("missing")


def load_env() -> tuple[str, str]:
    """URL and token of the dev server from dev/.env.test (values are never printed)."""
    env = {}
    for line in (ROOT / "dev" / ".env.test").read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env["INVENTREE_TEST_URL"], env["INVENTREE_TEST_TOKEN"]


def pump(seconds: float = 0.0, until: Callable[[], bool] | None = None, timeout: float = 40.0) -> bool:
    """Run the event loop for ``seconds`` or until ``until()`` is true (returns whether it was).

    A real event loop is dispatched by hand (``wx.Yield`` does not deliver WM_TIMER reliably), so timers and
    ``wx.CallLater`` fire as in the running application.
    """
    loop = wx.GUIEventLoop()
    active = wx.EventLoopActivator(loop)
    end = time.monotonic() + (timeout if until else seconds)
    try:
        while time.monotonic() < end:
            while loop.Pending():
                loop.Dispatch()
            loop.ProcessIdle()
            wx.GetApp().ProcessPendingEvents()
            if until is not None and until():
                return True
            time.sleep(0.01)
    finally:
        del active
    return until() if until else True


def _print_window(hwnd: int, w: int, h: int):
    """Render a window with PrintWindow (its own content, whatever lies on top of it) into a PIL image."""
    from ctypes import wintypes

    from PIL import Image

    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    for fn in (
        user32.GetWindowDC,
        gdi32.CreateCompatibleDC,
        gdi32.CreateCompatibleBitmap,
        gdi32.SelectObject,
    ):
        fn.restype = ctypes.c_void_p
    user32.GetWindowDC.argtypes = [ctypes.c_void_p]
    gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.PrintWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    gdi32.GetDIBits.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.UINT,
    ]
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

    class BitmapInfoHeader(ctypes.Structure):
        """BITMAPINFOHEADER."""

        _fields_ = [
            ("size", wintypes.DWORD),
            ("width", wintypes.LONG),
            ("height", wintypes.LONG),
            ("planes", wintypes.WORD),
            ("bits", wintypes.WORD),
            ("compression", wintypes.DWORD),
            ("image_size", wintypes.DWORD),
            ("xppm", wintypes.LONG),
            ("yppm", wintypes.LONG),
            ("used", wintypes.DWORD),
            ("important", wintypes.DWORD),
        ]

    hdc = user32.GetWindowDC(hwnd)
    mdc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mdc, bmp)
    user32.PrintWindow(hwnd, mdc, 2)  # PW_RENDERFULLCONTENT
    header = BitmapInfoHeader(ctypes.sizeof(BitmapInfoHeader), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(header), 0)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mdc)
    user32.ReleaseDC(hwnd, hdc)
    return Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")


def capture(win: wx.Window, path: Path) -> None:
    """Save a PNG of a top-level window (its own pixels: other windows on top of it do not show up)."""
    win.Refresh()
    pump(0.4)
    win.Update()
    pump(0.6)
    rect = win.GetScreenRect()
    path.parent.mkdir(parents=True, exist_ok=True)
    _print_window(win.GetHandle(), rect.width, rect.height).save(path)
    print("saved", path)


class ScreenGuard:
    """Context for a screen grab that can only show this process's windows (see the module docstring).

    Entering puts a neutral backdrop frame behind ``frame``, covering the window plus ``right`` / ``below``
    pixels, and makes both topmost; ``grab`` verifies the area and saves the cropped picture; leaving restores
    the window's stacking and removes the backdrop.
    """

    def __init__(self, frame: wx.Window, right: int = 0, below: int = 0) -> None:
        """Remember the window and how far beyond it a popup or tooltip may reach."""
        self.frame, self.right, self.below = frame, right, below
        self.backdrop: wx.Frame | None = None
        self.extent: shot_privacy.Rect = (0, 0, 0, 0)

    def __enter__(self) -> ScreenGuard:
        """Show the backdrop behind the window and raise both to the top."""
        r = self.frame.GetScreenRect()
        self.extent = (r.x, r.y, r.x + r.width + self.right, r.y + r.height + self.below)
        style = wx.FRAME_NO_TASKBAR | wx.BORDER_NONE | wx.STAY_ON_TOP
        self.backdrop = wx.Frame(None, style=style)
        self.backdrop.SetBackgroundColour(wx.Colour(200, 200, 200))
        self.backdrop.SetSize(wx.Rect(r.x, r.y, self.extent[2] - r.x, self.extent[3] - r.y))
        self.backdrop.ShowWithoutActivating()
        pump(0.2)
        shot_privacy.set_topmost(self.backdrop.GetHandle(), True)
        shot_privacy.set_topmost(self.frame.GetHandle(), True)  # last: above the backdrop
        pump(0.3)
        return self

    def __exit__(self, *exc: object) -> None:
        """Restore the window's stacking and destroy the backdrop."""
        shot_privacy.set_topmost(self.frame.GetHandle(), False)
        if self.backdrop is not None:
            self.backdrop.Destroy()
            self.backdrop = None
        pump(0.1)

    def grab(self, path: Path) -> None:
        """Verify, crop and save the screen picture; raise ``PrivacyError`` (writing nothing) if unsafe."""
        pump(0.1)
        r = self.frame.GetScreenRect()
        main = (r.x, r.y, r.x + r.width, r.y + r.height)
        own = shot_privacy.own_visible_windows(exclude=[self.backdrop.GetHandle()] if self.backdrop else [])
        crop = shot_privacy.crop_rect(main, own, self.extent)
        n = shot_privacy.verify_private(crop, shot_privacy.pid_at_point)
        from PIL import ImageGrab

        img = ImageGrab.grab(bbox=crop)
        path.parent.mkdir(parents=True, exist_ok=True)
        img.save(path)
        print("saved", path, f"(crop {crop}, {n} points checked, all this process)")


class Session:
    """One state: a temporary settings folder, a window and helpers to drive it."""

    def __init__(self, url: str, token: str, out: Path) -> None:
        """Remember the dev server and the output folder."""
        self.url, self.token, self.out = url, token, out
        self.frame: MainFrame | None = None
        self.tmp = ""

    def open(
        self,
        *,
        configured: bool = True,
        token: str | None = None,
        target: int | None = None,
        parts: list[dict] | None = None,
        **flags,
    ) -> MainFrame:
        """Create fresh settings (and keyring), then the window, and wait until it has loaded."""
        self.tmp = tempfile.mkdtemp(prefix="invbom-shot-")
        os.environ["INVENTREE_BOM_CONFIG_DIR"] = self.tmp
        keyring.set_keyring(MemoryKeyring())
        s = st.Settings(
            server_url=self.url if configured else "",
            win_x=px(20),
            win_y=px(10),
            win_w=px(1180),
            win_h=px(800),
            **flags,
        )
        if target is not None:
            s.set_last_target(BOARD, target)
        if configured:
            st.set_token(self.url, token or self.token)
        source = FIXTURE
        if parts is not None:  # a changed copy of the demo board (written into the temporary folder)
            source = Path(self.tmp) / "parts.json"
            source.write_text(json.dumps(parts), encoding="utf-8")
        self.frame = MainFrame(StartOptions(parts_json=str(source), board_name=BOARD), s)
        self.frame.Show()
        self.frame.start()
        pump(until=lambda: self.frame.idle and not self.frame.loading)
        pump(0.6)
        return self.frame

    def shot(self, name: str, win: wx.Window | None = None) -> None:
        """Screenshot of the frame (or another window) as ``<name>.png``."""
        capture(win or self.frame, self.out / f"{name}.png")

    def close(self) -> None:
        """Close the window and delete the temporary settings."""
        if self.frame:
            self.frame.Close()
            pump(0.3)
            if self.frame:
                self.frame.Destroy()
            pump(0.2)
            self.frame = None
        shutil.rmtree(self.tmp, ignore_errors=True)


def find_dialog(kind: type) -> wx.Dialog | None:
    """The open dialog of a class (modal dialogs are top-level windows)."""
    for w in wx.GetTopLevelWindows():
        if isinstance(w, kind):
            return w
    return None


def after_dialog(kind: type, action: Callable[[wx.Dialog], None], delay: int = 400) -> None:
    """Poll (inside the modal loop) until a dialog of ``kind`` exists, then call ``action(dialog)``."""

    def poll() -> None:
        """Run the action when the dialog is there, else look again shortly."""
        dlg = find_dialog(kind)
        if dlg is None:
            wx.CallLater(150, poll)
        else:
            action(dlg)

    wx.CallLater(delay, poll)


def state_settings(s: Session) -> None:
    """The Settings page of a configured plugin."""
    f = s.open(target=22)
    f.notebook.SetSelection(1)
    pump(0.6)
    s.shot("settings")


def state_first_run(s: Session) -> None:
    """Nothing stored: the window opens on Settings with the welcome hint."""
    s.open(configured=False)
    s.shot("first-run")


def state_search(s: Session) -> None:
    """Typed "PCBA": the result list is open under the search box."""
    f = s.open()
    f.search_box.search.SetValue("PCBA")
    pump(until=lambda: f.search_box.list.IsShown() and f.search_box.list.GetItemCount() > 0)
    pump(0.5)
    s.shot("search")


def state_empty_target(s: Session) -> None:
    """The sensor assembly (no BOM yet): the primary button says Upload BOM."""
    s.open(target=24)
    s.shot("empty-target")


def state_diff(s: Session) -> None:
    """The demo assembly with its BOM: banner and coloured diff, a changed row selected."""
    f = s.open(target=22)
    for i, r in enumerate(f.view_rows):
        if r.status.name == "CHANGED":
            f.list.Select(i)
            break
    pump(0.5)
    s.shot("diff")
    for i, r in enumerate(f.view_rows):
        if r.ipn == "PCBA-DEMO":
            f.list.Select(i)
            f.list.EnsureVisible(i)
            break
    pump(0.5)
    s.shot("diff-ambiguous")


def _select_row(f: MainFrame, pick: Callable[[object], bool]) -> None:
    """Select (and scroll to) the first row of the shown list that ``pick`` accepts."""
    for i, r in enumerate(f.view_rows):
        if pick(r):
            f.list.Select(i)
            f.list.EnsureVisible(i)
            break
    pump(0.5)


def state_problems(s: Session) -> None:
    """The Problems filter, the ambiguous IPN (two parts) selected: problems.png."""
    f = s.open(target=22)
    f._set_filter(vm.FilterMode.PROBLEMS)
    pump(0.4)
    _select_row(f, lambda r: r.ipn == "PCBA-DEMO")
    s.shot("problems")


def state_changes(s: Session) -> None:
    """The Changes filter, the removed server line selected: changes.png."""
    f = s.open(target=22)
    f._set_filter(vm.FilterMode.CHANGES)
    pump(0.4)
    _select_row(f, lambda r: r.status.name == "REMOVED")
    s.shot("changes")


def state_skipped(s: Session) -> None:
    """The Skipped filter: every board part left out of the BOM with its reason, an excluded one selected."""
    f = s.open(target=22)
    f._set_filter(vm.FilterMode.SKIPPED)
    pump(0.4)
    _select_row(f, lambda r: r.first_ref == "U2")
    s.shot("skipped")


def state_removed_explained(s: Session) -> None:
    """A Removed line whose part is on the board but excluded: the Note and the details say so."""
    f = s.open(target=22)
    f._set_filter(vm.FilterMode.CHANGES)
    pump(0.4)
    _select_row(f, lambda r: r.status.name == "REMOVED" and bool(r.include_refs))
    s.shot("removed-explained")


def state_included(s: Session) -> None:
    """The excluded part included by hand: the Removed line is gone, the line is marked + included."""
    f = s.open(target=22)
    f.include_parts(["U2"])
    pump(0.4)
    _select_row(f, lambda r: bool(r.undo_refs) and r.kind is vm.RowKind.LINE)
    s.shot("included")


def state_context_menu(s: Session) -> None:
    """The right-click menu on a Removed line that an excluded part explains (a screen grab: a popup)."""
    f = s.open(target=22)
    f._set_filter(vm.FilterMode.CHANGES)
    pump(0.4)
    _select_row(f, lambda r: r.status.name == "REMOVED" and bool(r.include_refs))
    pump(0.3)
    _popup_grab(s, f, "context-menu")


def board_with_jumper() -> list[dict]:
    """The demo board plus a solder jumper JP1 that has no InvenTree ID (and never has a part)."""
    parts = json.loads(FIXTURE.read_text(encoding="utf-8"))
    parts.append(
        {
            "ref": "JP1",
            "value": "Jumper",
            "footprint": "Jumper:SolderJumper-2_P1.3mm_Open_RoundedPad1.0x1.5mm",
            "fields": {},
            "dnp": False,
            "exclude_from_bom": False,
            "in_schematic": True,
        }
    )
    return parts


def grab_screen(guard: ScreenGuard, name: str, s: Session) -> None:
    """Photograph the guarded screen area (window plus its tooltip) as ``name.png``."""
    guard.grab(s.out / f"{name}.png")


def hover(f: MainFrame, widget: wx.Window) -> None:
    """Put the real mouse pointer on ``widget`` and wait for its tooltip (also over a disabled button)."""
    f.Raise()
    pump(0.3)
    pt = widget.ClientToScreen(wx.Point(widget.GetSize().width // 2, widget.GetSize().height // 2))
    user32 = ctypes.windll.user32
    for i in range(8):  # a few small moves: the tooltip starts from mouse movement over the window
        user32.SetCursorPos(pt.x + (i % 3), pt.y)
        pump(0.12)
    pump(1.6)


def state_tooltip(s: Session) -> None:
    """The Overwrite button greyed out because the server BOM matches the board: hover shows the reason."""
    client = InvenTreeClient(s.url, s.token)
    pk, _ipn = make_scratch(client, "ASSY")
    try:
        f = s.open(target=pk, link_unmatched_by_search=False)
        after_dialog(dialogs.ReportDialog, lambda dlg: dlg.EndModal(wx.ID_CLOSE), delay=600)
        f.on_primary()
        pump(until=lambda: f.idle and not f.loading and f.diff is not None and not f.diff.has_changes)
        pump(0.6)
        assert not f.primary.IsEnabled()
        with ScreenGuard(f, right=500, below=90) as guard:
            hover(f, f.primary)
            grab_screen(guard, "tooltip-disabled", s)
    finally:
        s.close()
        drop_scratch(client, pk)


def state_tooltip_enabled(s: Session) -> None:
    """The Overwrite button on, on the demo assembly: hover says what it will do."""
    f = s.open(target=22)
    assert f.primary.IsEnabled()
    with ScreenGuard(f, right=500, below=90) as guard:
        hover(f, f.primary)
        grab_screen(guard, "tooltip-enabled", s)


def _popup_grab(s: Session, f: MainFrame, name: str) -> None:
    """Open the context menu of the selected row, photograph the guarded area, close it again."""
    result: dict = {}
    with ScreenGuard(f, right=500, below=300) as guard:

        def grab() -> None:
            """Photograph the area with the menu open, then close the menu (also when the grab is refused)."""
            try:
                guard.grab(s.out / f"{name}.png")
            except Exception as exc:  # noqa: BLE001 - re-raised after the menu is closed
                result["error"] = exc
            finally:
                result["done"] = True
                user32 = ctypes.windll.user32
                user32.keybd_event(0x1B, 0, 0, 0)
                user32.keybd_event(0x1B, 0, 2, 0)

        wx.CallLater(900, grab)
        f.list.SetFocus()
        ev = wx.ContextMenuEvent(wx.wxEVT_CONTEXT_MENU, f.list.GetId(), wx.DefaultPosition)
        f.list.GetEventHandler().ProcessEvent(ev)
        pump(until=lambda: result.get("done", False), timeout=10)
        pump(0.3)
    if "error" in result:
        raise result["error"]


def state_ignore_menu(s: Session) -> None:
    """The right-click menu on the unmatched jumper row: Ignore JP1 (no part in InvenTree)."""
    f = s.open(target=22, parts=board_with_jumper())
    f._set_filter(vm.FilterMode.PROBLEMS)
    pump(0.4)
    _select_row(f, lambda r: r.first_ref == "JP1")
    _popup_grab(s, f, "ignore-menu")


def state_ignored(s: Session) -> None:
    """JP1 ignored: the Skipped view lists it as Ignored, the summary line counts it, it is remembered."""
    f = s.open(target=22, parts=board_with_jumper())
    s.shot("before-ignore")
    f.ignore_parts(["JP1"])
    f._set_filter(vm.FilterMode.SKIPPED)
    pump(0.5)
    _select_row(f, lambda r: r.first_ref == "JP1")
    s.shot("ignored")
    saved = json.loads(st.settings_path().read_text(encoding="utf-8"))["ignored_parts"]
    print("settings.json ignored_parts (temporary folder):", list(saved.values()))
    _popup_grab(s, f, "ignored-menu")


def state_unsaved(s: Session) -> None:
    """Unsaved Settings edits: the hint next to Save settings and the banner on the BOM page."""
    f = s.open(target=22)
    sp = f.settings_page
    sp.timeout.SetValue(45)
    sp.url.ChangeValue(s.url.replace("127.0.0.1", "localhost"))
    sp.update_dirty()
    f.notebook.SetSelection(1)
    pump(0.6)
    s.shot("settings-unsaved")
    f.notebook.SetSelection(0)
    pump(0.6)
    s.shot("unsaved-banner")


def state_link(s: Session) -> None:
    """Linking on: the link dialog for an unmatched row, then the row after linking."""
    f = s.open(target=22, link_unmatched_by_search=True)
    for i, r in enumerate(f.view_rows):
        if r.status.name == "UNMATCHED" and "RES-NOPE" in r.ipn:
            f.list.Select(i)
            break
    pump(0.4)

    def act(dlg: dialogs.LinkDialog) -> None:
        """Type a query, wait for results, capture, pick the first one."""
        dlg.box.search.SetValue("1k")

        def ready() -> None:
            """Poll for the results, then screenshot and choose."""
            if dlg.box.list.IsShown() and dlg.box.list.GetItemCount() > 0:
                wx.CallLater(500, finish)
            else:
                wx.CallLater(150, ready)

        def finish() -> None:
            """Capture the dialog and pick the first result."""
            capture(dlg, s.out / "link.png")
            dlg.box.list.Select(0)
            dlg.box.pick_current()

        ready()

    after_dialog(dialogs.LinkDialog, act)
    f.link_selected()
    pump(until=lambda: f.idle)
    pump(0.5)
    for i, r in enumerate(f.view_rows):
        if r.linked:
            f.list.Select(i)
            break
    pump(0.4)
    s.shot("link-done")


def state_confirm(s: Session) -> None:
    """The overwrite confirmation of the demo assembly."""
    f = s.open(target=22)

    def act(dlg: dialogs.ConfirmOverwriteDialog) -> None:
        """Capture the dialog as it opens (keep existing lines ticked), then with it unticked; Cancel."""
        capture(dlg, s.out / "confirm.png")
        if dlg.keep is not None:
            dlg.keep.SetValue(False)
            dlg._show_plan()
            capture(dlg, s.out / "confirm-overwrite.png")
        dlg.EndModal(wx.ID_CANCEL)

    after_dialog(dialogs.ConfirmOverwriteDialog, act)
    f.on_primary()
    pump(0.3)


# Demo assemblies the scratch states create: (IPN, name, revision, description). They look like real parts on
# purpose (they appear in the README screenshots); what marks them as ours is the hidden ``keywords`` value.
SCRATCH_MARKER = "window-shot-scratch"
SCRATCH_PARTS = {
    "ASSY": ("PCBA-CTRL", "Controller Board", "B", "Main controller PCBA"),
    "LOCKED": ("PCBA-PSU", "Power Supply Board", "C", "Released, locked"),
    "STALE": ("PCBA-IO", "I/O Expansion Board", "A", "Digital I/O expansion PCBA"),
}
SEEDED_MAX_PK = 24  # parts 1-24 are the seeded demo data: never touched


def _assembly_list(client: InvenTreeClient) -> list[dict]:
    """All assembly parts on the dev server as raw dicts (plain list or paginated answer)."""
    data = client._request("GET", "/api/part/", params={"assembly": "true", "limit": 500})
    return data["results"] if isinstance(data, dict) else data


def sweep_leftovers(client: InvenTreeClient) -> None:
    """Delete scratch assemblies of an interrupted run: the marker keyword, or the exact demo IPN and name."""
    known = {(ipn, name) for ipn, name, _rev, _desc in SCRATCH_PARTS.values()}
    for part in _assembly_list(client):
        pk = part["pk"]
        if pk <= SEEDED_MAX_PK:
            continue
        if part.get("keywords") == SCRATCH_MARKER or (part.get("IPN"), part.get("name")) in known:
            print(f"removing leftover scratch assembly {pk}")
            drop_scratch(client, pk)


def make_scratch(client: InvenTreeClient, label: str, **extra) -> tuple[int, str]:
    """Create a scratch assembly on the dev server (the caller deletes it with :func:`drop_scratch`)."""
    ipn, name, revision, description = SCRATCH_PARTS[label]
    category = client._request("GET", "/api/part/22/")["category"]
    pk = client._request(
        "POST",
        "/api/part/",
        json={
            "name": name,
            "IPN": ipn,
            "revision": revision,
            "description": description,
            "keywords": SCRATCH_MARKER,
            "category": category,
            "assembly": True,
            "component": False,
            "active": True,
            **extra,
        },
    )["pk"]
    return pk, ipn


def drop_scratch(client: InvenTreeClient, pk: int) -> None:
    """Remove a scratch assembly (unlock, empty its BOM, deactivate, delete); never a seeded part."""
    if pk <= SEEDED_MAX_PK:
        raise RuntimeError(f"refusing to delete seeded part {pk}")
    client._request("PATCH", f"/api/part/{pk}/", json={"locked": False})
    for item in client.get_bom(pk):
        client.delete_bom_item(item.pk)
    client._request("PATCH", f"/api/part/{pk}/", json={"active": False})
    client._request("DELETE", f"/api/part/{pk}/")
    print("scratch assembly removed")


def state_blocked(s: Session) -> None:
    """Two footprints with one designator: red banner, Upload disabled (the user must fix KiCad first)."""
    parts = json.loads(FIXTURE.read_text(encoding="utf-8"))
    twin = dict(next(p for p in parts if p["ref"] == "C2"))
    parts.append(twin)
    f = s.open(target=24, parts=parts)
    s.shot("blocked")
    assert not f.primary.IsEnabled(), "the upload must be blocked"


def state_locked(s: Session) -> None:
    """A locked assembly: the search shows the lock, choosing it gives a red banner and no upload."""
    client = InvenTreeClient(s.url, s.token)
    pk, ipn = make_scratch(client, "LOCKED")
    try:
        client._request("PATCH", f"/api/part/{pk}/", json={"locked": True})
        f = s.open()
        f.search_box.search.SetValue(ipn)
        pump(until=lambda: f.search_box.list.IsShown() and f.search_box.list.GetItemCount() > 0)
        pump(0.5)
        s.shot("locked-search")
        f.search_box.list.Select(0)
        f.search_box.pick_current()
        pump(until=lambda: f.idle and f.target is not None and not f.loading)
        pump(0.6)
        s.shot("locked")
        assert not f.primary.IsEnabled()
    finally:
        s.close()
        drop_scratch(client, pk)


def state_stale(s: Session) -> None:
    """Somebody adds a BOM line after the window loaded the empty BOM: the upload stops, nothing is sent."""
    client = InvenTreeClient(s.url, s.token)
    pk, _ipn = make_scratch(client, "STALE")
    try:
        f = s.open(target=pk, link_unmatched_by_search=False)
        client.create_bom_item(pk, 1, 3, "X1")  # the "other user"
        f.on_primary()
        pump(until=lambda: f.idle and bool(f.notice))
        pump(0.6)
        s.shot("stale")
        assert not any(i.reference != "X1" for i in client.get_bom(pk)), "nothing may be written"
    finally:
        s.close()
        drop_scratch(client, pk)


def state_report(s: Session) -> None:
    """Upload to a scratch assembly, show the report, then the "matches" state afterwards."""
    client = InvenTreeClient(s.url, s.token)
    pk, _ipn = make_scratch(client, "ASSY")
    try:
        f = s.open(target=pk, link_unmatched_by_search=False, validate_after_upload=False)
        s.shot("before-upload")

        def act(dlg: dialogs.ReportDialog) -> None:
            """Capture the report and close it."""
            capture(dlg, s.out / "report.png")
            dlg.EndModal(wx.ID_CLOSE)

        after_dialog(dialogs.ReportDialog, act, delay=600)
        f.on_primary()
        pump(until=lambda: f.idle and not f.loading and f.diff is not None and not f.diff.has_changes)
        pump(0.6)
        s.shot("report-after")
    finally:
        s.close()
        drop_scratch(client, pk)


def state_connect(s: Session) -> None:
    """First run: type address and token, Test connection, Save; the window then loads the BOM page."""
    f = s.open(configured=False)
    sp = f.settings_page
    sp.url.SetValue(s.url)
    sp.token.SetValue(s.token)
    sp._on_test(None)
    pump(until=lambda: sp.test_result.GetLabel().startswith(("\u2713", "\u2717")))
    s.shot("connect-test")
    sp._save(False)
    pump(until=lambda: f.notebook.GetSelection() == 0 and f.idle and not f.loading)
    pump(0.6)
    s.shot("connect-saved")


def state_error(s: Session) -> None:
    """A wrong token: red banner with Open settings / Retry."""
    s.open(token="wrong-token-for-the-screenshot", target=22)
    s.shot("error")


def state_help(s: Session) -> None:
    """The help window: modern and classic view, light and dark, opened at the keep-existing paragraph."""
    from inventree_bom.ui import help as help_mod

    f = s.open(configured=False)  # the Settings page with its (i) buttons is the parent window
    s.shot("help-parent")
    try:
        for mode in ("modern", "classic"):
            if mode == "classic":
                os.environ[help_mod.CLASSIC_ENV] = "1"
            else:
                os.environ.pop(help_mod.CLASSIC_ENV, None)
            for theme in ("light", "dark"):
                win = help_mod.HelpWindow(f, "existing", "existing-keep", dark=(theme == "dark"))
                win.SetPosition((px(60), px(30)))
                if mode == "modern":
                    pump(until=lambda: win._loaded or win.view is None, timeout=30)
                    if win.view is None:
                        raise RuntimeError("the browser engine did not show the page (it fell back)")
                    pump(1.2)  # the jump to the paragraph and its flash
                pump(0.6)
                capture(win, s.out / f"help-{mode}-{theme}.png")
                if mode == "modern" and theme == "light":
                    win.show("start")  # the top of the page, with the sidebar's first group
                    pump(1.0)
                    capture(win, s.out / "help-modern-top.png")
                if mode == "modern" and theme == "dark":
                    win.show("table")  # the status colours on the dark card
                    pump(1.0)
                    capture(win, s.out / "help-modern-dark-table.png")
                win.Destroy()
                pump(0.3)
    finally:
        os.environ.pop(help_mod.CLASSIC_ENV, None)


STATES = {
    "settings": state_settings,
    "first-run": state_first_run,
    "search": state_search,
    "empty-target": state_empty_target,
    "diff": state_diff,
    "problems": state_problems,
    "changes": state_changes,
    "skipped": state_skipped,
    "removed-explained": state_removed_explained,
    "included": state_included,
    "context-menu": state_context_menu,
    "ignore-menu": state_ignore_menu,
    "ignored": state_ignored,
    "tooltip": state_tooltip,
    "tooltip-enabled": state_tooltip_enabled,
    "unsaved": state_unsaved,
    "link": state_link,
    "confirm": state_confirm,
    "report": state_report,
    "connect": state_connect,
    "error": state_error,
    "blocked": state_blocked,
    "locked": state_locked,
    "stale": state_stale,
    "help": state_help,
}


def main() -> int:
    """Parse the arguments and run the chosen states one by one."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--states", default="all", help="comma separated list, or 'all'")
    ap.add_argument("--out", default="out/shots")
    ap.add_argument("--dark", action="store_true", help="run the window in the system's dark appearance")
    args = ap.parse_args()
    names = ALL_STATES if args.states == "all" else [n.strip() for n in args.states.split(",")]
    unknown = [n for n in names if n not in STATES]
    if unknown:
        ap.error(f"unknown state(s): {', '.join(unknown)}")
    # The dev server's address and token are read only when a state needs the server.
    url, token = ("http://127.0.0.1:1", "") if set(names) <= OFFLINE_STATES else load_env()
    out = Path(args.out).resolve()
    # Never the user's real settings or credential store, not even between two states or before the first.
    os.environ["INVENTREE_BOM_CONFIG_DIR"] = tempfile.mkdtemp(prefix="invbom-shot-base-")
    keyring.set_keyring(MemoryKeyring())
    app = wx.App()
    if args.dark:
        app.SetAppearance(wx.App.Appearance.Dark)
    rc = 0
    if not set(names) <= OFFLINE_STATES:
        sweep_leftovers(InvenTreeClient(url, token))
    for name in names:
        s = Session(url, token, out)
        try:
            STATES[name](s)
        except Exception as exc:  # noqa: BLE001 - report and go on with the next state
            print(f"state {name} FAILED: {exc!r}")
            rc = 1
        finally:
            s.close()
    del app
    return rc


if __name__ == "__main__":
    sys.exit(main())
