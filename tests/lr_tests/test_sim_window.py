"""The Simulator window (lobster_roll/sim/window.py), offscreen: film, faults and readouts, on an in-process
simulator and on one behind a control port; the Capture page's Simulator… button, the launcher's
Simulator menu and `python -m lobster_roll.sim --gui`.

The window is driven as a person would: buttons clicked, fields set through their own controls.
"""

import os
import unittest
from unittest import mock

from PySide6.QtWidgets import QLabel, QMainWindow, QPushButton

import dumbconvert.app as dc
import lobster_roll.__main__ as launcher
from lobster_roll import DEVICE_ENV, SIMULATE_ENV
from lobster_roll.advance.settings_panel import NumberField
from lobster_roll.advance.strategy import DEFAULT_LEADER_MM, PRESETS
from lobster_roll.advance.strip import SIM_MAX_STRIP_MM, UNCUT_FRAMES, UNCUT_LEADER_MM, uncut_length_mm
from lobster_roll.device.client import RobolobsterClient
from lobster_roll.device.clock import RealClock
from lobster_roll.device.transport import SerialTransport
from lobster_roll.sim import __main__ as sim_main
from lobster_roll.sim import window as w
from lobster_roll.sim.control import ControlClient, ControlError
from lobster_roll.sim.robolobster import FAULTS, STEPS_PER_MM, SimRobolobster
from lobster_roll.sim.server import SimServer, parse_fault
from lobster_roll.sim.transport import SimTransport
from lr_tests.test_manual_mode import Harness, wait_until


def visible_texts(widget) -> list[str]:
    return [label.text() for label in widget.findChildren(QLabel) if label.isVisibleTo(widget)]


class WindowTestCase(unittest.TestCase):
    def local_window(self) -> tuple[w.SimulatorWindow, SimRobolobster, SimTransport]:
        """A window on an in-process simulator with a host connected (garbage and long lines need one)."""
        sim = SimRobolobster()
        self.addCleanup(sim.close)
        transport = SimTransport(sim)
        transport.open()
        self.addCleanup(transport.close)
        return self.window(sim), sim, transport

    def window(self, source) -> w.SimulatorWindow:
        win = w.SimulatorWindow(source)
        win.show()
        self.addCleanup(win.shutdown)
        self.addCleanup(win.close)
        return win

    def server(self) -> SimServer:
        server = SimServer(port=0, control=True).start()
        self.addCleanup(server.close)
        return server

    @staticmethod
    def click(win: w.SimulatorWindow, name: str) -> None:
        b = win.findChild(QPushButton, name)
        assert b is not None, name
        b.click()

    @staticmethod
    def readouts(win: w.SimulatorWindow) -> dict[str, str]:
        return {key: label.text() for key, label in win.values.items()}


