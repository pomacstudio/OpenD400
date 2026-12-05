"""OpenD400 watch-only window for the D400: python -m d400.monitor [--simulate]

Run charge, balance or discharge from the charger's own buttons. This program sends
read commands only. Every reading is appended to a CSV file in logs/.
"""
import argparse
import csv
import math
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import ttk

from . import protocol as p
from .device import Charger, DeviceError, HidTransport, SimulatedTransport

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
CELL_COLOURS = ("#1565c0", "#c62828", "#2e7d32", "#ef6c00", "#6a1b9a", "#00838f", "#5d4037")
HEADER = (["time", "channel", "status", "seconds", "volts", "amps", "mah",
           "charger_temp_c", "probe_temp_c"]
          + [f"cell{i}_v" for i in range(1, 8)] + ["raw_reply"])
MAX_FAILURES = 5
MARGIN_LEFT, MARGIN_RIGHT, MARGIN_TOP, MARGIN_BOTTOM = 66, 16, 18, 18
TIME_STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400)
SMALL_FONT = ("Helvetica", 10)
INK = "black"  # the canvas is white; the system default is white in Dark mode


def csv_row(r, raw, when):
    return [when, "AB"[r.port], r.status, r.seconds, r.millivolts / 1000,
            r.milliamps / 1000, r.mah, r.charger_temp_c, r.probe_temp_c,
            *(v / 1000 for v in r.cell_mv), raw[:34].hex(" ")]


def spread_mv(cell_mv):
    present = [v for v in cell_mv if v]
    return max(present) - min(present) if len(present) > 1 else 0


def value_ticks(low, high, count=4):
    """Round tick values enclosing low..high, with about `count` intervals."""
    if high <= low:
        low, high = low - 0.5, high + 0.5
    raw = (high - low) / count
    unit = 10 ** math.floor(math.log10(raw))
    step = next(m * unit for m in (1, 2, 2.5, 5, 10) if m * unit >= raw * 0.999)
    first, last = math.floor(low / step + 1e-6), math.ceil(high / step - 1e-6)
    return [round(i * step, 6) for i in range(first, last + 1)]


def time_ticks(start, end, count=8):
    step = next((s for s in TIME_STEPS if (end - start) / s <= count), TIME_STEPS[-1])
    return list(range(math.ceil(start / step) * step, end + 1, step))


def clock(seconds):
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


