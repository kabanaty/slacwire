# TMIT Loss sets from the 2026-12-03 surveys

Source: `Documents/Wire Scan/TMIT Surveys`, 10 surveys, all on CU_HXR. Each set must be
valid on CU_HXR and CU_SXR.

Each set only has to serve the area's scannable wires. Slow wires (WS01 and WS04 in DL1)
are left out.

Run: `python tmitloss_selection/select_tmitloss_bpms.py "<dir>"/TMITSurvey_*.h5` (from the slacwire repo root). The full output is in
`all_surveys.txt`.

## Surveys

| Survey | Area | Result |
|---|---|---|
| WS02 13:51 | DL1 | used |
| WS03 14:14, 14:15, 14:16 | DL1 | used (14:16 has a transient BPM8/BPM9 jitter; see DL1) |
| WS11 13:15 | BC1 | **rejected**: wire never reached a scan range (beam lost; aborted scan) |
| WS11 13:16 | BC1 | used |
| WS12 13:17 | BC1 | used |
| WS13 13:18 | BC1 | **rejected**: beam missing on 43% of pulses |
| WS13 14:05 | BC1 | used |
| WS27644 13:36, WS28144 11:29, WS28444 13:37, WS28744 13:39 | L3 | used |

## Area sets (BPMs selected in every usable survey of the area)

### DL1 (from WS02 and three WS03 scans; the set serves WS02 and WS03)

WS01 and WS04 are slow wires, so the set does not need to serve them.

- **Upstream:** BPM9
- **Downstream:** BPM21201, BPMS11
- **Results:**

  | Scan | Noise | SNR | Capture |
  |---|---|---|---|
  | WS02 13:51 | 0.080% | 155 | 84.6% |
  | WS03 14:14 | 0.079% | 90 | 75.6% |
  | WS03 14:15 | 0.077% | 92 | 72.6% |
  | WS03 14:16 | 0.080% | 88 | 74.3% |

**Partial capture, by decision.** Beam size is the goal, so a constant capture fraction is
fine: it scales the profile without changing its shape. Full capture would need BPMs past
CE11 and the LI29 collimators. That adds CE11's ~0.46% charge jitter, which cuts SNR from
244 to 33 on WS02.

**Why upstream is BPM9 alone.** In the WS03 14:16 scan, BPM2–BPM8 jittered as a group
against BPM9 and everything after it.

| Pair | Ratio noise, 14:16 scan | Ratio noise, other scans |
|---|---|---|
| BPM8/BPM9 | 0.29% | ~0.11% |
| BPM6/BPM8 | 0.10% (normal) | — |
| BPM9/BPM10 | 0.11% (normal) | — |

- There were no outlier pulses: the noise is sustained through the scan.
- The orbit at BPM9 and BPM10 is identical in all four scans to within 0.002 mm.
- The only elements between BPM8 and BPM9 are the XC07/YC07 correctors.
- The cause is unknown. It could be something physical between BPM8 and BPM9, or a
  readout or timing problem common to the BPM2–BPM8 group.

It appeared in one of three consecutive WS03 scans (14:14, 14:15, 14:16). So BPM9-only is
the robust choice:

| Upstream | Noise, normal scans | Noise, 14:16 scan |
|---|---|---|
| BPM2–BPM9 (6 BPMs) | 0.050–0.058% (SNR 125–244) | 0.233% (SNR ~30) |
| BPM9 only | 0.077–0.080% (SNR 88–155) | 0.080% (SNR 88) |

BPM9 is a single point of failure for DL1 TMIT loss. BPMM12 plays the same role for BC1.

### BC1 (from WS11, WS12 and WS13)

- **Upstream:** BPMM12 only. It is the only BPM between CE11 and WS11, so it is a
  single point of failure.
- **Downstream:** BPM29701, BPM29801, BPM29901, BPM30201–BPM30801.
- **Results:**

  | Wire | Noise | SNR | Capture |
  |---|---|---|---|
  | WS11 | 0.092% | 208 | 100% |
  | WS12 | 0.095% | 134 | 99.9% |
  | WS13 | 0.087% | 162 | 100% |

- **Noise source:** almost all of the noise is BPMM12's resolution.
- **Why downstream is so far away:** WS12's scattered beam is only about 79% lost
  through L2, BC2 and L3, and the remainder goes at the LI29 collimators.
- **TMIT loss outperforms the default detector, PMT2114, on every BC1 wire.**

  | Wire | PMT2114 SNR | TMIT loss SNR |
  |---|---|---|
  | WS11 | 20 | 210 |
  | WS12 | 31 | 134 |
  | WS13 | 6 | 164 |

  PMT2114 sees WS13's loss weakly: it peaks at 350–390 counts, against 800–1850 for the
  other wires. That is why WS13's TMIT loss correlates with PMT2114 at only r = 0.745.
  The weakness is in the PMT, not the TMIT loss.
- **BC1 has no TMITLOSS detector configured today.**

### L3 (from all four wires)

- **Upstream:** BPM26501, BPM26601, BPM26701, BPM26801, BPM26901, BPM27201, BPM27301,
  BPM27401, BPM27501, BPM27601
- **Downstream:** BPM30201, BPM30301, BPM30401, BPM30501, BPM30601, BPM30701, BPM30801
- **Results:**

  | Wire | Noise (new) | SNR (new) | Noise (configured) |
  |---|---|---|---|
  | WS27644 | 0.025% | 793 | 0.036% |
  | WS28144 | 0.027% | 539 | 0.039% |
  | WS28444 | 0.025% | 531 | 0.035% |
  | WS28744 | 0.024% | 608 | 0.035% |

