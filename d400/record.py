"""CSV logging helpers shared by the monitor window and the API service."""

HEADER = (["time", "channel", "status", "seconds", "volts", "amps", "mah",
           "charger_temp_c", "probe_temp_c"]
          + [f"cell{i}_v" for i in range(1, 8)] + ["raw_reply"])


def csv_row(r, raw, when):
    return [when, "AB"[r.port], r.status, r.seconds, r.millivolts / 1000,
            r.milliamps / 1000, r.mah, r.charger_temp_c, r.probe_temp_c,
            *(v / 1000 for v in r.cell_mv), raw[:34].hex(" ")]


def spread_mv(cell_mv):
    present = [v for v in cell_mv if v]
    return max(present) - min(present) if len(present) > 1 else 0
