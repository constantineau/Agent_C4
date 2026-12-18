"""Bank watch — house-battery state from the boat's own telemetry.

Why this module exists, in one paragraph. On 2026-07-18 the house bank fell from 12.91 V
(pre-start) to 11.61 V mean over six hours of racing, and at 20:40:30Z the full-res archiver
(SQLite corruption — the third on that SD card) and the em-trak AIS transceiver stopped in the
same minute. **The Orca publishes `electrical.batteries.0.voltage` at ~0.7 Hz and nothing in
this system read it** — not `tools.PRESENT`, not `alerts.py`, not the dashboard. ⚠️ CORRECTED
2026-09-09: the causal story ("the flat bank killed them") is NOT supported at minute
resolution — at 20:40 the bank read 11.65 V / min 11.41, unremarkable against the preceding
hour, and it kept publishing through the failure. Across the whole recorded life of this boat
the bank's median is 12.29 V and both race days sat at 11.5–11.7 V for hours with everything
running; per Cole (2026-09-09) the battery was never seen to go too low. So this tile's job is
to put the NUMBER and the TREND on a screen — not to enforce textbook lead-acid lines the
record contradicts.

Design notes, mostly inherited from mistakes made elsewhere in this repo:

  - **Stateless and replayable.** Everything is derived from the sample window, so the replay
    rig produces the same verdicts as the boat and the mark-sequencer's stored-state problem
    cannot recur here.
  - **Decide on a median over the dwell, in both directions.** Voltage under sail is noisy —
    winch, pilot and kettle loads produce second-scale sags — so decisions are taken on a
    median, never a raw sample. The median is also the release band: a recovery shorter than
    half the dwell cannot move it, which is what the "clear fast" convention elsewhere in this
    repo would get wrong here, because an unloaded flat bank reads high for a while (surface
    charge). See `_tripped`, which records the **three** ways earlier versions of this got it
    wrong — the third of them found on 2026-09-08 by finally putting the number on a screen.
  - **No bucketing, no sliding-window `min()`, and a robust trend.** The trend is a
    median-of-thirds slope, not least squares — a single sag dragged an OLS slope to -1 V/h and
    read as "the bank is dying". Quantising a continuous quantity to fire a discrete alarm is
    the failure shape this codebase has now hit **four** times, and `_tripped` was the fourth.
  - **Chemistry-independent trend rule.** Absolute thresholds depend on chemistry and bank
    voltage, which come from the boat's profile (`hardware.battery`, #313): the lines below are
    the 12 V lead-acid set and scale from the bank's nominal voltage and chemistry
    (shared/boat_hardware.battery_lines). A profile that says nothing gets 12 V lead-acid, and
    the tile says it was assumed. A `POWER_*` env line, when set, still wins (one kit's
    override). The drain rule (V/h plus a projection to the floor) needs no such knowledge and
    is the part to trust first.
  - **Charging is not an alarm, but it does not clear a floor-level either.** A rising slope
    means the alternator or shore power is on; Jul 18's recovery to 13.30 V by 05:00Z was the
    motor home. A bank sustained near the floor still reports `danger` while charging — charging
    only ever *annotates* it. (`warn` is now purely a drain projection, so a rising bank cannot
    be `warn` by construction: a projection needs a negative slope.)
"""
import os
import statistics
import time as _time

from shared import boat_hardware, staleness

from . import datasource

PATH = os.environ.get("POWER_VOLTAGE_PATH", "electrical.batteries.0.voltage")
# Trend window. Long enough that load noise averages out, short enough to react within a watch.
WINDOW_MIN = float(os.environ.get("POWER_WINDOW_MIN", "45"))
SMOOTH_MIN = float(os.environ.get("POWER_SMOOTH_MIN", "5"))     # median window for the level
SUSTAIN_MIN = float(os.environ.get("POWER_SUSTAIN_MIN", "10"))  # raise-slow dwell
# ⚠️ Confirm against the actual bank before trusting these. 12 V lead-acid, under load:
# RETUNED 2026-09-09 from the two-race record (Cole: "it's a mistake to think of 11.6 V as a
# danger line"). The old 12.0/11.6 lines sat INSIDE this boat's ordinary band — across 10,584
# recorded minutes the median is 12.29 V, the 1st percentile 11.38 V, and both race days sat at
# 11.5–11.7 V for hours while everything ran. Worse, at the minute the archiver actually died
# (20:40:30Z) the bank read 11.65 V / min 11.41 — unremarkable against the preceding hour — so
# "the flat bank killed the archiver" is a guess the record does not back. Absolute lines now
# exist only at the bottom of everything this boat has ever recorded; the rest is trend.
# These module lines are the 12 V lead-acid set (or the env's); a boat's own bank scales them
# (`lines_for`, #313). The figures and their history are the 12 V set in shared/boat_hardware.py.
_12V = boat_hardware.battery_lines(None)
_ENV_LINES = {"floor_v": "POWER_FLOOR_V", "danger_margin_v": "POWER_DANGER_MARGIN_V",
              "drain_level_v": "POWER_DRAIN_LEVEL_V", "drain_warn_v_per_h": "POWER_DRAIN_WARN_V_PER_H",
              "charge_v_per_h": "POWER_CHARGE_V_PER_H"}


