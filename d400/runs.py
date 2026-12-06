"""Starting a run through the API: the request to send and the text to confirm first."""
from . import protocol as p


# Which settings each action uses. A plain charge (also balance, fast, auto, re-peak) never
# uses the discharge current or the cut-off; a pure discharge never uses the charge current.
_FIELDS = {"DISCHARGE": ("discharge", "cutoff"),
           "STORAGE": ("charge", "discharge", "cutoff"),
           "CYCLE": ("charge", "discharge", "cycles", "cutoff")}


def fields_for(mode):
    """Names of the settings (cells, charge, discharge, cycles, cutoff) the action `mode` uses."""
    return ("cells",) + _FIELDS.get(mode, ("charge",))


def start_request(settings, skip_cell_check=False):
    """JSON body for POST /channels/<A|B>/start. The cut-off is always sent explicitly."""
    body = {"battery": p.BATTERY_TYPES[settings.battery_type], "cells": settings.cells,
            "mode": p.MODES[settings.battery_type][settings.mode],
            "charge_a": settings.charge_ma / 1000, "discharge_a": settings.discharge_ma / 1000,
            "cut_off_v_per_cell": settings.cut_mv / 1000, "cycles": settings.cycles}
    if skip_cell_check:
        body["skip_cell_check"] = True
    return body


def start_summary(port, settings, live):
    """(text for the confirmation dialog, whether the cell count could not be checked).

    `live` is the latest reading of that channel, or None.
    """
    s = settings
    count = live.cell_count if live else 0
    unchecked = s.battery_type < 4 and not count
    if count:
        detected = f"Balance port reads {count} cells."
    elif unchecked:
        detected = "No balance lead detected: the cell count will NOT be checked."
    else:
        detected = ""
    mode = p.MODES[s.battery_type][s.mode]
    lines = [f"Channel {'AB'[port]}", f"{s.cells}S {p.BATTERY_TYPES[s.battery_type]}, {mode}"]
    used = fields_for(mode)
    if "charge" in used:
        lines.append(f"Charge {s.charge_ma / 1000:g} A")
    if "discharge" in used:
        lines.append(f"Discharge {s.discharge_ma / 1000:g} A")
    if "cycles" in used:
        lines.append(f"Cycles {s.cycles}")
    if "cutoff" in used:
        lines.append(f"Discharge cut-off {s.cut_mv / 1000:.2f} V per cell "
                     f"({s.cut_mv * s.cells / 1000:.2f} V pack)")
    if detected:
        lines.append(detected)
    text = "\n".join(lines) + "\n\nDoes this match the connected battery?"
    return text, unchecked
