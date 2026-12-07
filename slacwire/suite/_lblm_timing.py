"""LBLM timing-in: park a wire in the beam, then scan the LBLM crate's MSGDLY.

``WireScanSuite.lblm_time_in(wire, lblm)`` times one LBLM with one wire:

1. Scan the wire and take the TMIT Loss U-plane mean: the beam interception
   point, in stage µm. Passing ``park_position`` skips the scan.
2. Enable the LBLM's acquisition (Enable Scan, ``AutoRearm``) and read FAST
   with the wire out: the baseline.
3. Initialize the wire, disable its motion timeout and park it at the
   interception point, where it makes a steady loss.
4. Scan the message delay (``MSGDLY``) of the LBLM crate's TPR around its
   current value, reading FAST at each step: a coarse pass, then a fine pass
   around the coarse peak.
5. Keep the peak ``MSGDLY`` (after confirmation) or restore the original.
6. Always, even after an error or Ctrl-C: retract the wire, re-enable its
   timeout, and restore ``MSGDLY`` (unless kept), the motor speed and
   ``AutoRearm``.

The procedure aborts, and the wire retracts, if the wire's RTD reaches
``temp_limit_c`` (44 °C) or cannot be read, or if the wire leaves its park
position.

``MSGDLY`` shifts every trigger of the crate. It is only written when the
crate's slot map lists the LBLM. Wires in the same crate are logged and named
in the confirmation prompt, because their triggers move too.
"""

from __future__ import annotations

import logging
import math
import time
from datetime import datetime
from typing import Callable

import numpy as np
from pydantic import BaseModel, Field

logger = logging.getLogger("wire_scan_logger")

TEMP_LIMIT_C = 44.0
# An RTD reading below this is a broken sensor (WSBP2's RTD reads -200 degC).
_RTD_MIN_VALID_C = -50.0
_MOVE_TIMEOUT_S = 60.0
_RETRACT_TIMEOUT_S = 60.0
# Stage distance below the park position at which the retracted wire is out.
_RETRACT_CLEARANCE_UM = 3000.0
# Largest number of MSGDLY steps in one pass, to catch a mistyped step size.
_MAX_POINTS_PER_PASS = 1000
_POLL_S = 0.1

# Indirection so tests run without waiting.
_sleep = time.sleep
_now = time.monotonic


class LBLMTimingAbort(RuntimeError):
    """A safety limit or failed check stopped LBLM timing."""


class MsgdlyPass(BaseModel):
    """FAST signal against MSGDLY for one pass of the scan."""

    msgdly_ns: list[float] = Field(default_factory=list)
    msgdly_rbv_ns: list[float | None] = Field(default_factory=list)
    fast_mean: list[float] = Field(default_factory=list)
    fast_std: list[float] = Field(default_factory=list)
    temperature_c: list[float | None] = Field(default_factory=list)


class LBLMTimingResult(BaseModel):
    """Record of one ``lblm_time_in`` run."""

    wire: str
    lblm: str
    lblm_pv: str
    tpr: str
    crate_wires: list[str] = Field(default_factory=list)
    started: datetime
    finished: datetime | None = None
    park_position: int | None = None
    tmitloss_mean: float | None = None
    tmitloss_sigma: float | None = None
    gate_start_rbv: float | None = None
    gate_width_rbv: float | None = None
    ped_width_rbv: float | None = None
    original_msgdly_ns: float | None = None
    baseline_mean: float | None = None
    baseline_std: float | None = None
    coarse: MsgdlyPass = Field(default_factory=MsgdlyPass)
    fine: MsgdlyPass = Field(default_factory=MsgdlyPass)
    best_msgdly_ns: float | None = None
    best_fast: float | None = None
    snr: float | None = None
    peak_at_edge: bool = False
    found: bool = False
    applied: bool = False
    final_msgdly_ns: float | None = None
    final_fast: float | None = None
    aborted: str | None = None
    cleanup_errors: list[str] = Field(default_factory=list)