class FilmTest(WindowTestCase):
    def test_every_format_loads_as_an_uncut_roll(self):
        win, sim, _ = self.local_window()
        for i, (name, preset) in enumerate(PRESETS.items()):
            with self.subTest(format=name):
                win.format_combo.setCurrentIndex(i)
                win.format_combo.activated.emit(i)
                win.kind_tabs.select(w.UNCUT, animate=False)
                frames = UNCUT_FRAMES[name][0]
                self.assertEqual(win.frames_combo.currentData(), frames, "the first count is the default")
                length = uncut_length_mm(frames, preset.pitch_mm)
                self.assertIn(f"{length:,.0f} mm", win.uncut_about.text())
                self.click(win, "simLoad")
                f = sim.film
                self.assertEqual((f.format, f.uncut, f.pitch_mm), (name, True, preset.pitch_mm))
                self.assertAlmostEqual(f.strip_mm, length)
                self.assertEqual(f.leader_mm, UNCUT_LEADER_MM, "an uncut roll has no leader by default")
                self.assertIn(f"{name} uncut roll", win.values["film"].text())

    def test_35mm_offers_36_or_24_frames(self):
        win, sim, _ = self.local_window()
        self.assertEqual([win.frames_combo.itemData(i) for i in range(win.frames_combo.count())],
                         list(UNCUT_FRAMES["35 mm"]))
        win.frames_combo.setCurrentIndex(1)
        win.frames_combo.activated.emit(1)
        self.click(win, "simLoad")
        self.assertAlmostEqual(sim.film.strip_mm, uncut_length_mm(24, PRESETS["35 mm"].pitch_mm))

    def test_every_format_loads_as_a_strip_with_or_without_a_leader(self):
        win, sim, _ = self.local_window()
        win.kind_tabs.select(w.STRIP, animate=False)
        for i, (name, preset) in enumerate(PRESETS.items()):
            for leader in (w.OFF, w.ON):
                with self.subTest(format=name, leader=leader):
                    win.format_combo.setCurrentIndex(i)
                    win.format_combo.activated.emit(i)
                    win.strip_length.set_value(140 + i, emit=True)
                    win.leader_tabs.select(leader, animate=False)
                    self.click(win, "simLoad")
                    f = sim.film
                    self.assertEqual((f.format, f.uncut, f.pitch_mm), (name, False, preset.pitch_mm))
                    self.assertEqual(f.strip_mm, 140 + i)
                    self.assertEqual(f.leader_mm, DEFAULT_LEADER_MM if leader == w.ON else 0.0)
                    self.assertIn(f"{preset.frames_per_strip} frames per strip", win.per_strip_note.text())

    def test_choosing_uncut_turns_the_leader_off(self):
        win, _, _ = self.local_window()
        win.kind_tabs.select(w.STRIP, animate=False)
        win.leader_tabs.select(w.ON, animate=False)
        self.assertTrue(win.leader_length.isEnabled())
        win.kind_tabs.select(w.UNCUT, animate=False)
        self.assertEqual(win.leader_tabs.current, w.OFF)
        self.assertFalse(win.leader_length.isEnabled())
        self.assertEqual(win.film_params()["leader_mm"], 0.0)

    def test_the_strip_length_refuses_more_than_the_cap(self):
        win, sim, _ = self.local_window()
        win.kind_tabs.select(w.STRIP, animate=False)
        field = win.strip_length
        self.assertIsInstance(field, NumberField)
        self.assertEqual(field.hi, SIM_MAX_STRIP_MM)
        field.edit()                                     # typed, as a person does
        edit = field.findChild(dc.NumberEdit)
        assert edit is not None
        edit.setText(f"{SIM_MAX_STRIP_MM + 500:g}")
        edit.editingFinished.emit()
        self.assertEqual(field.value(), SIM_MAX_STRIP_MM)
        self.click(win, "simLoad")
        self.assertEqual(sim.film.strip_mm, SIM_MAX_STRIP_MM)
        with self.assertRaises(ControlError):           # and the simulator refuses a longer one itself
            win.link.request("load", format="35 mm", length_mm=SIM_MAX_STRIP_MM + 1)
        self.assertIn("placeholder, not a device limit", win.strip_about.text())

    def test_unload_empties_the_device(self):
        win, sim, _ = self.local_window()
        self.click(win, "simUnload")
        self.assertFalse(sim.film.has_film)
        self.assertEqual(win.values["film"].text(), "No film")
        self.assertEqual(win.values["gate"].text(), "–")


class LabelsTest(WindowTestCase):
    def test_the_three_labels_are_shown(self):
        win, _, _ = self.local_window()
        texts = "\n".join(visible_texts(win))
        self.assertIn(f"{STEPS_PER_MM:g} half-steps per mm (estimate; no microstepping)", texts)
        self.assertEqual(w.CALIBRATION_LABEL, "102.2 half-steps per mm (estimate; no microstepping)")
        self.assertIn("Slip (not measured on the hardware; constant fraction of each move)", texts)
        self.assertIn("the device has no sensors and still reports done; only the camera can see this.", texts)
        for kind in w.CAMERA_ONLY:
            self.assertIn(w.NO_SENSORS_NOTE, win.fault_buttons[kind].toolTip())
        self.assertIn("Simulator truth (not available on the device)", texts)
        self.assertIn(w.CUT_TONGUE_NOTE, texts)


