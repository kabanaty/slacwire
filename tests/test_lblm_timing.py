"""Offline tests for LBLM timing-in (suite/_lblm_timing.py and its plot)."""

import itertools
import json
import math
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import matplotlib

matplotlib.use("Agg")

# Same lightweight stubs as test_suite.py, so the suite imports without the
# accelerator stack. setdefault keeps whichever test module installed them first.
fake_slac_devices_reader = types.ModuleType("slac_devices.reader")
fake_slac_devices_reader.create_wire = MagicMock()
fake_slac_measurements = types.ModuleType("slac_measurements")
fake_slac_measurements_wires = types.ModuleType("slac_measurements.wires")
fake_slac_measurements_scan = types.ModuleType("slac_measurements.wires.scan")
fake_slac_measurements_analysis = types.ModuleType("slac_measurements.wires.analysis")
fake_slac_measurements_results = types.ModuleType("slac_measurements.wires.analysis.results")
fake_slac_measurements_results.load_from_h5 = MagicMock()
fake_slac_measurements_scan.WireBeamProfileMeasurement = MagicMock()
fake_slac_measurements.wires = fake_slac_measurements_wires
fake_slac_measurements_wires.analysis = fake_slac_measurements_analysis
fake_slac_measurements_analysis.results = fake_slac_measurements_results
sys.modules.setdefault("slac_devices.reader", fake_slac_devices_reader)
sys.modules.setdefault("slac_measurements", fake_slac_measurements)
sys.modules.setdefault("slac_measurements.wires", fake_slac_measurements_wires)
sys.modules.setdefault("slac_measurements.wires.scan", fake_slac_measurements_scan)
sys.modules.setdefault("slac_measurements.wires.analysis", fake_slac_measurements_analysis)
sys.modules.setdefault("slac_measurements.wires.analysis.results", fake_slac_measurements_results)

from slac_devices.tpr import TICK_NS, TPR  # noqa: E402

from slacwire.suite import WireScanSuite  # noqa: E402
from slacwire.suite import _lblm_timing  # noqa: E402
from slacwire.suite._lblm_timing import (  # noqa: E402
    LBLMTimingAbort,
    LBLMTimingMixin,
    LBLMTimingResult,
    MsgdlyPass,
    peak_snr,
    scan_values,
)
from slacwire.view import WireScanView  # noqa: E402

PARK = 15000
ORIGINAL = 112050.0
PEAK = 112290.0


class FakeWire:
    """Wire stand-in: records every write in ``events``."""

    def __init__(self, temperature=25.0):
        self.name = "WS0H04"
        self.metadata = SimpleNamespace(detectors=["LBLM01A", "LBLM01B", "TMITLOSS"])
        self.u_wire_inner, self.u_wire_outer = 13000, 20000
        self.speed_max = 2000.0
        self.motor_rbv = 0.0
        self.retract_works = True
        self.events = []
        self._temperature = temperature
        self._timeout = 1
        self._speed = 500.0

    @property
    def temperature(self):
        value = self._temperature
        return value() if callable(value) else value

    @property
    def timeout(self):
        return self._timeout

    @timeout.setter
    def timeout(self, value):
        assert isinstance(value, bool)
        self._timeout = value
        self.events.append(("timeout", value))

    @property
    def speed(self):
        return self._speed

    @speed.setter
    def speed(self, value):
        assert isinstance(value, int)
        self._speed = value
        self.events.append(("speed", value))

    @property
    def motor(self):
        return self.motor_rbv

    @motor.setter
    def motor(self, value):
        self.events.append(("motor", value))
        self.motor_rbv = float(value)

    def retract(self):
        self.events.append(("retract",))
        if self.retract_works:
            self.motor_rbv = 0.0


class FakeTPR:
    def __init__(self, mode="SC", lblms=("LBLM:HTR:167:A",), wires=("WS0H04", "WSDG01")):
        self.name = "TPR:HTR:MC01"
        self.mode = mode
        self.msgdly = ORIGINAL
        self.writes = []
        self.on_write = None
        self._lblms = list(lblms)
        self._wires = list(wires)

    @property
    def message_delay(self):
        return self.msgdly

    @message_delay.setter
    def message_delay(self, value):
        self.msgdly = float(value)
        self.writes.append(float(value))
        if self.on_write is not None:
            self.on_write(len(self.writes))

    @property
    def message_delay_readback(self):
        return round(self.msgdly / TICK_NS) * TICK_NS

    def crate_lblms(self):
        return list(self._lblms)

    def crate_wires(self):
        return list(self._wires)