def scan_values(center: float, half_range: float, step: float) -> list[float]:
    """Values from ``center - half_range`` to ``center + half_range`` in ``step``.

    The grid is symmetric and always contains ``center``.
    """
    if not step > 0 or not half_range >= 0:
        raise ValueError(f"Need step > 0 and half_range >= 0, got {step}, {half_range}")
    n = int(math.floor(half_range / step + 1e-9))
    return [round(center + k * step, 3) for k in range(-n, n + 1)]


def find_peak(fast_mean, baseline: float, polarity: int = 1) -> tuple[int, np.ndarray]:
    """Index of the largest signal, and the signal: polarity * (FAST - baseline)."""
    signal = polarity * (np.asarray(fast_mean, dtype=float) - baseline)
    return int(np.nanargmax(signal)), signal


def peak_snr(signal: np.ndarray, index: int, noise_floor: float = 0.0) -> float:
    """How far the peak stands above the scan's background, in noise units.

    The background is the median of the scan and the noise its scaled median
    absolute deviation, so the few points on the pulse do not count. When the
    background is flat, ``noise_floor`` (the baseline's spread) is used.
    """
    background = float(np.nanmedian(signal))
    mad = float(np.nanmedian(np.abs(signal - background))) * 1.4826
    noise = mad if mad > 0 else noise_floor
    excess = float(signal[index]) - background
    if noise > 0:
        return excess / noise
    return math.inf if excess > 0 else 0.0


