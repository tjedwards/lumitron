"""The corner picker ([corner] position / enabled, live apply) and the tray icon menu shared by Windows and Linux."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lumitron_host import tray_menu, ui
from lumitron_host.config import AppConfig, CornerConfig, corner_choice
from lumitron_host.daemon import LGC6Daemon
from lumitron_host.desktop_app import InProcessTrayActions
from lumitron_host.oslayer.windows.hotcorner import Win32HotCorner
from lumitron_host.tray_menu import HttpTrayActions, TrayMenu, create_tray, render_menu


def load_toml(text: str) -> AppConfig:
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "config.toml"
        p.write_text(text, encoding="utf-8")
        return AppConfig.load(p)


def round_trip(cfg: AppConfig) -> AppConfig:
    return load_toml(cfg.render_toml())


class CornerChoiceConfig(unittest.TestCase):
    def test_corner_choice_normalises(self):
        self.assertEqual(corner_choice("Top_Left"), "top-left")
        self.assertEqual(corner_choice(" bottom right "), "bottom-right")
        for off in ("none", "None", "off", "disabled"):
            self.assertEqual(corner_choice(off), "none")
        for bad in (None, "", "middle", 3):
            self.assertIsNone(corner_choice(bad))

    def test_choice_and_set_choice(self):
        c = CornerConfig()
        self.assertEqual(c.choice, "bottom-left")
        self.assertTrue(c.set_choice("top-right"))
        self.assertEqual((c.enabled, c.position, c.choice), (True, "top-right", "top-right"))
        self.assertFalse(c.set_choice("top-right"))
        self.assertTrue(c.set_choice("none"))
        self.assertEqual((c.enabled, c.position, c.choice), (False, "top-right", "none"))  # position kept
        self.assertFalse(c.set_choice("none"))
        self.assertTrue(c.set_choice("top-right"))   # same position, but turned back on
        self.assertTrue(c.enabled)

    def test_every_choice_round_trips(self):
        for choice in ("top-left", "top-right", "bottom-left", "bottom-right", "none"):
            cfg = AppConfig()
            cfg.corner.set_choice("top-left")
            cfg.corner.set_choice(choice)
            back = round_trip(cfg)
            self.assertEqual(back.corner.choice, choice)
            self.assertEqual(back.corner.position, "top-left" if choice == "none" else choice)

    def test_none_is_saved_as_enabled_false(self):
        cfg = AppConfig()
        cfg.corner.set_choice("none")
        text = cfg.render_toml()
        self.assertIn("enabled = false", text)
        self.assertIn('position = "bottom-left"', text)
        self.assertIn("Settings > Corner > None", text)   # the template documents it
        self.assertIn('"none" is read as enabled = false', text)

    def test_first_run_on_windows_has_no_hot_corner(self):
        for name, enabled in (("windows", False), ("kde", True)):
            with tempfile.TemporaryDirectory() as d, \
                    mock.patch("lumitron_host.config.oslayer.current", return_value=SimpleNamespace(name=name)):
                p = Path(d) / "config.toml"
                self.assertEqual(AppConfig.load(p).corner.enabled, enabled, name)
                self.assertEqual(AppConfig.load(p).corner.enabled, enabled, name)  # saved, read back
        # An existing config is never changed by the platform default
        with mock.patch("lumitron_host.config.oslayer.current", return_value=SimpleNamespace(name="windows")):
            self.assertTrue(load_toml('[corner]\nenabled = true\n').corner.enabled)

    def test_legacy_configs_load(self):
        # Before the picker: no position key at all
        old = load_toml("[corner]\nenabled = true\nshow_popup = true\n")
        self.assertEqual((old.corner.enabled, old.corner.choice), (True, "bottom-left"))
        # An old "off" switch reads as None and keeps its position
        off = load_toml('[corner]\nenabled = false\nposition = "top-right"\n')
        self.assertEqual((off.corner.choice, off.corner.position), ("none", "top-right"))
        # Hand-written position = "none" / "off" means the same
        for word in ("none", "off"):
            hand = load_toml(f'[corner]\nposition = "{word}"\n')
            self.assertEqual((hand.corner.enabled, hand.corner.position), (False, "bottom-left"))
            self.assertIn("enabled = false", hand.render_toml())
        # show_popup stays its own switch
        quiet = load_toml('[corner]\nshow_popup = false\nposition = "top-left"\n')
        self.assertEqual((quiet.corner.show_popup, quiet.corner.choice), (False, "top-left"))


class FakeHotCorner:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def install(self, cfg, disable_legacy=True):
        self.calls.append(("install", cfg.position))

    def uninstall(self):
        self.calls.append(("uninstall",))


def bare_daemon(cfg: AppConfig) -> LGC6Daemon:
    d = LGC6Daemon.__new__(LGC6Daemon)   # only the corner paths: no D-Bus, no TV
    d.cfg = cfg
    d.hot = FakeHotCorner()
    d.os = SimpleNamespace(name="linux", hot_corner=lambda: d.hot)
    d.corner_parked = False
    d.popup_held = False
    d.unparked = 0
    d.hidden = 0

    async def unpark():
        d.unparked += 1
        d.corner_parked = False

    async def hide():
        d.hidden += 1

    d._on_corner_unpark = unpark
    d._hide_corner_popup = hide
    d.display_mgr = SimpleNamespace(normal_pct=50, dim_percent=30, is_dimmed=False)
    return d


class DaemonCornerLiveApply(unittest.IsolatedAsyncioTestCase):
    async def test_move_reinstalls_and_saves(self):
        cfg = AppConfig()
        d = bare_daemon(cfg)
        with mock.patch.object(AppConfig, "save") as save:
            self.assertTrue(await d.set_corner_choice("top-right"))
            self.assertFalse(await d.set_corner_choice("top-right"))
        self.assertEqual(d.hot.calls, [("install", "top-right")])
        self.assertEqual(save.call_count, 1)
        self.assertEqual(d.hidden, 1)   # a HUD open at the old corner closes

    async def test_none_while_parked_unparks_and_uninstalls(self):
        cfg = AppConfig()
        d = bare_daemon(cfg)
        d.corner_parked = True
        d.popup_held = True
        with mock.patch.object(AppConfig, "save"):
            self.assertTrue(await d.set_corner_choice("none"))
        self.assertEqual(d.unparked, 1)
        self.assertFalse(d.popup_held)
        self.assertEqual(d.hot.calls, [("uninstall",)])
        self.assertFalse(cfg.corner.enabled)

    async def test_hot_corner_failure_still_saves(self):
        cfg = AppConfig()
        d = bare_daemon(cfg)

        def boom(*_a, **_k):
            raise RuntimeError("no kwriteconfig6")

        d.hot.install = boom
        with mock.patch.object(AppConfig, "save") as save:
            self.assertTrue(await d.set_corner_choice("top-left"))
        save.assert_called_once()

    async def test_config_route_applies_and_reports_corner(self):
        cfg = AppConfig()
        d = bare_daemon(cfg)
        with mock.patch.object(AppConfig, "save") as save:
            out = await d._apply_live_config({"corner": ["bottom-right"]})
            self.assertEqual(out["corner"], "bottom-right")
            out = await d._apply_live_config({"corner": ["sideways"]})   # ignored
            self.assertEqual(out["corner"], "bottom-right")
            out = await d._apply_live_config({"corner": ["none"]})
            self.assertEqual(out["corner"], "none")
            out = await d._apply_live_config({})
            self.assertEqual(out["corner"], "none")
        self.assertEqual(save.call_count, 2)
        self.assertEqual(d.hot.calls, [("install", "bottom-right"), ("uninstall",)])


class Win32Uninstall(unittest.TestCase):
    def test_uninstall_stops_and_reinstall_follows_the_new_corner(self):
        events: list[str] = []
        sample = [(2, 2, (0, 0, 100, 100))]   # in the top-left corner of the monitor
        hc = Win32HotCorner(sample=lambda: sample[0], notify=events.append, clock=lambda: 10.0)
        cfg = CornerConfig(position="bottom-left", park_delay_ms=0)
        hc._cfg = cfg
        hc.poll()
        self.assertEqual(events, [])
        cfg.position = "top-left"   # the daemon mutates the same CornerConfig
        hc.poll()
        self.assertEqual(events, ["park"])
        hc.uninstall()
        self.assertFalse(hc.parked)
        self.assertIsNone(hc._thread)


@unittest.skipUnless(sys.platform.startswith("linux"), "KDE/KWin (dbus_fast) is Linux only")
class KWinScript(unittest.TestCase):
    def test_install_reloads_and_uninstall_unloads(self):
        from lumitron_host.oslayer.linux import kde

        runs: list[list[str]] = []
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(kde, "KWIN_SCRIPT_DIR", Path(d) / "lumitron-corner"), \
                mock.patch.object(kde.subprocess, "run", lambda argv, **kw: runs.append(argv)):
            kde.install_kwin_corner_script(CornerConfig(position="top-right"), disable_legacy=False)
            qml = (Path(d) / "lumitron-corner" / "contents" / "ui" / "main.qml").read_text()
            self.assertIn("property bool cornerTop: true", qml)
            self.assertIn("property bool cornerRight: true", qml)
            self.assertIn("lumitron-cornerEnabled", runs[0])
            self.assertEqual(runs[0][-1], "true")
            self.assertTrue(any("unloadScript" in a for a in runs[1]))
            self.assertTrue(any("reconfigure" in a for a in runs[2]))
            self.assertTrue(any("Scripting.start" in a for a in runs[3]))
            runs.clear()
            kde.uninstall_kwin_corner_script()
        self.assertEqual(runs[0][-1], "false")
        self.assertTrue(any("unloadScript" in a for a in runs[1]))
        self.assertFalse(any("Scripting.start" in a for argv in runs for a in argv))


# --- tray menu -------------------------------------------------------------------------------------------------

class FakeActions:
    def __init__(self, corner: str | None = "bottom-left") -> None:
        self._corner = corner
        self.log: list[tuple] = []

    def open_manager(self):
        self.log.append(("open",))

    def corner(self):
        self.log.append(("corner?",))
        return self._corner

    def set_corner(self, choice):
        self.log.append(("corner", choice))
        self._corner = choice

    def quit(self):
        self.log.append(("quit",))

    def restart_app(self):
        self.log.append(("restart_app",))

    def restart_panel(self):
        self.log.append(("restart_panel",))

    def hard_restart_panel(self):
        self.log.append(("hard_restart_panel",))


class FakeAutostart:
    def __init__(self) -> None:
        self.on = False

    def is_enabled(self):
        return self.on

    def enable(self, start_now=True):
        self.on = True

    def disable(self):
        self.on = False


class Signal:
    def __init__(self) -> None:
        self.slots: list = []

    def connect(self, fn):
        self.slots.append(fn)

    def emit(self, *a):
        for fn in self.slots:
            fn(*a)


class FakeAction:
    def __init__(self, text, parent=None):
        self.text, self.parent = text, parent
        self.checkable = self.checked = False
        self.enabled = True
        self.triggered = Signal()
        self.blocked = False

    def setCheckable(self, v): self.checkable = v
    def setChecked(self, v): self.checked = v
    def setEnabled(self, v): self.enabled = v

    def blockSignals(self, v):
        was, self.blocked = self.blocked, v
        return was

    def trigger(self):
        if self.checkable:
            self.checked = True if self.group is not None else not self.checked
        self.triggered.emit(self.checked)

    group = None


class FakeGroup:
    def __init__(self, parent):
        self.actions: list[FakeAction] = []

    def setExclusive(self, v): self.exclusive = v

    def addAction(self, a):
        a.group = self
        self.actions.append(a)


class FakeMenu:
    def __init__(self, title: str = "") -> None:
        self.title = title
        self.entries: list = []
        self.enabled = True
        self.aboutToShow = Signal()

    def addAction(self, a): self.entries.append(a)
    def addSeparator(self): self.entries.append("---")

    def addMenu(self, title):
        m = FakeMenu(title)
        self.entries.append(m)
        return m

    def setEnabled(self, v): self.enabled = v
    def blockSignals(self, v): return False

    def find(self, text):
        for e in self.entries:
            if getattr(e, "text", None) == text or getattr(e, "title", None) == text:
                return e
        raise KeyError(text)


class FakeTrayIcon:
    class ActivationReason:
        Trigger, DoubleClick, Context, MiddleClick = range(4)

    def __init__(self, icon, parent):
        self.activated = Signal()
        self.menu = None

    def setToolTip(self, t): self.tip = t
    def setContextMenu(self, m): self.menu = m


FAKE_QT = SimpleNamespace(QMenu=FakeMenu, QAction=FakeAction, QActionGroup=FakeGroup, QIcon=lambda *a: ("icon", a),
                          QSystemTrayIcon=FakeTrayIcon)


class TrayMenuModel(unittest.TestCase):
    def test_items_match_the_windows_menu_plus_the_corner(self):
        texts = [i.text for i in TrayMenu(FakeActions()).items]
        self.assertEqual(texts, ["Open Lumitron", "Hot corner", "", "Restart panel", "Hard restart panel", "Restart Lumitron (PC app)", "Quit Lumitron"])
        with_login = [i.text for i in TrayMenu(FakeActions(), autostart=FakeAutostart()).items]
        self.assertEqual(with_login, ["Open Lumitron", "Hot corner", "Start at login", "", "Restart panel", "Hard restart panel", "Restart Lumitron (PC app)", "Quit Lumitron"])
        corner = TrayMenu(FakeActions()).items[1]
        self.assertEqual([c.text for c in corner.children],
                         ["Top-left", "Top-right", "Bottom-left", "Bottom-right", "None"])

    def test_render_and_wiring(self):
        acts = FakeActions("top-right")
        auto = FakeAutostart()
        model = TrayMenu(acts, autostart=auto)
        menu = render_menu(model, FAKE_QT)
        menu.aboutToShow.emit()
        corner = menu.find("Hot corner")
        self.assertTrue(corner.enabled)
        checked = [a.text for a in corner.entries if a.checked]
        self.assertEqual(checked, ["Top-right"])
        self.assertIs(corner.entries[0].group, corner.entries[4].group)   # one exclusive group

        corner.find("None").trigger()
        self.assertIn(("corner", "none"), acts.log)
        menu.find("Open Lumitron").trigger()
        menu.find("Restart panel").trigger()
        menu.find("Hard restart panel").trigger()
        menu.find("Restart Lumitron (PC app)").trigger()
        menu.find("Quit Lumitron").trigger()
        self.assertEqual([e for e in acts.log if e[0] in ("open", "quit", "restart_app", "restart_panel", "hard_restart_panel")],
                         [("open",), ("restart_panel",), ("hard_restart_panel",), ("restart_app",), ("quit",)])

        login = menu.find("Start at login")
        login.trigger()
        self.assertTrue(auto.on)
        auto.on = False   # changed elsewhere: the next opening shows it
        menu.aboutToShow.emit()
        self.assertFalse(login.checked)

    def test_corner_disabled_while_the_daemon_is_down(self):
        acts = FakeActions(None)
        menu = render_menu(TrayMenu(acts), FAKE_QT)
        menu.aboutToShow.emit()
        corner = menu.find("Hot corner")
        self.assertFalse(corner.enabled)
        self.assertEqual([a.text for a in corner.entries if a.checked], [])

    def test_refresh_survives_an_error(self):
        acts = FakeActions()
        acts.corner = mock.Mock(side_effect=OSError("refused"))
        model = TrayMenu(acts)
        model.refresh()
        self.assertFalse(model.items[1].enabled())

    def test_left_click_opens_the_manager(self):
        acts = FakeActions()
        tray, menu = create_tray(object(), TrayMenu(acts), FAKE_QT)
        self.assertIs(tray.menu, menu)
        self.assertEqual(tray.tip, "Lumitron")
        tray.activated.emit(FakeTrayIcon.ActivationReason.Context)
        tray.activated.emit(FakeTrayIcon.ActivationReason.Trigger)
        tray.activated.emit(FakeTrayIcon.ActivationReason.DoubleClick)
        self.assertEqual(acts.log.count(("open",)), 2)


class FakeResp:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self): return self.body
    def __enter__(self): return self
    def __exit__(self, *a): return False


class HttpActions(unittest.TestCase):
    def make(self, reply=b'{"corner": "top-left"}', fail=False):
        sent: list = []

        def opener(req, timeout):
            sent.append((req.get_method(), req.full_url, dict(req.header_items()), req.data, timeout))
            if fail:
                raise OSError("connection refused")
            return FakeResp(reply)

        quits: list = []
        a = HttpTrayActions(49999, on_quit=lambda: quits.append(1), opener=opener, spawn=lambda fn: fn())
        return a, sent, quits

    def test_routes(self):
        a, sent, quits = self.make()
        self.assertEqual(a.corner(), "top-left")
        a.set_corner("none")
        a.open_manager()
        a.quit()
        self.assertEqual([(m, u) for m, u, *_ in sent], [
            ("GET", "http://127.0.0.1:49999/config"),
            ("GET", "http://127.0.0.1:49999/config?corner=none"),
            ("POST", "http://127.0.0.1:49999/lumitron/ui"),
            ("POST", "http://127.0.0.1:49999/quit"),
        ])
        self.assertEqual(sent[1][2].get("X-lumitron"), "tray")
        self.assertEqual(sent[2][2].get("X-lumitron"), "tray")
        self.assertEqual(sent[3][2].get("X-lumitron"), "quit")   # urllib capitalises header names
        self.assertEqual(json.loads(sent[2][3]), {})
        self.assertEqual(quits, [1])

    def test_daemon_down(self):
        a, _, quits = self.make(fail=True)
        self.assertIsNone(a.corner())
        self.assertFalse(a.alive())
        a.quit()   # logged, and the tray still quits
        self.assertEqual(quits, [1])
        b, _, _ = self.make(reply=b"not json")
        self.assertIsNone(b.corner())


class InProcessActions(unittest.TestCase):
    def test_calls_go_onto_the_daemon_loop(self):
        submitted: list = []
        daemon = SimpleNamespace(cfg=AppConfig(), set_corner_choice=lambda c: ("set", c),
                                 _open_lumitron_ui=lambda: ("open",))
        dt = SimpleNamespace(daemon=daemon, finished=SimpleNamespace(is_set=lambda: False),
                             submit=lambda fn: submitted.append(fn()), request_stop=mock.Mock())
        allowed: list = []
        a = InProcessTrayActions(dt, SimpleNamespace(allow_foreground=lambda: allowed.append(1)))
        self.assertEqual(a.corner(), "bottom-left")
        a.set_corner("top-right")
        a.open_manager()
        a.quit()
        self.assertEqual(submitted, [("set", "top-right"), ("open",)])
        self.assertEqual(allowed, [1])
        dt.request_stop.assert_called_once()
        dt.daemon = None
        self.assertIsNone(a.corner())


# --- Linux tray process launch -----------------------------------------------------------------------------------

class TrayLaunch(unittest.TestCase):
    def test_pyside_python(self):
        with mock.patch("importlib.util.find_spec", return_value=object()):
            self.assertEqual(ui.pyside_python("/usr/bin/python3", probe=lambda p: False), sys.executable)
        with mock.patch("importlib.util.find_spec", return_value=None):
            self.assertEqual(ui.pyside_python("/usr/bin/python3", probe=lambda p: True), "/usr/bin/python3")
            self.assertIsNone(ui.pyside_python("/usr/bin/python3", probe=lambda p: False))
            self.assertIsNone(ui.pyside_python(None, probe=lambda p: True))

    def test_argv(self):
        own = ui.tray_argv(sys.executable, 49152)
        self.assertEqual(own, [sys.executable, "-m", "lumitron_host.ui.tray", "--port", "49152"])
        other = ui.tray_argv("/usr/bin/python3", 49152)
        self.assertEqual(other[:2], ["/usr/bin/python3", "-c"])
        self.assertIn(f"sys.path.append({str(ui.PKG_DIR.parent)!r})", other[2])   # appended, never prepended
        self.assertEqual(other[3:], ["--port", "49152"])
        boot = compile(other[2], "<tray boot>", "exec")   # valid Python
        self.assertIsNotNone(boot)
        unit = ui.tray_unit_argv(sys.executable, 1)
        self.assertEqual(unit[:5], ["systemd-run", "--user", "--collect", "--quiet", "--unit=lumitron-tray"])


class FakeProc:
    def __init__(self, rc: int) -> None:
        self.returncode = rc

    async def communicate(self):
        return b"", b""


class DaemonTray(unittest.IsolatedAsyncioTestCase):
    def daemon(self, name="linux"):
        d = LGC6Daemon.__new__(LGC6Daemon)
        d.cfg = AppConfig()
        d.os = SimpleNamespace(name=name)
        return d

    async def run_start(self, d, rcs, python=sys.executable):
        launched: list = []

        async def fake_exec(*argv, **kw):
            launched.append(argv)
            return FakeProc(rcs.pop(0))

        with mock.patch("lumitron_host.daemon.asyncio.create_subprocess_exec", fake_exec), \
                mock.patch("lumitron_host.daemon.ui.pyside_python", return_value=python), \
                mock.patch("lumitron_host.daemon.asyncio.sleep", mock.AsyncMock()), \
                mock.patch.dict("os.environ", {"LUMITRON_TRAY": "1"}):
            await d._start_tray()
        return launched

    async def test_starts_the_unit_once(self):
        d = self.daemon()
        launched = await self.run_start(d, [3, 0])
        self.assertEqual(launched[0][:3], ("systemctl", "--user", "is-active"))
        self.assertEqual(launched[1][0], "systemd-run")
        self.assertIn("--unit=lumitron-tray", launched[1])
        self.assertTrue(d._tray_started)

    async def test_already_running_is_left_alone(self):
        d = self.daemon()
        launched = await self.run_start(d, [0])
        self.assertEqual(len(launched), 1)
        self.assertTrue(d._tray_started)

    async def test_retry_then_give_up_quietly(self):
        d = self.daemon()
        launched = await self.run_start(d, [3, 1, 1])
        self.assertEqual(len(launched), 3)
        self.assertFalse(getattr(d, "_tray_started", False))

    async def test_no_pyside_or_not_linux(self):
        d = self.daemon()
        self.assertEqual(await self.run_start(d, [], python=None), [])
        w = self.daemon("windows")
        self.assertEqual(await self.run_start(w, []), [])

    async def test_stop(self):
        d = self.daemon()
        d._tray_started = True
        d._tray_task = asyncio.create_task(asyncio.sleep(10))
        launched: list = []

        async def fake_exec(*argv, **kw):
            launched.append(argv)
            return FakeProc(0)

        with mock.patch("lumitron_host.daemon.asyncio.create_subprocess_exec", fake_exec):
            await d._stop_tray()
            await d._stop_tray()   # once only
        self.assertTrue(d._tray_task.cancelled())
        self.assertEqual(launched, [("systemctl", "--user", "stop", "--no-block", "lumitron-tray")])


def _has_qt_widgets() -> bool:
    try:
        import PySide6.QtWidgets  # noqa: F401
    except ImportError:
        return False
    return True


@unittest.skipUnless(_has_qt_widgets(), "PySide6 (ui extra)")
class RealQtMenu(unittest.TestCase):
    """The radio group stays exclusive after the menu re-checks an item (QActionGroup listens to changed())."""

    def test_exclusive_after_refresh(self):
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        acts = FakeActions("top-right")
        menu = render_menu(TrayMenu(acts), tray_menu.qt_classes())
        menu._lumitron_refresh()
        corner = next(a.menu() for a in menu.actions() if a.text() == "Hot corner")
        items = {a.text(): a for a in corner.actions()}
        self.assertEqual([t for t, a in items.items() if a.isChecked()], ["Top-right"])
        items["Bottom-left"].trigger()
        self.assertEqual([t for t, a in items.items() if a.isChecked()], ["Bottom-left"])
        self.assertIn(("corner", "bottom-left"), acts.log)
        acts._corner = "none"   # moved elsewhere (Settings tab): the next opening follows
        menu._lumitron_refresh()
        self.assertEqual([t for t, a in items.items() if a.isChecked()], ["None"])
        self.assertIsNotNone(app)


class TrayModuleIsStdlibOnly(unittest.TestCase):
    def test_no_heavy_imports(self):
        src = Path(tray_menu.__file__).read_text(encoding="utf-8")
        for mod in ("from .config", "from . import oslayer", "import PySide6\n"):
            self.assertNotIn(mod, src)


if __name__ == "__main__":
    unittest.main()