class FakeLBLM:
    """FAST is a baseline plus a Gaussian in MSGDLY, only while the wire is in."""

    def __init__(self, wire, tpr, amplitude=50.0, width_ns=30.0, baseline=2.0):
        self.name = "LBLM01A"
        self.controls_information = SimpleNamespace(control_name="LBLM:HTR:167:A")
        self.gate_start, self.gate_width, self.ped_width = 195, 45, 68
        self.wire, self.tpr = wire, tpr
        self.amplitude, self.width_ns, self.baseline = amplitude, width_ns, baseline
        self.rearm_events = []
        self._auto_rearm = False
        self._reads = 0

    @property
    def fast(self):
        self._reads += 1
        noise = 0.05 * math.sin(self._reads)
        in_beam = abs(self.wire.motor_rbv - PARK) < 500
        x = (self.tpr.msgdly - PEAK) / self.width_ns
        pulse = self.amplitude * math.exp(-0.5 * x * x) if in_beam else 0.0
        return self.baseline + pulse + noise

    @property
    def auto_rearm(self):
        return self._auto_rearm

    @auto_rearm.setter
    def auto_rearm(self, value):
        self._auto_rearm = value
        self.rearm_events.append(value)


class LBLMTimingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with patch.object(WireScanSuite, "_build_view", return_value=MagicMock()):
            self.suite = WireScanSuite(wires=[], outdir=Path(self.tmp.name))
        self.suite.view = MagicMock()
        self.suite.registry = MagicMock()
        self.suite.show = False
        self.suite.save_plots = False

        self.wire = FakeWire()
        self.tpr = FakeTPR()
        self.lblm = FakeLBLM(self.wire, self.tpr)
        self.suite.devices["WS0H04"] = self.wire
        self.suite._lblm_device = MagicMock(return_value=self.lblm)
        self.suite._lblm_tpr = MagicMock(return_value=self.tpr)
        self.suite._lblm_initialize_wire = MagicMock()
        self.suite._lblm_confirm = MagicMock(side_effect=AssertionError("unexpected prompt"))

        clock = itertools.count(0.0, 1.0)  # each _now() call advances 1 s
        for name, value in (("_sleep", lambda _s: None), ("_now", lambda: next(clock))):
            patcher = patch.object(_lblm_timing, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_timing(self, **kwargs):
        options = dict(
            park_position=PARK,
            reads_per_step=3,
            read_interval_s=0.0,
            settle_s=0.0,
            apply=True,
        )
        options.update(kwargs)
        return self.suite.lblm_time_in("WS0H04", "LBLM01A", **options)

    def rendered_result(self):
        return self.suite.view.render_lblm_timing.call_args.args[0]

    def assert_restored(self, msgdly=ORIGINAL):
        self.assertEqual(self.tpr.msgdly, msgdly)
        self.assertEqual(self.wire.motor_rbv, 0.0)
        self.assertIs(self.wire.timeout, True)
        self.assertEqual(self.wire.speed, 500)
        self.assertEqual(self.lblm.rearm_events[-1], False)

    def test_finds_peak_within_a_tick_and_keeps_it(self):
        result = self.run_timing()

        self.assertTrue(result.found)
        self.assertTrue(result.applied)
        self.assertLessEqual(abs(result.best_msgdly_ns - PEAK), TICK_NS)
        self.assertEqual(result.final_msgdly_ns, result.best_msgdly_ns)
        self.assertEqual(self.tpr.msgdly, result.best_msgdly_ns)
        self.assertEqual(len(result.coarse.msgdly_ns), 121)
        self.assertIn(ORIGINAL, result.coarse.msgdly_ns)
        self.assertGreater(len(result.fine.msgdly_ns), 30)
        self.assertGreater(result.final_fast, result.baseline_mean + 40)
        self.assertEqual(result.crate_wires, ["WS0H04", "WSDG01"])
        self.assertEqual(result.gate_start, 195)
        self.assertIsNone(result.aborted)
        self.assert_restored(msgdly=result.best_msgdly_ns)

    def test_wire_is_parked_with_timeout_off_and_max_speed(self):
        self.run_timing()
        events = self.wire.events
        self.assertEqual(
            events[:3], [("timeout", False), ("speed", 2000), ("motor", PARK)]
        )
        # Timeout re-enabled right after the retract command, then speed restored.
        retract = events.index(("retract",))
        self.assertEqual(events[retract + 1], ("timeout", True))
        self.assertIn(("speed", 500), events[retract:])
        self.assertEqual(self.lblm.rearm_events, [True, False])
        self.suite._lblm_initialize_wire.assert_called_once_with(self.wire)

    def test_baseline_is_read_with_wire_out(self):
        result = self.run_timing()
        self.assertAlmostEqual(result.baseline_mean, 2.0, delta=0.1)

    def test_apply_false_restores_original(self):
        result = self.run_timing(apply=False)
        self.assertTrue(result.found)
        self.assertFalse(result.applied)
        self.assertEqual(result.final_msgdly_ns, ORIGINAL)
        self.assert_restored()

    def test_prompt_names_crate_wires_when_apply_is_none(self):
        self.suite._lblm_confirm = MagicMock(return_value=True)
        result = self.run_timing(apply=None)
        prompt = self.suite._lblm_confirm.call_args.args[0]
        self.assertIn("TPR:HTR:MC01", prompt)
        self.assertIn("WS0H04, WSDG01", prompt)
        self.assertTrue(result.applied)

    def test_no_signal_restores_and_skips_fine_pass(self):
        self.lblm.amplitude = 0.0
        result = self.run_timing(apply=None)  # a prompt would fail the test
        self.assertFalse(result.found)
        self.assertEqual(result.fine.msgdly_ns, [])
        self.assertFalse(result.applied)
        self.assert_restored()

    def test_temperature_limit_aborts_and_restores(self):
        reads = itertools.count()
        self.wire._temperature = lambda: 30.0 if next(reads) < 40 else 44.0
        with self.assertRaisesRegex(LBLMTimingAbort, "44.0 degC"):
            self.run_timing()
        result = self.rendered_result()
        self.assertIn("44.0 degC", result.aborted)
        self.assertFalse(result.applied)
        self.assert_restored()

    def test_unreadable_rtd_aborts_before_the_wire_moves(self):
        self.wire._temperature = -200.0
        with self.assertRaisesRegex(LBLMTimingAbort, "RTD reads"):
            self.run_timing()
        self.assertNotIn(("motor", PARK), self.wire.events)
        self.assertEqual(self.tpr.writes, [])
        self.assertEqual(self.lblm.rearm_events, [True, False])

    def test_bad_rtd_can_be_waived(self):
        self.wire._temperature = -200.0
        result = self.run_timing(require_rtd=False)
        self.assertTrue(result.found)
        self.assertEqual(set(result.coarse.temperature_c), {None})

    def test_wire_leaving_park_aborts_and_restores(self):
        def drop_wire(n_writes):
            if n_writes == 20:
                self.wire.motor_rbv = 0.0

        self.tpr.on_write = drop_wire
        with self.assertRaisesRegex(LBLMTimingAbort, "left its park position"):
            self.run_timing()
        self.assert_restored()

    def test_refuses_crate_that_does_not_host_the_lblm(self):
        self.tpr._lblms = ["LBLM:L1B:H282:A"]
        with self.assertRaisesRegex(ValueError, "Refusing"):
            self.run_timing()
        self.assertEqual(self.tpr.writes, [])
        self.assertEqual(self.wire.events, [])

    def test_refuses_nc_mode_before_touching_anything(self):
        self.tpr.mode = "NC"
        with self.assertRaisesRegex(LBLMTimingAbort, "NC"):
            self.run_timing()
        self.assertEqual(self.tpr.writes, [])
        self.assertEqual(self.wire.events, [])
        self.assertEqual(self.lblm.rearm_events, [])

    def test_park_position_from_tmitloss_u_fit(self):
        fit = SimpleNamespace(mean=15012.6, sigma=85.0)
        data = SimpleNamespace(fit_result={"u": SimpleNamespace(detectors={"TMITLOSS": fit})})
        self.suite.run_single = MagicMock()
        self.suite.latest_run = MagicMock(return_value=data)
        result = self.run_timing(park_position=None)
        self.suite.run_single.assert_called_once_with("WS0H04", scan_mode=None)
        self.assertEqual(result.park_position, 15013)
        self.assertEqual(result.tmitloss_sigma, 85.0)
        self.assertTrue(result.found)

    def test_missing_tmitloss_fit_aborts(self):
        data = SimpleNamespace(fit_result={"x": SimpleNamespace(detectors={})})
        self.suite.run_single = MagicMock()
        self.suite.latest_run = MagicMock(return_value=data)
        with self.assertRaisesRegex(LBLMTimingAbort, "no TMIT Loss fit"):
            self.run_timing(park_position=None)
        self.assertEqual(self.wire.events, [])

    def test_park_outside_u_range_aborts(self):
        with self.assertRaisesRegex(LBLMTimingAbort, "outside"):
            self.run_timing(park_position=25000)
        self.assertEqual(self.wire.events, [])

    def test_failed_retract_is_reported(self):
        self.wire.retract_works = False
        with self.assertRaisesRegex(LBLMTimingAbort, "cleanup failed.*retract"):
            self.run_timing()
        # The timeout is back on, so the wire still retracts by itself.
        self.assertIs(self.wire.timeout, True)
        self.assertEqual(self.tpr.msgdly, self.rendered_result().best_msgdly_ns)

    def test_record_is_saved_as_json(self):
        result = self.run_timing()
        files = list(Path(self.tmp.name).glob("LBLMTiming_LBLM01A_WS0H04_*.json"))
        self.assertEqual(len(files), 1)
        loaded = LBLMTimingResult.model_validate_json(files[0].read_text())
        self.assertEqual(loaded.best_msgdly_ns, result.best_msgdly_ns)
        self.assertEqual(json.loads(files[0].read_text())["tpr"], "TPR:HTR:MC01")

    def test_rejects_bad_parameters_before_touching_devices(self):
        for kwargs in (
            {"coarse_step_ns": 0},
            {"coarse_step_ns": 1.0},  # 6001 steps
            {"polarity": 0},
            {"reads_per_step": 0},
        ):
            with self.subTest(**kwargs), self.assertRaises(ValueError):
                self.run_timing(**kwargs)
        self.suite._lblm_device.assert_not_called()


class LBLMTimingHelpersTest(unittest.TestCase):
    def test_scan_values_symmetric_and_contains_center(self):
        values = scan_values(100.0, 10.0, 5.0)
        self.assertEqual(values, [90.0, 95.0, 100.0, 105.0, 110.0])
        self.assertEqual(scan_values(100.0, 0.0, 5.0), [100.0])

    def test_peak_snr(self):
        signal = [0.0, 0.1, -0.1, 0.0, 5.0, 0.05, -0.05]
        self.assertGreater(peak_snr(__import__("numpy").array(signal), 4), 20)

    def test_peak_snr_flat_background_uses_noise_floor(self):
        import numpy as np

        signal = np.array([0.0, 0.0, 0.0, 3.0, 0.0])
        self.assertAlmostEqual(peak_snr(signal, 3, noise_floor=0.5), 6.0)
        self.assertEqual(peak_snr(signal, 3), math.inf)
        self.assertEqual(peak_snr(np.zeros(5), 0), 0.0)

    def test_tpr_from_name_or_metadata(self):
        tpr = LBLMTimingMixin._lblm_tpr(None, SimpleNamespace(tpr=None, name="LBLM01A"), "TPR:HTR:MC01")
        self.assertIsInstance(tpr, TPR)
        self.assertEqual(tpr.name, "TPR:HTR:MC01")
        with self.assertRaisesRegex(ValueError, "pass tpr="):
            LBLMTimingMixin._lblm_tpr(None, SimpleNamespace(tpr=None, name="LBLM01A"), None)


class LBLMTimingViewTest(unittest.TestCase):
    def _result(self, **overrides):
        values = dict(
            wire="WS0H04", lblm="LBLM01A", lblm_pv="LBLM:HTR:167:A",
            tpr="TPR:HTR:MC01", started="2026-12-07T10:00:00", park_position=PARK,
            original_msgdly_ns=ORIGINAL, baseline_mean=2.0, baseline_std=0.05,
        )
        values.update(overrides)
        return LBLMTimingResult(**values)

    def test_renders_found_result(self):
        xs = scan_values(ORIGINAL, 3000.0, 50.0)
        fast = [2.0 + 50 * math.exp(-0.5 * ((x - PEAK) / 30) ** 2) for x in xs]
        coarse = MsgdlyPass(
            msgdly_ns=xs, msgdly_rbv_ns=xs, fast_mean=fast,
            fast_std=[0.1] * len(xs), temperature_c=[25.0] * len(xs),
        )
        result = self._result(
            coarse=coarse, fine=coarse, found=True, applied=True,
            best_msgdly_ns=112289.2, best_fast=52.0, snr=80.0,
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = WireScanView().render_lblm_timing(
                result, plotdir=Path(tmp), stamp="20261207_100000", show=False, save=True
            )
            self.assertTrue(path.exists())
            self.assertEqual(path.name, "LBLMTiming_LBLM01A_WS0H04_20261207_100000.png")

    def test_renders_aborted_result_without_data(self):
        result = self._result(aborted="LBLMTimingAbort: WS0H04 RTD at 44.0 degC")
        title = WireScanView._lblm_timing_title(result)
        self.assertIn("Stopped", title)
        path = WireScanView().render_lblm_timing(
            result, plotdir=None, stamp="x", show=False, save=False
        )
        self.assertIsNone(path)


if __name__ == "__main__":
    unittest.main()