class LBLMTimingMixin:
    """Time in an LBLM by scanning its crate's MSGDLY with a parked wire."""

    def lblm_time_in(
        self,
        wire: str,
        lblm: str,
        *,
        tpr: str | None = None,
        park_position: int | None = None,
        scan_mode: str | None = None,
        scan_range_ns: float = 3000.0,
        coarse_step_ns: float = 50.0,
        fine_range_ns: float = 100.0,
        fine_step_ns: float | None = None,
        reads_per_step: int = 10,
        read_interval_s: float = 0.2,
        settle_s: float = 0.5,
        temp_limit_c: float = TEMP_LIMIT_C,
        require_rtd: bool = True,
        park_tolerance_um: float = 100.0,
        min_snr: float = 5.0,
        polarity: int = 1,
        enable_scan: bool = True,
        check_crate: bool = True,
        apply: bool | None = None,
    ) -> LBLMTimingResult:
        """Park ``wire`` in the beam and find the ``MSGDLY`` that maximizes FAST.

        Args:
            wire: Wire name, e.g. "WS0H04".
            lblm: LBLM name in slac-db, e.g. "LBLM01A".
            tpr: The LBLM crate's TPR, e.g. "TPR:HTR:MC01". Defaults to the
                LBLM's ``tpr`` metadata.
            park_position: Stage position (µm) to park at. If None, the wire is
                scanned and parked at the TMIT Loss U-plane mean.
            scan_mode: Scan mode for that wire scan ("otf" or "step").
            scan_range_ns: Half-width of the coarse pass around the current
                MSGDLY.
            coarse_step_ns: Coarse step. Keep it below the gate width plus the
                pulse width (about 100 ns) so the pulse cannot fall between
                steps.
            fine_range_ns: Half-width of the fine pass around the coarse peak.
            fine_step_ns: Fine step; defaults to one timing tick (5.385 ns).
            reads_per_step: FAST reads averaged at each step.
            read_interval_s: Time between FAST reads.
            settle_s: Wait after each MSGDLY write before reading.
            temp_limit_c: Abort and retract at this RTD temperature.
            require_rtd: If True, an unreadable or broken RTD aborts. Set False
                only for a wire with a known-bad RTD.
            park_tolerance_um: Allowed distance from the park position.
            min_snr: Peak-to-background ratio needed to call it a signal.
            polarity: +1 if the loss raises FAST, -1 if it lowers it.
            enable_scan: Turn on Enable Scan (AutoRearm) for the procedure.
            check_crate: Refuse to write MSGDLY unless the crate's slot map
                lists the LBLM.
            apply: True keeps the peak MSGDLY, False restores the original,
                None asks.

        Returns:
            LBLMTimingResult, also saved as JSON in ``outdir``.

        Raises:
            LBLMTimingAbort: A safety limit or check stopped the procedure. The
                wire is retracted and the settings restored first.
        """
        from slac_devices.tpr import TICK_NS

        fine_step_ns = TICK_NS if fine_step_ns is None else fine_step_ns
        self._lblm_check_parameters(
            scan_range_ns, coarse_step_ns, fine_range_ns, fine_step_ns,
            reads_per_step, read_interval_s, settle_s, park_tolerance_um,
            min_snr, polarity,
        )

        wire_name, _ = self._resolve_wire_and_area(wire)
        wire_dev = self._get_device(wire_name)
        lblm_dev = self._lblm_device(lblm)
        tpr_dev = self._lblm_tpr(lblm_dev, tpr)
        lblm_pv = lblm_dev.controls_information.control_name
        crate_wires = self._lblm_check_crate(tpr_dev, lblm_pv, check_crate)
        self._lblm_warn_if_not_detector(wire_dev, lblm)

        stamp = self._stamp()
        result = LBLMTimingResult(
            wire=wire_name,
            lblm=lblm,
            lblm_pv=lblm_pv,
            tpr=tpr_dev.name,
            crate_wires=crate_wires,
            started=datetime.now(),
        )
        state = {
            "moved": False,
            "msgdly_changed": False,
            "applied": False,
            "timeout": None,
            "speed": None,
            "rearm": None,
        }
        error = None
        try:
            # 1. Where to park.
            if park_position is None:
                park, mean, sigma = self._lblm_park_from_scan(wire_name, scan_mode)
                result.tmitloss_mean, result.tmitloss_sigma = mean, sigma
            else:
                park = int(park_position)
            self._lblm_check_in_u_range(wire_dev, park)
            result.park_position = park

            mode = tpr_dev.mode
            if mode == "NC":
                raise LBLMTimingAbort(
                    f"{tpr_dev.name} is in NC (LCLS-I) mode; MSGDLY, the LCLS-II "
                    "frame delay, does not apply."
                )
            original = tpr_dev.message_delay
            if original is None:
                raise LBLMTimingAbort(f"Cannot read {tpr_dev.name} MSGDLY.")
            result.original_msgdly_ns = float(original)
            result.final_msgdly_ns = float(original)
            result.gate_start_rbv = lblm_dev.gate_start_rbv
            result.gate_width_rbv = lblm_dev.gate_width_rbv
            result.ped_width_rbv = lblm_dev.ped_width_rbv
            logger.info(
                "Timing %s (%s) with %s parked at %d um; %s MSGDLY %.1f ns.",
                lblm, lblm_pv, wire_name, park, tpr_dev.name, original,
            )

            # 2. Enable Scan, then the wire-out baseline.
            if enable_scan:
                rearm = lblm_dev.auto_rearm
                if rearm is None:
                    raise LBLMTimingAbort(f"Cannot read {lblm} Enable Scan (AutoRearm).")
                if not rearm:
                    state["rearm"] = rearm
                    lblm_dev.auto_rearm = True
            result.baseline_mean, result.baseline_std, _ = self._lblm_read_fast(
                lblm_dev, reads_per_step, read_interval_s, check=None
            )

            # 3. Initialize the wire and park it in the beam.
            def check_moving():
                return self._lblm_check_wire(
                    wire_dev, park, None, temp_limit_c, require_rtd
                )

            def check_parked():
                return self._lblm_check_wire(
                    wire_dev, park, park_tolerance_um, temp_limit_c, require_rtd
                )

            check_moving()
            self._lblm_initialize_wire(wire_dev)
            timeout_enabled = wire_dev.timeout
            if timeout_enabled is None:
                raise LBLMTimingAbort(f"Cannot read the {wire_name} motion timeout.")
            state["timeout"] = timeout_enabled
            wire_dev.timeout = False
            speed, speed_max = wire_dev.speed, wire_dev.speed_max
            if speed is not None and speed_max is not None:
                state["speed"] = speed
                wire_dev.speed = int(speed_max)
            state["moved"] = True
            wire_dev.motor = park
            self._lblm_wait_until(
                lambda: abs(wire_dev.motor_rbv - park) <= park_tolerance_um,
                _MOVE_TIMEOUT_S,
                f"{wire_name} to reach {park} um",
                check=check_moving,
            )

            # 4. Coarse pass, then a fine pass if the coarse pass found the pulse.
            coarse = scan_values(original, scan_range_ns, coarse_step_ns)
            state["msgdly_changed"] = True
            result.coarse = self._lblm_scan_pass(
                tpr_dev, lblm_dev, coarse, settle_s, reads_per_step,
                read_interval_s, check_parked, "coarse",
            )
            index, signal = find_peak(result.coarse.fast_mean, result.baseline_mean, polarity)
            result.snr = peak_snr(signal, index, result.baseline_std)
            result.found = result.snr >= min_snr
            result.peak_at_edge = index in (0, len(coarse) - 1)
            best_pass = result.coarse
            if result.found:
                if result.peak_at_edge:
                    logger.warning(
                        "%s peak is at the edge of the coarse range; widen "
                        "scan_range_ns to bracket it.", lblm,
                    )
                fine = scan_values(result.coarse.msgdly_ns[index], fine_range_ns, fine_step_ns)
                result.fine = self._lblm_scan_pass(
                    tpr_dev, lblm_dev, fine, settle_s, reads_per_step,
                    read_interval_s, check_parked, "fine",
                )
                index, _ = find_peak(result.fine.fast_mean, result.baseline_mean, polarity)
                best_pass = result.fine
            result.best_msgdly_ns = best_pass.msgdly_ns[index]
            result.best_fast = best_pass.fast_mean[index]

            # 5. Keep the peak, or restore the original (in cleanup).
            if not result.found:
                logger.warning(
                    "No %s signal: SNR %.1f < %.1f over MSGDLY %.0f +/- %.0f ns. "
                    "Check TMIT Loss saw the loss; the LBLM may be off or the "
                    "pulse outside the range. Restoring MSGDLY.",
                    lblm, result.snr, min_snr, original, scan_range_ns,
                )
            elif self._lblm_should_apply(apply, result, tpr_dev):
                tpr_dev.message_delay = result.best_msgdly_ns
                state["applied"] = True
                result.applied = True
                result.final_msgdly_ns = result.best_msgdly_ns
                self._lblm_wait(settle_s, check_parked)
                result.final_fast, _, _ = self._lblm_read_fast(
                    lblm_dev, reads_per_step, read_interval_s, check_parked
                )
                logger.info(
                    "%s MSGDLY set to %.1f ns (was %.1f); FAST %.4g, baseline %.4g.",
                    tpr_dev.name, result.best_msgdly_ns, original,
                    result.final_fast, result.baseline_mean,
                )
        except BaseException as exc:  # includes Ctrl-C: cleanup still runs
            error = exc
            result.aborted = f"{type(exc).__name__}: {exc}"
            logger.error("LBLM timing of %s stopped: %s", lblm, result.aborted)
        finally:
            result.cleanup_errors = self._lblm_cleanup(
                wire_dev, lblm_dev, tpr_dev, result, state
            )
            result.finished = datetime.now()

        self._lblm_save(result, stamp)
        if error is not None:
            raise error
        if result.cleanup_errors:
            raise LBLMTimingAbort(
                "LBLM timing finished but cleanup failed: "
                + "; ".join(result.cleanup_errors)
            )
        return result

    # ------------------------------------------------------------------
    # Devices and checks
    # ------------------------------------------------------------------

    def _lblm_device(self, name: str):
        """Create the LBLM device from its slac-db name."""
        from slac_devices.reader import create_device

        device = create_device(name)
        if device is None or not hasattr(device, "fast"):
            raise ValueError(f"{name!r} is not an LBLM in slac-db.")
        return device

    def _lblm_tpr(self, lblm_dev, tpr: str | None):
        """The TPR to scan: the given name, else the LBLM's tpr metadata."""
        from slac_devices.tpr import TPR

        if tpr is not None:
            return TPR.from_name(tpr)
        if lblm_dev.tpr is None:
            raise ValueError(
                f"slac-db has no TPR for {lblm_dev.name}; pass tpr='TPR:<crate>'."
            )
        return lblm_dev.tpr

    @staticmethod
    def _lblm_check_crate(tpr_dev, lblm_pv: str, check_crate: bool) -> list[str]:
        """Check the TPR's crate hosts the LBLM; return the crate's wires."""
        if check_crate:
            lblms = tpr_dev.crate_lblms()
            if lblm_pv not in lblms:
                raise ValueError(
                    f"The {tpr_dev.name} slot map lists {lblms or 'no LBLMs'}, not "
                    f"{lblm_pv}. Refusing to move this crate's MSGDLY "
                    "(check_crate=False overrides)."
                )
        wires = tpr_dev.crate_wires()
        if wires:
            logger.warning(
                "%s MSGDLY also times wires %s.", tpr_dev.name, ", ".join(wires)
            )
        return wires

    @staticmethod
    def _lblm_warn_if_not_detector(wire_dev, lblm: str) -> None:
        detectors = wire_dev.metadata.detectors
        if isinstance(detectors, dict):
            detectors = [d for names in detectors.values() for d in names]
        if lblm not in detectors:
            logger.warning(
                "%s is not a detector of %s in slac-db.", lblm, wire_dev.name
            )

    def _lblm_park_from_scan(self, wire: str, scan_mode: str | None):
        """Scan the wire; return (park position, TMIT Loss U mean, sigma)."""
        self.run_single(wire, scan_mode=scan_mode)
        data = self.latest_run(wire)
        fit_result = getattr(data, "fit_result", None) or {}
        u_fit = fit_result.get("u")
        fit = None if u_fit is None else u_fit.detectors.get("TMITLOSS")
        if fit is None:
            raise LBLMTimingAbort(
                f"The {wire} scan has no TMIT Loss fit in the U plane. Is U "
                "enabled and TMIT Loss configured for this wire?"
            )
        mean, sigma = float(fit.mean), float(fit.sigma)
        if not (math.isfinite(mean) and math.isfinite(sigma)):
            raise LBLMTimingAbort(f"The {wire} TMIT Loss U fit failed.")
        logger.info(
            "%s TMIT Loss U mean %.0f um, sigma %.0f um.", wire, mean, sigma
        )
        return int(round(mean)), mean, sigma

    @staticmethod
    def _lblm_check_in_u_range(wire_dev, park: int) -> None:
        low, high = sorted((wire_dev.u_wire_inner, wire_dev.u_wire_outer))
        if not low <= park <= high:
            raise LBLMTimingAbort(
                f"Park position {park} um is outside the {wire_dev.name} U range "
                f"[{low}, {high}] um."
            )

    def _lblm_initialize_wire(self, wire_dev) -> None:
        from slac_measurements.wires.motion.step import initialize_step_with_retry

        initialize_step_with_retry(wire_dev, logger=logger)

    @staticmethod
    def _lblm_check_wire(
        wire_dev,
        park: int,
        tolerance_um: float | None,
        temp_limit_c: float,
        require_rtd: bool,
    ) -> float | None:
        """Raise LBLMTimingAbort on a hot or unreadable RTD, or a moved wire."""
        temp = wire_dev.temperature
        rtd_ok = temp is not None and math.isfinite(temp) and temp >= _RTD_MIN_VALID_C
        if not rtd_ok:
            if require_rtd:
                raise LBLMTimingAbort(
                    f"{wire_dev.name} RTD reads {temp!r}; the wire cannot be protected."
                )
            temp = None
        elif temp >= temp_limit_c:
            raise LBLMTimingAbort(
                f"{wire_dev.name} RTD at {temp:.1f} degC, limit {temp_limit_c:.1f} degC."
            )
        if tolerance_um is not None:
            rbv = wire_dev.motor_rbv
            if rbv is None or abs(rbv - park) > tolerance_um:
                raise LBLMTimingAbort(
                    f"{wire_dev.name} left its park position: {rbv} um, parked at "
                    f"{park} um."
                )
        return None if temp is None else float(temp)

    @staticmethod
    def _lblm_check_parameters(
        scan_range_ns, coarse_step_ns, fine_range_ns, fine_step_ns,
        reads_per_step, read_interval_s, settle_s, park_tolerance_um,
        min_snr, polarity,
    ) -> None:
        if not (coarse_step_ns > 0 and fine_step_ns > 0):
            raise ValueError("Step sizes must be > 0 ns.")
        if not (scan_range_ns >= 0 and fine_range_ns >= 0):
            raise ValueError("Scan ranges must be >= 0 ns.")
        for label, half, step in (
            ("coarse", scan_range_ns, coarse_step_ns),
            ("fine", fine_range_ns, fine_step_ns),
        ):
            points = 2 * int(half / step) + 1
            if points > _MAX_POINTS_PER_PASS:
                raise ValueError(
                    f"The {label} pass would have {points} steps "
                    f"(max {_MAX_POINTS_PER_PASS}); check the range and step."
                )
        if not (isinstance(reads_per_step, int) and reads_per_step >= 1):
            raise ValueError("reads_per_step must be an integer >= 1.")
        if read_interval_s < 0 or settle_s < 0:
            raise ValueError("Wait times must be >= 0 s.")
        if not park_tolerance_um > 0 or not min_snr > 0:
            raise ValueError("park_tolerance_um and min_snr must be > 0.")
        if polarity not in (1, -1):
            raise ValueError("polarity must be +1 or -1.")

    # ------------------------------------------------------------------
    # Reading, scanning and waiting
    # ------------------------------------------------------------------

    @staticmethod
    def _lblm_read_fast(
        lblm_dev, reads: int, interval_s: float, check: Callable | None
    ) -> tuple[float, float, float | None]:
        """Average ``reads`` FAST values; return (mean, std, last temperature)."""
        values, temp = [], None
        for i in range(reads):
            if check is not None:
                temp = check()
            value = lblm_dev.fast
            if value is not None and math.isfinite(value):
                values.append(float(value))
            if i < reads - 1:
                _sleep(interval_s)
        if not values:
            raise LBLMTimingAbort(f"{lblm_dev.name} FAST did not read.")
        return float(np.mean(values)), float(np.std(values)), temp

    def _lblm_scan_pass(
        self, tpr_dev, lblm_dev, values, settle_s, reads, interval_s, check, label
    ) -> MsgdlyPass:
        """Step MSGDLY through ``values``, reading FAST at each step."""
        scan = MsgdlyPass()
        logger.info(
            "%s pass: %d steps, MSGDLY %.1f to %.1f ns.",
            label, len(values), values[0], values[-1],
        )
        for k, value in enumerate(values):
            tpr_dev.message_delay = value
            self._lblm_wait(settle_s, check)
            mean, std, temp = self._lblm_read_fast(lblm_dev, reads, interval_s, check)
            scan.msgdly_ns.append(value)
            scan.msgdly_rbv_ns.append(tpr_dev.message_delay_readback)
            scan.fast_mean.append(mean)
            scan.fast_std.append(std)
            scan.temperature_c.append(temp)
            if k % 10 == 0 or k == len(values) - 1:
                logger.info(
                    "%s %d/%d: MSGDLY %.1f ns, FAST %.4g, RTD %s degC.",
                    label, k + 1, len(values), value, mean,
                    "?" if temp is None else f"{temp:.1f}",
                )
        return scan

    @staticmethod
    def _lblm_wait(seconds: float, check: Callable | None) -> None:
        """Wait ``seconds``, running ``check`` at least every 0.1 s."""
        end = _now() + seconds
        while True:
            if check is not None:
                check()
            remaining = end - _now()
            if remaining <= 0:
                return
            _sleep(min(_POLL_S, remaining))

    @staticmethod
    def _lblm_wait_until(
        condition: Callable[[], bool],
        timeout_s: float,
        what: str,
        check: Callable | None = None,
    ) -> None:
        """Wait for ``condition``, running ``check`` while waiting."""
        deadline = _now() + timeout_s
        while not condition():
            if check is not None:
                check()
            if _now() > deadline:
                raise LBLMTimingAbort(f"Timed out after {timeout_s:.0f} s waiting for {what}.")
            _sleep(_POLL_S)

    # ------------------------------------------------------------------
    # Apply, clean up, save
    # ------------------------------------------------------------------

    def _lblm_should_apply(self, apply: bool | None, result, tpr_dev) -> bool:
        if apply is not None:
            return apply
        also = (
            f" {tpr_dev.name} also times {', '.join(result.crate_wires)}."
            if result.crate_wires
            else ""
        )
        prompt = (
            f"Set {tpr_dev.name} MSGDLY to {result.best_msgdly_ns:.1f} ns (was "
            f"{result.original_msgdly_ns:.1f})? FAST {result.best_fast:.4g} vs "
            f"baseline {result.baseline_mean:.4g}, SNR {result.snr:.1f}.{also} [y/N] "
        )
        return self._lblm_confirm(prompt)

    @staticmethod
    def _lblm_confirm(prompt: str) -> bool:
        return input(prompt).strip().lower() in ("y", "yes")

    def _lblm_cleanup(self, wire_dev, lblm_dev, tpr_dev, result, state) -> list[str]:
        """Retract the wire and restore every setting changed. Never raises."""
        errors: list[str] = []

        def attempt(what: str, action: Callable[[], None]) -> bool:
            try:
                action()
                return True
            except Exception as exc:  # keep going: the other restores still matter
                logger.error("LBLM timing cleanup: %s failed: %s", what, exc)
                errors.append(f"{what}: {exc}")
                return False

        park = result.park_position
        if state["moved"]:
            attempt("retract wire", wire_dev.retract)
        # Re-enable the timeout before waiting, so the wire still retracts by
        # itself if the retract command did not take.
        if state["timeout"] is not None:
            attempt(
                "restore motion timeout",
                lambda: setattr(wire_dev, "timeout", bool(state["timeout"])),
            )
        if state["moved"]:
            if attempt(
                "confirm wire is out",
                lambda: self._lblm_wait_until(
                    lambda: wire_dev.motor_rbv <= park - _RETRACT_CLEARANCE_UM,
                    _RETRACT_TIMEOUT_S,
                    f"{wire_dev.name} to retract",
                ),
            ):
                logger.info("%s retracted to %s um.", wire_dev.name, wire_dev.motor_rbv)
        if state["msgdly_changed"] and not state["applied"]:
            if attempt(
                "restore MSGDLY",
                lambda: setattr(tpr_dev, "message_delay", result.original_msgdly_ns),
            ):
                result.final_msgdly_ns = result.original_msgdly_ns
                logger.info(
                    "%s MSGDLY restored to %.1f ns.",
                    tpr_dev.name, result.original_msgdly_ns,
                )
        if state["speed"] is not None:
            attempt(
                "restore motor speed",
                lambda: setattr(wire_dev, "speed", int(round(state["speed"]))),
            )
        if state["rearm"] is not None:
            attempt(
                "restore Enable Scan (AutoRearm)",
                lambda: setattr(lblm_dev, "auto_rearm", bool(state["rearm"])),
            )
        return errors

    def _lblm_save(self, result: LBLMTimingResult, stamp: str) -> None:
        """Save the result as JSON and plot it. Failures are logged, not raised."""
        if self.save:
            path = self.outdir / f"LBLMTiming_{result.lblm}_{result.wire}_{stamp}.json"
            try:
                path.write_text(result.model_dump_json(indent=2))
                logger.info("Saved LBLM timing record to %s", path)
            except OSError as exc:
                logger.error("Could not save LBLM timing record: %s", exc)
        try:
            self.view.render_lblm_timing(
                result,
                plotdir=self.plotdir,
                stamp=stamp,
                show=self.show,
                save=self.save_plots,
            )
        except Exception as exc:
            logger.error("LBLM timing plot failed: %s", exc)