class FaultsTest(WindowTestCase):
    def test_every_fault_the_simulator_supports_has_a_button(self):
        win, _, _ = self.local_window()
        self.assertEqual(set(win.fault_buttons), set(FAULTS))

    def test_every_fault_button_changes_the_readouts(self):
        win, sim, transport = self.local_window()
        for kind in FAULTS:
            with self.subTest(fault=kind):
                if not sim.linked:
                    transport.close()                    # plugged back in after Disconnect
                    transport.open()
                    win.refresh()
                before = self.readouts(win)
                count = sim.faults_injected
                self.click(win, f"simFault_{kind}")
                self.assertEqual(sim.faults_injected, count + 1, win.status.text())
                self.assertNotEqual(self.readouts(win), before)
                self.assertIn("Injected", win.status.text())

    def test_fault_parameters_reach_the_simulator(self):
        win, sim, _ = self.local_window()
        win.fault_fields["slip"]["rate"].set_value(0.05)  # type: ignore[union-attr]
        self.click(win, "simFault_slip")
        self.assertEqual(sim.film.slip_rate, 0.05)
        stall = win.fault_fields["stall"]
        stall["steps"].set_value(40)                       # type: ignore[union-attr]
        stall["section"].setCurrentIndex(stall["section"].findData("Second"))  # type: ignore[union-attr]
        self.click(win, "simFault_stall")
        self.assertEqual(sim.film.lost_steps, [0.0, 40.0])
        win.fault_fields["jam"]["at_mm"].set_value(30)     # type: ignore[union-attr]
        self.click(win, "simFault_jam")
        self.assertIn("jam at 30 mm (armed)", win.values["faults"].text())
        self.click(win, "simClearFaults")
        self.assertEqual(win.values["faults"].text(), "None")
        self.assertEqual(sim.film.slip_rate, 0.0)

    def test_fault_specs_are_what_parse_fault_takes(self):
        cases = {
            ("jam", (("at_mm", 0.0),)): "jam",
            ("jam", (("at_mm", 30.0),)): "jam:at_mm=30",
            ("slip", (("rate", 0.02),)): "slip:rate=0.02",
            ("stall", (("steps", 200.0), ("section", "Both"))): "stall:steps=200",
            ("stall", (("steps", 5.0), ("section", "First"))): "stall:steps=5,section=0",
            ("reset", (("at_mm", 0.0), ("reason", "brownout"))): "reset:reason=brownout",
            ("timeout", (("cmd", "status"),)): "timeout:cmd=status",
            ("long_line", ()): "long_line",
        }
        for (kind, values), spec in cases.items():
            with self.subTest(spec=spec):
                self.assertEqual(w.fault_spec(kind, dict(values)), spec)
                self.assertEqual(parse_fault(spec)[0], kind)

    def test_a_refused_fault_is_said_in_the_window(self):
        sim = SimRobolobster()
        self.addCleanup(sim.close)
        win = self.window(sim)                             # no host: there is nobody to send garbage to
        self.click(win, "simFault_garbage")
        self.assertIn("needs a transport", win.status.text())
        self.assertEqual(sim.faults_injected, 0)

    def test_switch_off_and_on_keeps_the_film(self):
        win, sim, _ = self.local_window()
        win.kind_tabs.select(w.STRIP, animate=False)
        win.strip_length.set_value(300, emit=True)
        self.click(win, "simLoad")
        self.click(win, "simPowerCycle")
        self.assertEqual(sim.film.strip_mm, 300)
        self.assertIn("switched off and on", win.status.text())


class FollowingTest(WindowTestCase):
    def test_the_readouts_follow_a_move_without_a_click(self):
        server = self.server()
        win = self.window(server.control_url)
        client = RobolobsterClient(SerialTransport(server.url), RealClock())
        self.addCleanup(client.close)
        client.connect()
        client.move_mm(5.0).wait(10)
        wait_until(lambda: win.values["pos"].text().startswith("5.0 mm"), 5.0, "the window to follow the move")
        self.assertIn("half-steps", win.values["first"].text())
        self.assertNotEqual(win.values["first"].text(), "0 half-steps, coils off")

    def test_a_remote_window_loads_film_and_injects_faults(self):
        server = self.server()
        win = self.window(server.control_url)
        self.assertEqual(win.link.where, server.control_url)
        self.assertIn(server.control_url, win.windowTitle())
        win.kind_tabs.select(w.STRIP, animate=False)
        win.strip_length.set_value(250, emit=True)
        self.click(win, "simLoad")
        self.assertEqual(server.sim.film.strip_mm, 250)
        win.fault_fields["slip"]["rate"].set_value(0.02)   # type: ignore[union-attr]
        self.click(win, "simFault_slip")
        self.assertEqual(server.sim.film.slip_rate, 0.02)
        self.assertIn("slip 0.02", win.values["faults"].text())

    def test_a_handed_in_control_client_is_left_open(self):
        server = self.server()
        assert server.control_url is not None
        control = ControlClient(server.control_url)
        self.addCleanup(control.close)
        link = w.SimulatorLink(control)
        link.close()
        self.assertTrue(control.answers())

    def test_hiding_the_window_stops_following(self):
        win, _, _ = self.local_window()
        self.assertIsNotNone(win.link._subscription)
        win.hide()
        self.assertIsNone(win.link._subscription)
        win.show()
        self.assertIsNotNone(win.link._subscription)

    def test_show_simulator_raises_the_window_already_open(self):
        sim = SimRobolobster()
        self.addCleanup(sim.close)
        first = w.show_simulator(sim)
        self.addCleanup(first.shutdown)
        self.addCleanup(first.close)
        self.assertIs(w.show_simulator(sim), first)