class Panel(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=8)
        self.samples = []  # Realtime readings taken while the channel was not idle
        self.readout = ttk.Label(self, text="No data", justify="left",
                                 font=("Menlo", 12), width=24, anchor="nw")
        self.readout.pack(side="left", fill="y")
        self.canvas = tk.Canvas(self, width=760, height=760, background="white")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self.draw())

    def update_reading(self, r):
        idle = r.status == 0
        lines = [p.status_text(r.status), ""]
        if not idle:
            lines += [
                f"Time     {r.seconds // 3600:02}:{r.seconds // 60 % 60:02}:{r.seconds % 60:02}",
                f"Voltage  {r.millivolts / 1000:.3f} V",
                f"Current  {r.milliamps / 1000:.2f} A",
                f"Capacity {r.mah} mAh",
            ]
        lines.append(f"Charger  {r.charger_temp_c} °C")
        if r.probe_temp_c:
            lines.append(f"Probe    {r.probe_temp_c} °C")
        lines.append("")
        lines += [f"Cell {i}   {v / 1000:.3f} V" for i, v in enumerate(r.cell_mv, 1) if v]
        if r.cell_count:
            lines += [f"Cell sum {sum(r.cell_mv) / 1000:.3f} V",
                      f"Spread   {spread_mv(r.cell_mv)} mV"]
        self.readout["text"] = "\n".join(lines)
        if not idle:
            if self.samples and r.seconds < self.samples[-1].seconds:
                self.samples = []  # the charger started a new session
            self.samples.append(r)
            self.draw()

    def draw(self):
        c = self.canvas
        c.delete("all")
        data = self.samples
        if len(data) < 2:
            c.create_text(12, 12, anchor="nw", fill="gray",
                          text="Graphs appear when the charger is running this channel.")
            return
        step = max(1, len(data) // 1000)  # keep long sessions responsive
        data = data[::step]
        graphs = [
            ("Voltage (V)", [("Voltage", "#1565c0", [r.millivolts / 1000 for r in data])]),
            ("Current (A)", [("Current", "#c62828", [r.milliamps / 1000 for r in data])]),
            ("Capacity (mAh)", [("Capacity", "#2e7d32", [r.mah for r in data])]),
        ]
        cells = [(f"Cell {i + 1}", CELL_COLOURS[i], [r.cell_mv[i] / 1000 or None for r in data])
                 for i in range(7) if any(r.cell_mv[i] for r in data)]
        if cells:
            graphs.append(("Cells (V)", cells))
            graphs.append(("Spread (mV)",
                           [("Spread", "#6a1b9a", [spread_mv(r.cell_mv) for r in data])]))
        width = c.winfo_width()
        height = (c.winfo_height() - 16) / len(graphs)  # 16: time axis title
        t0, t1 = data[0].seconds, max(data[-1].seconds, data[0].seconds + 1)
        left, right = MARGIN_LEFT, width - MARGIN_RIGHT

        def x_of(seconds):
            return left + (right - left) * (seconds - t0) / (t1 - t0)

        for n, (title, lines) in enumerate(graphs):
            values = [v for _, _, series in lines for v in series if v is not None]
            ticks = value_ticks(min(values), max(values))
            low, high = ticks[0], ticks[-1]
            top = n * height + MARGIN_TOP
            bottom = (n + 1) * height - MARGIN_BOTTOM

            def y_of(value):
                return bottom - (bottom - top) * (value - low) / (high - low)

            for tick in ticks:
                y = y_of(tick)
                c.create_line(left, y, right, y, fill="#e0e0e0")
                c.create_line(left - 4, y, left, y, fill=INK)
                c.create_text(left - 6, y, anchor="e", text=f"{tick:g}", font=SMALL_FONT,
                              fill=INK)
            for tick in time_ticks(t0, t1):
                x = x_of(tick)
                c.create_line(x, top, x, bottom, fill="#eeeeee")
                c.create_line(x, bottom, x, bottom + 4, fill=INK)
                c.create_text(x, bottom + 4, anchor="n", text=clock(tick), font=SMALL_FONT,
                              fill=INK)
            c.create_line(left, top, left, bottom, right, bottom, fill=INK)
            c.create_text(12, (top + bottom) / 2, angle=90, text=title, font=SMALL_FONT,
                          fill=INK)
            for k, (name, colour, series) in enumerate(lines):
                points = []
                for r, v in zip(data, series):
                    if v is not None:
                        points += [x_of(r.seconds), y_of(v)]
                if len(points) >= 4:
                    c.create_line(*points, fill=colour, width=2)
                    # Name above the line; spaced sideways so close lines stay readable.
                    wanted = left + (right - left) * (k + 1) / (len(lines) + 1)
                    x, y = min(zip(points[::2], points[1::2]),
                               key=lambda point: abs(point[0] - wanted))
                    label = c.create_text(x, y - 5, anchor="s", text=name, fill=colour,
                                          font=("Helvetica", 11, "bold"), tags="name")
                    box = c.create_rectangle(*c.bbox(label), fill="white", outline="",
                                             tags="namebox")
                    c.tag_lower(box, label)
        c.tag_raise("namebox")  # keep names above lines drawn after them
        c.tag_raise("name")
        c.create_text((left + right) / 2, c.winfo_height() - 2, anchor="s",
                      text="Charger time", font=SMALL_FONT, fill=INK)


class Monitor(tk.Tk):
    def __init__(self, charger, info, log_path, simulate=False):
        super().__init__()
        self.title("OpenD400 monitor (read only)" + (" SIMULATOR" if simulate else ""))
        self.charger = charger
        self.failures = 0
        self.status = ttk.Label(self, padding=8)
        self.status.pack(fill="x")
        self.connected = (f"Firmware {info.software_version:.2f}. Read only. "
                          f"Logging to {log_path.name}")
        self.status["text"] = self.connected
        book = ttk.Notebook(self)
        book.pack(fill="both", expand=True)
        self.panels = [Panel(book), Panel(book)]
        for name, panel in zip("AB", self.panels):
            book.add(panel, text=f"Channel {name}")
        self.log_file = open(log_path, "w", newline="")
        self.log = csv.writer(self.log_file)
        self.log.writerow(HEADER)
        self.after(200, self.poll)

    def poll(self):
        try:
            for port, panel in enumerate(self.panels):
                raw = self.charger.realtime_raw(port)
                r = p.parse_realtime(raw)
                self.log.writerow(csv_row(r, raw, datetime.now().isoformat(timespec="seconds")))
                panel.update_reading(r)
            self.log_file.flush()
            self.failures = 0
            self.status["text"] = self.connected
        except (DeviceError, OSError) as exc:
            self.failures += 1
            self.status["text"] = f"Read failed ({self.failures}): {exc}"
            if self.failures >= MAX_FAILURES:
                self.status["text"] = "Connection lost. Check the charger, then restart."
                for panel in self.panels:
                    panel.readout["text"] = "No data"
                return
        self.after(1000, self.poll)

    def destroy(self):
        self.log_file.close()
        self.charger.close()
        super().destroy()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--simulate", action="store_true", help="run without a charger")
    simulate = ap.parse_args().simulate
    try:
        transport = SimulatedTransport() if simulate else HidTransport()
        if simulate:
            transport.started[0] = time.monotonic()  # as if started on the charger
        charger = Charger(transport, read_only=True)
        info = charger.machine_info()
    except (DeviceError, OSError) as exc:
        raise SystemExit(str(exc))
    if info.core_type != p.D400_CORE_TYPE:
        raise SystemExit(f"Model ID {info.core_type!r} is not a D400.")
    LOG_DIR.mkdir(exist_ok=True)
    prefix = "simulated" if simulate else "monitor"
    path = LOG_DIR / f"{prefix}_{datetime.now():%Y%m%d_%H%M%S}.csv"
    Monitor(charger, info, path, simulate).mainloop()


if __name__ == "__main__":
    main()
