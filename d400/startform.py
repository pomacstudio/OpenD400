"""The run settings shown in each channel of the monitor window (when the server allows control)."""
import tkinter as tk
from tkinter import messagebox, ttk

from . import protocol as p
from .runs import start_summary


class StartForm(ttk.Frame):
    """Battery, action, cells, currents and discharge cut-off, with Start and Stop.

    Start checks the values, asks for confirmation, then calls `begin(port, settings,
    skip_cell_check)`. Stop calls `stop(port)`. `live()` returns the channel's latest
    reading, or None.
    """

    def __init__(self, parent, port, live, begin, stop):
        super().__init__(parent)
        self.port, self.live, self.begin, self.stop = port, live, begin, stop
        self.battery = ttk.Combobox(self, values=p.BATTERY_TYPES, state="readonly", width=12)
        self.mode = ttk.Combobox(self, state="readonly", width=12)
        self.vars = {name: tk.StringVar() for name in ("cells", "charge", "discharge",
                                                       "cycles", "cutoff")}
        rows = (("Battery", self.battery), ("Action", self.mode),
                ("Cells", ttk.Entry(self, textvariable=self.vars["cells"], width=14)),
                ("Charge A", ttk.Entry(self, textvariable=self.vars["charge"], width=14)),
                ("Discharge A", ttk.Entry(self, textvariable=self.vars["discharge"], width=14)),
                ("Cycles", ttk.Entry(self, textvariable=self.vars["cycles"], width=14)),
                ("Cut-off V/cell", ttk.Entry(self, textvariable=self.vars["cutoff"], width=14)))
        for row, (label, widget) in enumerate(rows):
            ttk.Label(self, text=label).grid(row=row, column=0, sticky="w", pady=2, padx=(0, 8))
            widget.grid(row=row, column=1, pady=2, sticky="w")
        self.range = ttk.Label(self, foreground="gray", justify="left", wraplength=250)
        self.range.grid(row=7, column=0, columnspan=2, sticky="w", pady=(4, 2))
        ttk.Label(self, foreground="gray", justify="left", wraplength=250,
                  text="The cut-off is sent with Start. To change it, stop and start again."
                  ).grid(row=8, column=0, columnspan=2, sticky="w")
        buttons = ttk.Frame(self)
        buttons.grid(row=9, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.start_button = ttk.Button(buttons, text="Start", command=self.submit)
        self.start_button.pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="Stop", command=lambda: self.stop(self.port)).pack(side="left")
        self.dirty = False  # becomes True when you change something, so we never overwrite it
        self.battery.bind("<<ComboboxSelected>>", lambda _e: self.battery_changed())
        self.battery.bind("<<ComboboxSelected>>", lambda _e: self._touch(), add="+")
        self.mode.bind("<<ComboboxSelected>>", lambda _e: self._touch())
        for var in self.vars.values():
            var.trace_add("write", lambda *_: self._touch())
        self.battery.current(0)
        self.battery_changed()
        self.dirty = False

    def _touch(self):
        self.dirty = True

    def prefill(self, request):
        """Fill the form from a start request the server remembers (see runs.start_request).

        Does nothing if you have already changed the form, or the request does not fit.
        """
        if self.dirty or not request:
            return
        try:
            kind = [t.lower() for t in p.BATTERY_TYPES].index(str(request["battery"]).lower())
            mode = p.MODES[kind].index(str(request["mode"]).upper())
            values = {"cells": str(int(request["cells"])),
                      "charge": f"{float(request['charge_a']):.1f}",
                      "discharge": f"{float(request['discharge_a']):.1f}",
                      "cycles": str(int(request.get("cycles", 1))),
                      "cutoff": f"{float(request['cut_off_v_per_cell']):.2f}"}
        except (KeyError, ValueError, TypeError):
            return
        self.battery.current(kind)
        self.battery_changed()
        self.mode.current(mode)
        for name, text in values.items():
            self.vars[name].set(text)
        self.dirty = False

    def battery_changed(self):
        t = self.battery.current()
        self.mode["values"] = p.MODES[t]
        self.mode.current(len(p.MODES[t]) - 1 if t < 4 else 0)
        self.vars["cells"].set("2" if t < 4 else "1")
        self.vars["charge"].set("1.0")
        self.vars["discharge"].set("1.0")
        self.vars["cycles"].set("1")
        self.vars["cutoff"].set(f"{p.CUT_MV_PER_CELL[t] / 1000:.2f}")
        low, high = p.MIN_CUT_MV_PER_CELL[t], p.END_MV_PER_CELL[t] - 100
        self.range["text"] = (f"Cut-off {low / 1000:.2f} to {high / 1000:.2f} V per cell. "
                              f"Up to {p.MAX_CELLS[t]} cells, charge {p.MAX_CHARGE_MA / 1000:g} A "
                              f"and discharge {p.MAX_DISCHARGE_MA / 1000:g} A at most.")

    def settings(self):
        v = {name: var.get().strip() for name, var in self.vars.items()}
        try:
            s = p.ChargeSettings(
                battery_type=self.battery.current(), cells=int(v["cells"]),
                mode=self.mode.current(), charge_ma=round(float(v["charge"]) * 1000),
                discharge_ma=round(float(v["discharge"]) * 1000), cycles=int(v["cycles"]),
                cut_mv_per_cell=round(float(v["cutoff"]) * 1000))
        except ValueError:
            raise ValueError("Cells and cycles must be whole numbers; currents and the "
                             "cut-off must be numbers.") from None
        s.validate()
        return s

    def submit(self):
        window = self.winfo_toplevel()
        try:
            s = self.settings()
        except ValueError as exc:
            messagebox.showerror("Check the settings", str(exc), parent=window)
            return
        text, unchecked = start_summary(self.port, s, self.live())
        if messagebox.askyesno("Confirm start", text, parent=window):
            self.begin(self.port, s, unchecked)
