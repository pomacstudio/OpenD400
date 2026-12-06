"""Two-channel monitor and control window for the SkyRC D400."""
import argparse
import csv
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import protocol as p
from .device import Charger, DeviceError, HidTransport, SimulatedTransport

SERIES = (("Voltage (V)", "#1565c0"), ("Current (A)", "#c62828"),
          ("Capacity (mAh)", "#2e7d32"), ("Charger temp (°C)", "#ef6c00"))


class Channel(ttk.Frame):
    def __init__(self, parent, app, port):
        super().__init__(parent, padding=8)
        self.app, self.port = app, port
        self.log = []
        form = ttk.Frame(self)
        form.pack(side="left", fill="y")

        self.battery = ttk.Combobox(form, values=p.BATTERY_TYPES, state="readonly", width=12)
        self.mode = ttk.Combobox(form, state="readonly", width=12)
        self.cells = tk.StringVar(value="2")
        self.charge = tk.StringVar(value="1.0")
        self.discharge = tk.StringVar(value="1.0")
        self.cycles = tk.StringVar(value="1")
        self.cutoff = tk.StringVar()
        rows = (("Battery", self.battery), ("Mode", self.mode),
                ("Cells", ttk.Entry(form, textvariable=self.cells, width=14)),
                ("Charge A", ttk.Entry(form, textvariable=self.charge, width=14)),
                ("Discharge A", ttk.Entry(form, textvariable=self.discharge, width=14)),
                ("Cycles", ttk.Entry(form, textvariable=self.cycles, width=14)),
                ("Cut-off V/cell", ttk.Entry(form, textvariable=self.cutoff, width=14)))
        for row, (label, widget) in enumerate(rows):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=2)
            widget.grid(row=row, column=1, pady=2)
        self.battery.current(0)
        self.battery.bind("<<ComboboxSelected>>", lambda _e: self.battery_changed())
        self.battery_changed()

        ttk.Button(form, text="Start", command=self.start).grid(row=7, column=0, pady=6)
        ttk.Button(form, text="Stop", command=self.stop).grid(row=7, column=1, pady=6)
        ttk.Button(form, text="Export CSV", command=self.export).grid(row=8, columnspan=2)
        self.readout = ttk.Label(form, text="Idle", justify="left", font=("Menlo", 11))
        self.readout.grid(row=9, columnspan=2, sticky="w", pady=8)

        self.canvas = tk.Canvas(self, width=640, height=420, background="white")
        self.canvas.pack(side="left", fill="both", expand=True, padx=(8, 0))

    def battery_changed(self):
        t = self.battery.current()
        self.mode["values"] = p.MODES[t]
        self.mode.current(len(p.MODES[t]) - 1 if t < 4 else 0)
        self.cells.set("2" if t < 4 else "1")
        self.cutoff.set(f"{p.CUT_MV_PER_CELL[t] / 1000:.2f}")

    def settings(self):
        s = p.ChargeSettings(
            battery_type=self.battery.current(), cells=int(self.cells.get()),
            mode=self.mode.current(), charge_ma=round(float(self.charge.get()) * 1000),
            discharge_ma=round(float(self.discharge.get()) * 1000),
            cycles=int(self.cycles.get()),
            cut_mv_per_cell=round(float(self.cutoff.get()) * 1000))
        s.validate()
        return s

    def start(self):
        try:
            s = self.settings()
        except ValueError as exc:
            messagebox.showerror("Check settings", str(exc))
            return
        live = None

        def read(charger):
            nonlocal live
            live = charger.realtime(self.port)

        if not self.app.call(read):
            return
        problem = p.start_problem(s, live)
        if problem:
            messagebox.showerror("Not started", problem)
            return
        detected = (f"Balance port reads {live.cell_count} cells." if live.cell_count
                    else "No balance lead detected: cell count NOT checked.")
        summary = (f"Channel {'AB'[self.port]}\n{s.cells}S {p.BATTERY_TYPES[s.battery_type]}, "
                   f"{self.mode.get()}\nCharge {s.charge_ma / 1000:g} A, "
                   f"discharge {s.discharge_ma / 1000:g} A\n"
                   f"Discharge cut-off {s.cut_mv / 1000:.2f} V per cell "
                   f"({s.cut_mv * s.cells / 1000:.2f} V pack)\n{detected}\n\n"
                   "Does this match the connected battery?")
        if messagebox.askyesno("Confirm start", summary):
            if self.app.call(lambda c: c.start(self.port, s)):
                self.log = []

    def stop(self):
        self.app.call(lambda c: c.stop(self.port))

    def update_reading(self, r):
        lines = [p.status_text(r.status)]
        # While idle the charger repeats old session values, so they are hidden.
        if r.status != 0:
            lines += [
                f"Time     {r.seconds // 3600:02}:{r.seconds // 60 % 60:02}:{r.seconds % 60:02}",
                f"Voltage  {r.millivolts / 1000:.3f} V",
                f"Current  {r.milliamps / 1000:.2f} A",
                f"Capacity {r.mah} mAh",
            ]
        lines.append(f"Charger  {r.charger_temp_c} °C")
        if r.probe_temp_c:
            lines.append(f"Probe    {r.probe_temp_c} °C")
        lines += [f"Cell {i}   {v / 1000:.3f} V" for i, v in enumerate(r.cell_mv, 1) if v]
        if r.cell_count:
            lines.append(f"Cell sum {sum(r.cell_mv) / 1000:.3f} V")
        self.readout["text"] = "\n".join(lines)
        if r.status in p.STATUS_WORKING:
            if self.log and r.seconds < self.log[-1][0]:
                self.log = []  # a new session was started
            self.log.append((r.seconds, r.millivolts / 1000, r.milliamps / 1000,
                             r.mah, r.charger_temp_c, *(v / 1000 for v in r.cell_mv)))
            self.draw()

    def draw(self):
        c = self.canvas
        c.delete("all")
        if len(self.log) < 2:
            return
        w, h = c.winfo_width(), c.winfo_height() / len(SERIES)
        t0, t1 = self.log[0][0], max(self.log[-1][0], self.log[0][0] + 1)
        for n, (title, colour) in enumerate(SERIES):
            values = [row[n + 1] for row in self.log]
            low, high = min(values), max(values)
            span = (high - low) or 1
            top = n * h
            points = []
            for row, v in zip(self.log, values):
                points += [8 + (w - 16) * (row[0] - t0) / (t1 - t0),
                           top + h - 8 - (h - 28) * (v - low) / span]
            c.create_line(*points, fill=colour, width=2)
            c.create_text(8, top + 4, anchor="nw", fill=colour,
                          text=f"{title}: {values[-1]:g}  (min {low:g}, max {high:g})")

    def export(self):
        if not self.log:
            messagebox.showinfo("Export", "No data recorded yet.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv",
                                            initialfile=f"channel_{'AB'[self.port]}.csv")
        if path:
            with open(path, "w", newline="") as f:
                out = csv.writer(f)
                out.writerow(["seconds", "volts", "amps", "mah", "charger_temp_c"]
                             + [f"cell{i}_v" for i in range(1, 8)])
                out.writerows(self.log)