class CapturePageTest(Harness):
    """Simulator… on the Capture page opens the window on the simulator in use."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {SIMULATE_ENV: "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(DEVICE_ENV, None)
        super().setUp()
        self.addCleanup(self.close_windows)

    @staticmethod
    def close_windows():
        for win in list(w._windows.values()):
            win.shutdown()
            win.close()
        w._windows.clear()

    def test_the_button_shows_once_a_simulator_is_connected_and_opens_the_window(self):
        button = self.btn("showSimulator")
        self.assertFalse(button.isVisibleTo(self.page))
        self.connect()
        self.assertTrue(button.isVisibleTo(self.page))
        button.click()
        win = w._windows.get(self.sim)
        assert win is not None
        self.assertTrue(win.isVisible())
        self.assertTrue(win.link.local)
        self.page.show_disconnected()
        self.assertFalse(button.isVisibleTo(self.page))

    def test_the_menu_opens_the_window_before_connect(self):
        self.manual.show_simulator()
        self.assertIsNotNone(self.manual.client, "the in-process simulator is made without connecting")
        win = w._windows.get(self.sim)
        assert win is not None
        self.assertTrue(win.isVisible())
        self.assertFalse(self.page.connected)

    def test_no_button_for_a_device_that_is_not_a_simulator(self):
        os.environ[SIMULATE_ENV] = "0"
        self.connect()
        self.assertFalse(self.btn("showSimulator").isVisibleTo(self.page))
        self.manual.show_simulator()
        self.assertEqual(w._windows, {})
        self.assertIn("not a simulator", self.status_text())


class LauncherMenuTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, dc, "MainWindow", dc.MainWindow)
        self.addCleanup(setattr, dc, "APP_NAME", dc.APP_NAME)
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(DEVICE_ENV, None)

    def test_install_adds_the_menu_only_for_the_in_process_simulator(self):
        os.environ[SIMULATE_ENV] = "1"
        os.environ[DEVICE_ENV] = "socket://localhost:5555"
        launcher.install()
        self.assertFalse(getattr(dc.MainWindow, "simulator_menu", False), "a device address wins")
        os.environ.pop(DEVICE_ENV)
        launcher.install()
        self.assertTrue(getattr(dc.MainWindow, "simulator_menu", False))
        wrapped = dc.MainWindow
        launcher.install()
        self.assertIs(dc.MainWindow, wrapped, "installed once")

    def test_the_menu_shows_the_simulator(self):
        os.environ[SIMULATE_ENV] = "1"

        class Window(QMainWindow):
            def __init__(self):
                super().__init__()
                self.capture_manual = mock.Mock()

        win = launcher.with_simulator_menu(Window)()
        self.addCleanup(win.close)
        menus = [a.text() for a in win.menuBar().actions()]
        self.assertEqual(menus, ["Simulator"])
        self.assertEqual(win.simulator_action.text(), "Show Simulator…")
        win.simulator_action.trigger()
        win.capture_manual.show_simulator.assert_called_once_with()

    def test_no_menu_without_the_simulator(self):
        os.environ.pop(SIMULATE_ENV, None)
        win = launcher.with_simulator_menu(QMainWindow)()
        self.addCleanup(win.close)
        self.assertEqual(win.menuBar().actions(), [])


class GuiCommandTest(unittest.TestCase):
    def test_gui_serves_with_its_control_port_and_opens_the_window(self):
        seen = {}

        def run_gui(server):
            seen["url"], seen["control"] = server.url, server.control_url
            server.close()
            return 0

        with mock.patch.object(sim_main, "run_gui", side_effect=run_gui), mock.patch("builtins.print"):
            self.assertEqual(sim_main.main(["--gui", "--tcp", "0"]), 0)
        self.assertTrue(seen["control"].startswith("socket://"))

    def test_tcp_is_needed_without_gui_and_gui_needs_the_control_port(self):
        with mock.patch("sys.stderr"):
            with self.assertRaises(SystemExit):
                sim_main.main([])
            with self.assertRaises(SystemExit):
                sim_main.main(["--gui", "--control-port", "0"])

    def test_gui_defaults_to_the_documented_port(self):
        args = sim_main.build_parser().parse_args(["--gui"])
        self.assertIsNone(args.tcp)
        self.assertEqual(sim_main.GUI_PORT, 5555)

