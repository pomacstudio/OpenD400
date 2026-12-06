"""What a run is doing (constant current or constant voltage) and how long is left.

The charger does not report either. Both are worked out from the readings and from the
settings this program started the run with, so they exist only for runs it started.

* Constant current (CC): the current stays near the set charge current while the voltage rises.
* Constant voltage (CV): the pack has reached its full voltage and the current falls.
* Time left, in a CC charge: until the full voltage, from the recent voltage slope. The slope
  steepens near full, so this runs a little long, and the CV taper comes after it.
* Time left, in a CV charge: until the current has fallen to END_CURRENT_FRACTION of the set
  current, from an exponential fit of the recent current. That fraction is an ASSUMPTION; the
  charger's own cut-off current has not been checked.
* Time left, in a discharge: until the cut-off voltage, from the recent voltage slope.
"""
import math

from . import protocol as p

CV_CURRENT_FRACTION = 0.9     # below this share of the set current, voltage is being held
END_CURRENT_FRACTION = 0.1    # assumed current at which a CV charge ends
FULL_MARGIN_V_PER_CELL = 0.05  # how close to full voltage counts as having reached it
WINDOW_S = 1200               # how much recent history the estimates use
MIN_RUN_S = 600               # voltage moves fast in the first minutes; give no estimate yet
MIN_SPAN_S, MIN_SAMPLES = 120, 10
MAX_REMAINING_S = 12 * 3600
CHARGING = ("CHARGE", "FAST", "BALANCE")
CV_BATTERIES = ("LiPo", "LiFe", "LiIon", "LiHV", "Pb")


def _slope(points):
    """Least-squares slope of (x, y) points, or None if too few or too short."""
    if len(points) < MIN_SAMPLES or points[-1][0] - points[0][0] < MIN_SPAN_S:
        return None
    n = len(points)
    mx, my = sum(x for x, _ in points) / n, sum(y for _, y in points) / n
    var = sum((x - mx) ** 2 for x, _ in points)
    return sum((x - mx) * (y - my) for x, y in points) / var if var else None


def _recent(r, history):
    """(seconds, reading) of this run's last WINDOW_S seconds, oldest first, ending with r."""
    out = [(s.seconds, s) for s in history
           if max(r.seconds - WINDOW_S, MIN_RUN_S // 2) <= s.seconds < r.seconds]
    return out + [(r.seconds, r)]


def progress(request, r, history):
    """{"phase": "CC"|"CV"|"", "remaining_s": int|None, "remaining_to": str}.

    `request` is the start request this run began with (see runs.start_request), `r` the
    newest reading and `history` this run's earlier readings, oldest first.
    """
    none = {"phase": "", "remaining_s": None, "remaining_to": ""}
    try:
        battery, mode = request["battery"], request["mode"]
        cells, set_a = int(request["cells"]), float(request["charge_a"])
        t = p.BATTERY_TYPES.index(battery)
    except (KeyError, ValueError, TypeError):
        return none
    volts, amps = r.millivolts / 1000, r.milliamps / 1000
    recent = _recent(r, history)
    if mode == "DISCHARGE":
        try:
            cutoff = float(request["cut_off_v_per_cell"]) * cells
        except (KeyError, ValueError, TypeError):
            return none
        slope = _slope([(s, x.millivolts / 1000) for s, x in recent])
        if slope is None or slope >= -1e-5 or r.seconds < MIN_RUN_S:
            return none
        return _result("", (volts - cutoff) / -slope, "cut-off")
    if mode not in CHARGING or battery not in CV_BATTERIES or set_a <= 0:
        return none
    full = p.END_MV_PER_CELL[t] / 1000 * cells
    if amps >= CV_CURRENT_FRACTION * set_a:
        slope = _slope([(s, x.millivolts / 1000) for s, x in recent])
        steady = slope and slope > 1e-5 and volts < full and r.seconds >= MIN_RUN_S
        left = (full - volts) / slope if steady else None
        return _result("CC", left, "CV")
    if volts >= full - FULL_MARGIN_V_PER_CELL * cells:
        points = [(s, math.log(x.milliamps / 1000)) for s, x in recent if x.milliamps > 20]
        slope = _slope(points)
        end = END_CURRENT_FRACTION * set_a
        if amps <= end:
            left = 0
        elif slope is not None and slope < 0:
            left = math.log(amps / end) / -slope
        else:
            left = None
        return _result("CV", left, "end")
    return none  # starting up: the current has not reached its set value yet


def _result(phase, seconds, to):
    if seconds is None or not 0 <= seconds <= MAX_REMAINING_S:
        return {"phase": phase, "remaining_s": None, "remaining_to": ""}
    return {"phase": phase, "remaining_s": round(seconds), "remaining_to": to}