class App(tk.Tk):
    def __init__(self, simulate=False):
        super().__init__()
        self.title("OpenD400 control (experimental)" + (" (SIMULATOR)" if simulate else ""))
        self.simulate = simulate
        self.charger = None
        bar = ttk.Frame(self, padding=8)
        bar.pack(fill="x")
        ttk.Button(bar, text="Connect", command=self.connect).pack(side="left")
        self.state_label = ttk.Label(bar, text="Not connected")
        self.state_label.pack(side="left", padx=8)
        book = ttk.Notebook(self)
        book.pack(fill="both", expand=True)
        self.channels = [Channel(book, self, port) for port in (0, 1)]
        for ch in self.channels:
            book.add(ch, text=f"Channel {'AB'[ch.port]}")
        self.after(1000, self.poll)

    def connect(self):
        self.disconnect("Not connected")
        try:
            charger = Charger(SimulatedTransport() if self.simulate else HidTransport())
            info = charger.machine_info()
        except (DeviceError, OSError) as exc:
            messagebox.showerror("Connect", str(exc))
            return
        if info.core_type != p.D400_CORE_TYPE:
            charger.close()
            messagebox.showerror(
                "Connect", f"Model ID {info.core_type!r} is not a D400; refusing to control it.")
            return
        self.charger = charger
        self.state_label["text"] = f"D400 connected, firmware {info.software_version:.2f}"

    def disconnect(self, text):
        if self.charger:
            self.charger.close()
            self.charger = None
        for ch in self.channels:
            ch.readout["text"] = "No data"
        self.state_label["text"] = text

    def call(self, action):
        if not self.charger:
            messagebox.showerror("Not connected", "Connect to the charger first.")
            return False
        try:
            action(self.charger)
            return True
        except (DeviceError, OSError, ValueError) as exc:
            messagebox.showerror("Charger", f"{exc}\n\nCheck the charger's own screen.")
            return False

    def poll(self):
        # Replies arrive within milliseconds, so polling on the UI thread is acceptable.
        for ch in self.channels:
            if self.charger:
                try:
                    ch.update_reading(self.charger.realtime(ch.port))
                except (DeviceError, OSError) as exc:
                    self.disconnect(f"Connection lost: {exc}. Check the charger.")
        self.after(1000, self.poll)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--simulate", action="store_true", help="run without a charger")
    App(ap.parse_args().simulate).mainloop()