def _env_line(key):
    v = (os.environ.get(_ENV_LINES[key]) or "").strip()
    return float(v) if v else None


def _line(key):
    v = _env_line(key)
    return _12V[key] if v is None else v


FLOOR_V = _line("floor_v")
# danger = the dwell median within this margin of the floor: sustained ≤ 11.3 V, rarer than the
# 1st percentile of the whole record. Momentary winch sags to 11.1 are normal and never trip it.
DANGER_MARGIN_V = _line("danger_margin_v")
# The drain warn only arms below this level — under the loaded plateau both race days sat on.
DRAIN_LEVEL_V = _line("drain_level_v")
DRAIN_WARN_V_PER_H = _line("drain_warn_v_per_h")
DRAIN_WARN_HOURS = float(os.environ.get("POWER_DRAIN_WARN_HOURS", "6"))
CHARGE_V_PER_H = _line("charge_v_per_h")
# `POWER_CLEAR_MARGIN_V` was a Schmitt release band here until 2026-09-08. It is gone rather
# than left reading 0.15 and doing nothing: the dwell median is the release band now (see
# `_tripped`), and an env knob with no effect is the failure this repo has hit six times.
ASSUMED = "Battery type not set: 12 V lead-acid assumed."


def lines_for(bank=None):
    """The lines one assessment runs on. `bank` is shared/boat_hardware.battery_lines(profile)
    (the boat's bank, #313); None → the module lines (12 V lead-acid, or the env's), as before.
    An env line that is set wins over the boat's: it is this kit's explicit override."""
    if bank is None:
        return {"floor_v": FLOOR_V, "danger_margin_v": DANGER_MARGIN_V,
                "drain_level_v": DRAIN_LEVEL_V, "drain_warn_v_per_h": DRAIN_WARN_V_PER_H,
                "charge_v_per_h": CHARGE_V_PER_H, "nominal_v": 12.0, "chemistry": "lead_acid",
                "assumed": None}
    out = dict(bank)
    for k in _ENV_LINES:
        v = _env_line(k)
        if v is not None:
            out[k] = v
    return out