- **Contains the configured set.** The configured L3 set (BPM27301–27601 /
  BPM30501–30801) is a subset of this one.

**Where the loss happens depends on the wire.** Capture at selected L3 BPMs:

| Wire | BPM29201 | BPM29601 | BPM29801 | BPM30201 |
|---|---|---|---|---|
| WS27644 | 66% | 94% | 98.3% | 99.7% |
| WS28144 | 98% | 99.8% | 99.9% | 99.9% |
| WS28744 | 64% | 98% | 99.8% | 100% |

So an area-wide L3 set must start at BPM30201, after C29956/C30146. That is why the
algorithm takes the most downstream plateau BPMs.

## Beam sizes with the new sets

**How these were computed**
- TMIT loss was recomputed from each survey using the sets now in the database.
- Beam size comes from a Gaussian fit with `WireMeasurementAnalysis`, with no jitter
  correction and no charge normalization.
- The plots are in `beam_size_plots/`, made with the app's `WireScanView.render_multi`.

| Scan | Plane | TMIT loss σ (µm) | Default PMT σ (µm) | Ratio |
|---|---|---|---|---|
| DL1 WS02 13:51 | x / y / u | 58.8 / 68.9 / 69.4 | 68.3 / 81.9 / 78.0 (PMTINJ03) | 0.86 / 0.84 / 0.89 |
| DL1 WS03 14:14 | x / y / u | 148.8 / 127.3 / 118.1 | 168.6 / 142.2 / 121.9 | 0.88 / 0.90 / 0.97 |
| DL1 WS03 14:15 | x / y / u | 155.2 / 123.9 / 117.2 | 174.3 / 138.2 / 126.7 | 0.89 / 0.90 / 0.93 |
| DL1 WS03 14:16 | x / y / u | 152.1 / 124.3 / 113.7 | 166.3 / 142.4 / 122.0 | 0.92 / 0.87 / 0.93 |
| BC1 WS11 13:16 | x / y / u | 71.7 / 73.0 / 61.6 | 69.6 / 77.3 / 64.2 (PMT2114) | 1.03 / 0.94 / 0.96 |
| BC1 WS12 13:17 | x / y / u | 33.2 / 83.1 / 64.7 | 32.3 / 83.2 / 63.6 | 1.03 / 1.00 / 1.02 |
| BC1 WS13 14:05 | x / y / u | 110.7 / 112.2 / 89.6 | 117.8 / 116.5 / 78.9 | 0.94 / 0.96 / 1.14 |

Fit errors are ±1–4 µm for TMIT loss. For the PMTs they are ±1.4–3.9 µm, except WS13's
PMT2114 at ±6 µm, which has a weak signal there.

**BC1: TMIT loss and PMT2114 agree within errors.** PMT2114's response is linear against
TMIT loss: its ratio to TMIT loss is 0.95–1.06 across signal levels.

**DL1: TMIT loss is 3–16% smaller than PMTINJ03 on every plane.**
- PMTINJ03's response is not linear against TMIT loss. Its normalized ratio to TMIT loss
  is 1.31–1.42 in the profile tails and 0.89–0.90 at the peak.
- That weighting widens the PMT's profiles. The raw maximum is only ~200 counts, so this
  is not ADC saturation.
- PMTINJ05 and PMT21350 mostly do not see the loss. Where PMTINJ05 does fit (WS03), its
  sizes fall between TMIT loss and PMTINJ03.
- **Which detector is right is not settled.** The evidence favors TMIT loss: BPM TMIT is
  linear in charge, and TMIT loss agrees with the linear PMTs in BC1 and L3.
- **Accepted as is.** TMIT loss is a convenience and sanity-check detector, and it is the
  default only where no other detector exists. DL1 and BC1 keep PMTINJ03 and PMT2114 as
  their defaults.

## Findings that apply everywhere

- **CE11 (BC1 energy collimator).** It is the only jitter boundary on CU_HXR: BPMS11|BPMM12
  was found independently in all 7 usable surveys.
  - BPMs on the two sides of it differ by about 0.5% rms charge jitter.
  - Any set that straddles it inherits that jitter.
- **BYKIK.** It kicks about 3% of pulses at L3/injector scans. That disqualifies every BPM
  after TDKIK for non-LTU areas.
- **Noisy BPMs:** BPM29701 (0.08%) is consistently noisier than its neighbors (0.04–0.05%).
  It is dropped in L3 but kept in BC1, because BC1's noise floor is set by BPMM12.

## Algorithm changes in this run

- **Jitter boundaries.** They are found from neighbor-pair noise on wire-out pulses. Both
  the upstream and downstream sets stay in the wires' coherent segment.
- **Rejected surveys.** A survey is rejected if:
  - the wire never reached a scan range,
  - beam is missing on more than 5% of pulses,
  - there is no wire loss signal above 10× noise.
- **Capture estimate.** The baseline-pulse covariance is removed from the capture
  estimate, so a noisy template doesn't bias it low.
- **Batch mode.** It forms per-area consensus sets and evaluates them on each survey.
- **Slow wires** are left out of an area's wire list.

## Open items

- **BPM8/BPM9 jitter (DL1, WS03 14:16 scan).** The cause is unknown. If it is found and
  fixed, BPM2–BPM9 could be used upstream (about 1.5× better SNR).