def _slope_v_per_h(rows):
    """Robust dV/dt in volts per hour: median of the last third minus median of the first
    third, over the time between those thirds' midpoints. None if the window is too short.

    NOT least squares. A single winch-load sag at the end of the window drags an OLS slope to
    ~-1 V/h, and with a projection rule attached that reads as "the bank is dying" — the first
    version of this module raised a warning on exactly that. Medians of the outer thirds ignore
    an outlier or two, stay continuous (no bucketing, so nothing chatters at a bucket edge), and
    still track a real decline: the Jul 18 curve reads -0.66 V/h at its steepest either way."""
    if len(rows) < 6:
        return None
    k = max(2, len(rows) // 3)
    first, last = rows[:k], rows[-k:]
    t0 = statistics.median([t for t, _ in first])
    t1 = statistics.median([t for t, _ in last])
    if t1 <= t0:
        return None
    v0 = statistics.median([v for _, v in first])
    v1 = statistics.median([v for _, v in last])
    return (v1 - v0) / (t1 - t0) * 3600.0


def _smoothed(rows, now, window_min, smooth_min=None, step_min=None):
    """[(t, median of the trailing `smooth_min`)] across the window, on OVERLAPPING sub-windows.

    Overlapping (step = half the smoothing window) rather than contiguous buckets on purpose:
    contiguous buckets put a discontinuity at every bucket edge, which is the shape that has
    already bitten this project three times. Overlap means every sample influences several
    points and no edge is special."""
    smooth = SMOOTH_MIN if smooth_min is None else smooth_min
    step = (smooth / 2.0) if step_min is None else step_min
    start = now - window_min * 60.0
    out = []
    t = start + smooth * 60.0
    while t <= now + 1e-6:
        vals = [v for ts, v in rows if t - smooth * 60.0 <= ts <= t]
        if vals:
            out.append((t, statistics.median(vals)))
        t += step * 60.0
    if not out:                      # window shorter than one smoothing period
        vals = [v for _, v in rows]
        if vals:
            out = [(now, statistics.median(vals))]
    return out


def _tripped(rows, threshold, now):
    """Is this threshold tripped? The MEDIAN level over the dwell, against `threshold`.

    Three earlier versions of this were wrong, in three different ways, and all three are worth
    keeping written down because each fix looked complete at the time:

      1. "any raw sample in the window fell below the threshold" raised **danger on a single
         winch-load sag** — one 10.9 V sample on an otherwise 12.6 V bank. Deciding on the
         smoothed level rather than raw samples fixes that.
      2. "every raw sample in the dwell is below the threshold" made the verdict *flap*: the
         Jul 18 bank sat at 11.6–11.7 V for hours, straddling the danger line.
      3. **"the smoothed level dipped below the threshold anywhere in the 45-min window, and
         has not since held above threshold + CLEAR_MARGIN for the whole dwell"** — the version
         written on 2026-09-07 to fix (2), which did not. Measured against the real race on
         2026-09-08, once the tile existed to show it: **56 status changes** across the archive
         day (11:30 -> 20:40Z) against 22 for the rule below, and seventeen of those were a
         single 30 s frame of `danger`, all between 19:13Z and 19:53Z. The tile would have
         flashed red for half a minute and gone amber again, seventeen times, while the bank
         sat flat.

         The cause is `min()` over a *sliding* window. It is a discontinuous function of `now`:
         a dip enters the window in one step and leaves it 45 minutes later, so the verdict
         toggles on window arithmetic rather than on anything the battery did — and the release
         band never got a say, because the early-out "never tripped in this window" bypassed it
         entirely. **The fourth instance in this repo of quantising a continuous quantity to
         drive a discrete decision** (cache-key buckets · `if twa < beat` · polar snapping ·
         this), and the second time it produced a flapping readout on this boat's screens.

    So: decide on the **median of the raw samples in the dwell** — the typical level over the
    last `SUSTAIN_MIN` minutes. As `now` advances by a poll interval the dwell slides by the same
    amount, and with the Orca's ~0.7 Hz that is ~420 samples, so the median moves smoothly and a
    level hovering at the line crosses it once rather than chattering. It needs no memory, which
    keeps this replayable.

    Raw samples rather than `_smoothed()` points on purpose: the smoothing grid is anchored to
    the window start, so its points enter and leave as `now` moves, which is a second copy of
    the same discontinuity. A median over hundreds of raw samples needs no pre-smoothing — that
    is what a median is for. (`_smoothed` is still used for the reported level and stays useful
    where a *series* is wanted.)

    The median IS the release band, which is why `CLEAR_MARGIN_V` is gone. A bounce shorter than
    half the dwell cannot move it — "three minutes at 12.7 V after two hours at 11.4 V" (the
    surface-charge case the band was written for) leaves the median at 11.4 and still tripped —
    and a genuine recovery clears it after half a dwell of better readings. Asymmetry by
    construction rather than by a knob.

    ⚠ Sampling rate matters here and the boat's rate is fine, but a **decimated** feed is not:
    against 5-minute means the dwell holds two or three points and the median is as jumpy as any
    other statistic. This module is written for the onboard archive / live cache (0.7 Hz). Do not
    wire it to a decimated cloud read without widening `SUSTAIN_MIN` to match."""
    if not rows:
        return False
    span = rows[-1][0] - rows[0][0]
    if span < SUSTAIN_MIN * 60.0 * 0.5:
        return False              # too little history to judge — never raise on a fresh sample
    dwell = [v for t, v in rows if t >= now - SUSTAIN_MIN * 60.0] or [rows[-1][1]]
    return statistics.median(dwell) <= threshold


def assess_series(rows, now=None, lines=None):
    """Bank state from [(epoch_s, volts)], newest last. Pure — the replay rig and the test feed
    it recorded data and get exactly what the boat would have said at that moment. `lines` is
    `lines_for(...)`; None → the module lines (12 V lead-acid, or the env's)."""
    L = lines if lines is not None else lines_for(None)
    floor_v, danger_v = L["floor_v"], L["floor_v"] + L["danger_margin_v"]
    if not rows:
        return {"available": False, "status": "unknown",
                "note": f"no {PATH} in the last {WINDOW_MIN:g} min"}
    rows = sorted(rows)
    now = rows[-1][0] if now is None else now
    window = [(t, v) for t, v in rows if t >= now - WINDOW_MIN * 60.0]
    if not window:
        window = rows[-1:]

    tail = [v for t, v in window if t >= now - SMOOTH_MIN * 60.0] or [window[-1][1]]
    level = statistics.median(tail)
    # The DISPLAYED level is a 5-min median (responsive) and the DECISION is a 10-min one
    # (raise-slow), which is deliberate but means the two can disagree by a few tens of mV right
    # at a threshold — "11.99 V · charging" against a 12.00 V warn line looks like a broken
    # readout unless the decision figure is also on the screen. Report both.
    dwell = [v for t, v in window if t >= now - SUSTAIN_MIN * 60.0] or [window[-1][1]]
    decided = statistics.median(dwell)
    slope = _slope_v_per_h(window)
    charging = slope is not None and slope >= L["charge_v_per_h"]

    hours_to_floor = None
    if slope is not None and slope < 0 and level > floor_v:
        hours_to_floor = (level - floor_v) / -slope

    # The drain WARN is gated on being below the plateau band, because the linear projection has
    # been wrong on every race in the record: both Jul 15 and Jul 18 opened with steep falls
    # (-0.45 to -0.70 V/h, projecting ~1 h to the floor) and both settled at the 11.6 V loaded
    # plateau instead — voltage under load is not linear. Above DRAIN_LEVEL_V the projection is
    # still computed and displayed (`hours_to_floor`, `dark_at_epoch`); it just is not an alarm
    # until the bank is somewhere the plateau cannot explain.
    draining = (slope is not None and slope <= -L["drain_warn_v_per_h"]
                and decided <= L["drain_level_v"]
                and hours_to_floor is not None and hours_to_floor <= DRAIN_WARN_HOURS)

    # Danger keeps level-first precedence ("charging explains a low level, it does not clear
    # one"), but it is now anchored to the measured bottom of this boat's record rather than to a
    # line inside its normal band. Everything above that is TREND: a bank sitting steady at
    # 11.65 V is this boat racing, and the crew gets the number, not an alarm. What earns `warn`
    # is a projection — draining fast enough to reach the floor within the watch.
    if _tripped(window, danger_v, now):
        status = "danger"
        reason = (f"battery {level:.2f} V, lowest ever, near the {floor_v:.1f} V floor")
        if charging:
            reason += ", charging"
    elif charging:
        status = "charging"
        reason = f"battery {level:.2f} V, charging {slope:+.2f} V/h"
    elif draining:
        status = "warn"
        reason = (f"battery {level:.2f} V, draining {slope:+.2f} V/h, "
                  f"~{hours_to_floor:.1f} h to {floor_v:.1f} V")
    else:
        status = "ok"
        reason = f"battery {level:.2f} V" + (f", {slope:+.2f} V/h" if slope is not None else "")

    return {
        "available": True,
        "status": status,                      # ok | warn | danger | charging | unknown
        "reason": reason,
        "volts": round(level, 2),
        "volts_decided": round(decided, 2),   # the figure the status was actually taken on
        "volts_last": round(window[-1][1], 2),
        "age_s": round(max(0.0, now - window[-1][0])),   # age of the newest sample used
        "volts_min": round(min(v for _, v in window), 2),
        "trend_v_per_h": None if slope is None else round(slope, 3),
        "hours_to_floor": None if hours_to_floor is None else round(hours_to_floor, 2),
        "dark_at_epoch": (None if hours_to_floor is None
                          else round(now + hours_to_floor * 3600.0)),
        "charging": charging,
        "samples": len(window),
        "window_min": WINDOW_MIN,
        "sustain_min": SUSTAIN_MIN,           # the dwell `volts_decided` is taken over
        "path": PATH,
        "thresholds": {"danger_v": danger_v, "floor_v": floor_v,
                       "drain_warn_v_per_h": L["drain_warn_v_per_h"]},
        # the bank the lines are for (#313); `assumed` True: the profile doesn't say, 12 V
        # lead-acid used (None: lines given by the caller, not from a profile)
        "bank": {"nominal_v": L.get("nominal_v"), "chemistry": L.get("chemistry"),
                 "assumed": L.get("assumed")},
        # Status is trend-first: this bank ordinarily races at 11.5–12.4 V, so absolute alarms
        # exist only near the floor of its own record. The floor is an equipment-risk estimate,
        # not a measured failure point — at the minute the Jul 18 archiver died the bank read
        # 11.65 V and kept publishing.
        "note": (f"Danger below {danger_v:.1f} V. "
                 "A fast drain warns earlier." + (" " + ASSUMED if L.get("assumed") else "")),
    }


def _boat_lines():
    """The current boat's bank lines (its profile, #313); the module lines when it can't be read."""
    try:
        from . import hardware
        return lines_for(hardware.battery_lines())
    except Exception:  # noqa: BLE001 — a profile read must never take the bank tile down
        return lines_for(None)


def assess(source=None, now=None, lines=None):
    """Bank state read through the active datasource (onboard archive + live cache, or cloud),
    on the current boat's bank lines unless `lines` is given."""
    src = source or datasource.active()
    lines = _boat_lines() if lines is None else lines
    live = now is None
    try:
        rows = src.series(PATH, WINDOW_MIN)
    except Exception as exc:                  # a power read must never take the engine down
        return {"available": False, "status": "unknown", "note": f"{PATH} unreadable: {exc}"}
    if not rows:
        # Fallback to the latest sample WITH its own time (#45.1). This used to take
        # `latest_value` and stamp it `time.time()`, so a 12.8 V reading from yesterday came back
        # as a fresh "ok". Older than the trend window it is no reading at all: unknown, with
        # the age, so the tile can say how long the bank has been silent.
        latest = None
        try:
            latest = src.latest_sample(PATH)
        except Exception:
            pass
        if latest is not None and latest[0] is not None and latest[1] is not None:
            t_now = _time.time() if now is None else now
            age = t_now - float(latest[1])
            if age > WINDOW_MIN * 60.0:
                return {"available": False, "status": "unknown",
                        "volts_last": round(float(latest[0]), 2), "age_s": round(age),
                        "note": f"no {PATH} in the last {WINDOW_MIN:g} min "
                                f"(last {float(latest[0]):.2f} V, {age / 60.0:.0f} min ago)"}
            rows = [(float(latest[1]), float(latest[0]))]
            now = t_now
    out = assess_series(rows, now=now, lines=lines)
    if now is None and rows and out.get("available"):
        # assess_series without `now` takes the newest sample as now (replay semantics), so its
        # age would always read 0; the live read reports age against the wall clock.
        out["age_s"] = round(max(0.0, _time.time() - max(t for t, _ in rows)))
    if live and out.get("available"):
        out = _judge_age(out)
    return out


def _judge_age(out):
    """Past the bank's dead limit (60 s aboard, 300 s in the cloud; #247) the verdict goes: no
    warn/danger/charging and no hours-to-floor from a voltage the bank is no longer sending. The
    last volts stay with their age (`stale`). Past RAW_CAP_S (30 min) the number goes too.

    Until #247 the tile judged a voltage up to the 45-min trend window old as current: the
    window is how much history the trend needs, not how old the newest reading may be."""
    age = out.get("age_s")
    if age is None or not staleness.is_dead(PATH, age):
        return out
    if age > staleness.RAW_CAP_S:
        return {"available": False, "status": "unknown", "volts_last": out.get("volts_last"),
                "age_s": age,
                "note": f"No battery reading for {age / 60.0:.0f} min."}
    out = dict(out, status="unknown", stale=True, hours_to_floor=None, dark_at_epoch=None,
               charging=False)
    out["reason"] = (f"no battery reading for {age:.0f} s, last {out.get('volts_last')} V"
                     if age < 120 else
                     f"no battery reading for {age / 60.0:.0f} min, last {out.get('volts_last')} V")
    return out
