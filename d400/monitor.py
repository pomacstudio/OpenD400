"""OpenD400 watch-only window for the D400.

    python -m d400.monitor [--simulate]
    python -m d400.monitor --api myhost.local --token-file ~/.d400-token

Run charge, balance or discharge from the charger's own buttons. With the charger on this
computer this program sends read commands only, and every reading is appended to a CSV file
in logs/. The "Connection..." button switches to another computer running d400.api (for
example a Raspberry Pi; the choice is remembered). If that server was started with --allow-control, each channel also gets
the run settings (battery, action, cells, currents, discharge cut-off) with Start and Stop.
"""
import argparse
import csv
import math
import os
import queue
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

from . import protocol as p
from . import settings
from .client import ApiClient, ApiError, normalise_url, reading_from_dict
from .device import Charger, DeviceError, HidTransport, SimulatedTransport
from .record import HEADER, csv_row, spread_mv
from .runs import start_request
from .startform import StartForm

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
CELL_COLOURS = ("#1565c0", "#c62828", "#2e7d32", "#ef6c00", "#6a1b9a", "#00838f", "#5d4037")
MAX_FAILURES = 5
MARGIN_LEFT, MARGIN_RIGHT, MARGIN_TOP, MARGIN_BOTTOM = 66, 16, 18, 18
TIME_STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400)
SMALL_FONT = ("Helvetica", 10)
INK = "black"  # the canvas is white; the system default is white in Dark mode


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
    def __init__(self, parent, port, app):
        super().__init__(parent, padding=8)
        self.samples = []  # Realtime readings taken while the channel was not idle
        self.latest = None  # newest reading, idle or not
        side = ttk.Frame(self)
        side.pack(side="left", fill="y")
        self.readout = ttk.Label(side, text="No data", justify="left",
                                 font=("Menlo", 12), width=24, anchor="nw")
        self.readout.pack(side="top", anchor="nw")
        # Shown only when the server allows control.
        self.controls = StartForm(side, port, lambda: self.latest, app.begin_start, app.stop_run)
        self.control_shown = False
        self.canvas = tk.Canvas(self, width=760, height=760, background="white")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self.draw())

    def set_control(self, on):
        if on and not self.control_shown:
            self.controls.pack(side="top", anchor="nw", pady=10)
        elif not on and self.control_shown:
            self.controls.pack_forget()
        self.control_shown = on

    def update_reading(self, r):
        self.latest = r
        self.controls.start_button["state"] = ("disabled" if r.status in p.STATUS_WORKING
                                               else "normal")
        idle = r.status == 0
        lines = [r.state or p.status_text(r.status), ""]
        if not idle:
            lines += [
                f"Time     {r.seconds // 3600:02}:{r.seconds // 60 % 60:02}:{r.seconds % 60:02}",
                f"Voltage  {r.millivolts / 1000:.3f} V",
                f"Current  {r.milliamps / 1000:.2f} A",
                f"Capacity {r.mah} mAh",
            ]
            if r.remaining_s is not None:
                lines.append(f"Left     ~{clock(r.remaining_s)} to {r.remaining_to}")
        lines.append(f"Charger  {r.charger_temp_c} °C")
        if r.probe_temp_c:
            lines.append(f"Probe    {r.probe_temp_c} °C")
        lines.append("")
        lines += [f"Cell {i}   {v / 1000:.3f} V" for i, v in enumerate(r.cell_mv, 1) if v]
        if r.cell_count:
            lines += [f"Cell sum {sum(r.cell_mv) / 1000:.3f} V",
                      f"Spread   {spread_mv(r.cell_mv)} mV"]
        self.readout["text"] = "\n".join(lines)
        if r.status in p.STATUS_WORKING:  # finished and idle readings repeat old values
            self.add(r)
            self.draw()

    def add(self, r):
        if self.samples and r.seconds < self.samples[-1].seconds:
            self.samples = []  # the charger started a new session
        self.samples.append(r)

    def load(self, readings):
        """Replace the graphs with earlier readings (those the server kept while we were away)."""
        self.samples = []
        for r in readings:
            self.add(r)
        self.draw()

    def reset(self):
        self.samples = []
        self.latest = None
        self.set_control(False)
        self.readout["text"] = "No data"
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


class SourceError(Exception):
    """A reading source is unavailable right now. The message is shown to the user."""


class LocalSource:
    """The charger on this computer's USB port, or the simulator."""

    def __init__(self, simulate=False):
        self.simulate = simulate
        self.suffix = " SIMULATOR" if simulate else ""
        self.label = "the simulator" if simulate else "the charger on USB"
        self.charger = self.log_file = self.log = None

    def open(self):
        try:
            transport = SimulatedTransport() if self.simulate else HidTransport()
        except (DeviceError, OSError) as exc:
            raise SourceError(str(exc)) from exc
        if self.simulate:
            transport.started[0] = time.monotonic()  # as if started on the charger
        charger = Charger(transport, read_only=True)
        try:
            info = charger.machine_info()
            if info.core_type != p.D400_CORE_TYPE:
                raise SourceError(f"Model ID {info.core_type!r} is not a D400.")
        except (DeviceError, OSError) as exc:
            charger.close()
            raise SourceError(str(exc)) from exc
        except SourceError:
            charger.close()
            raise
        LOG_DIR.mkdir(exist_ok=True)
        prefix = "simulated" if self.simulate else "monitor"
        path = LOG_DIR / f"{prefix}_{datetime.now():%Y%m%d_%H%M%S}.csv"
        self.log_file = open(path, "w", newline="")
        self.log = csv.writer(self.log_file)
        self.log.writerow(HEADER)
        self.charger = charger
        return f"Firmware {info.software_version:.2f}. Read only. Logging to {path.name}"

    def history(self):
        return None

    def read(self):
        readings = []
        try:
            for port in (0, 1):
                raw = self.charger.realtime_raw(port)
                r = p.parse_realtime(raw)
                self.log.writerow(csv_row(r, raw, datetime.now().isoformat(timespec="seconds")))
                readings.append(r)
            self.log_file.flush()
        except (DeviceError, OSError) as exc:
            raise SourceError(f"Read failed: {exc}") from exc
        return readings

    def close(self):
        charger, log_file = self.charger, self.log_file
        self.charger = self.log_file = self.log = None
        for closer in (log_file and log_file.close, charger and charger.close):
            if closer:
                try:
                    closer()
                except OSError:
                    pass


class RemoteSource:
    """Another computer running d400.api (for example a Raspberry Pi). It does the logging."""

    def __init__(self, url, token):
        self.client = ApiClient(url, token)
        self.suffix = f" via {url.split('://', 1)[-1]}"
        self.label = url
        self.control = None  # whether the server allows start and stop; known after the first reading
        self.last_start = [None, None]  # settings of the last start the server carried out

    def _channels(self):
        try:
            status = self.client.status()
        except ApiError as exc:
            raise SourceError(str(exc)) from exc
        if not status["connected"]:
            raise SourceError("The server is reachable but cannot see the charger: "
                              + (status["error"] or "unknown reason"))
        if not all(status["channels"]):
            raise SourceError("The server has no reading yet.")
        self.control = bool(status.get("control"))
        self.last_start = status.get("last_start") or [None, None]
        return status

    def open(self):
        status = self._channels()
        return (f"Firmware {status['firmware']:.2f}. "
                f"Reading from {self.label}; the server keeps the log.")

    def history(self):
        """Readings from while a run was going that the server still remembers, per channel, oldest first."""
        try:
            return [[reading_from_dict(e) for e in self.client.history(port) if e["seconds"] is not None]
                    for port in (0, 1)]
        except ApiError as exc:
            raise SourceError(str(exc)) from exc

    def read(self):
        return [reading_from_dict(c) for c in self._channels()["channels"]]

    def close(self):
        pass


class Worker(threading.Thread):
    """Reads one source once a second off the window's thread, reconnecting as needed.

    Messages for the window: ("open", text, history, last_start), ("data", readings, control),
    ("error", message, lost). `control` is None when the source cannot be controlled.
    """

    def __init__(self, source):
        super().__init__(daemon=True, name="monitor-reader")
        self.source, self.out, self.halt = source, queue.Queue(), threading.Event()

    def run(self):
        opened, failures = False, 0
        while not self.halt.is_set():
            try:
                if not opened:
                    text = self.source.open()
                    opened, failures = True, 0
                    self.out.put(("open", text, self.source.history(),
                                  getattr(self.source, "last_start", None)))
                self.out.put(("data", self.source.read(), getattr(self.source, "control", None)))
                failures = 0
            except Exception as exc:  # SourceError, or anything unexpected: show it, retry
                failures += 1
                if opened and failures >= MAX_FAILURES:
                    self.source.close()
                    opened = False
                self.out.put(("error", str(exc) or type(exc).__name__, not opened))
            self.halt.wait(1.0 if opened else 3.0)
        self.source.close()


def source_from_settings(saved):
    if saved["mode"] == "api":
        return RemoteSource(normalise_url(saved["url"]), saved["token"])
    return LocalSource()


class ConnectionDialog(tk.Toplevel):
    """Choose between the charger on USB and another computer's API, and test it."""

    def __init__(self, parent, saved, apply):
        super().__init__(parent)
        self.title("Connection")
        self.transient(parent)
        self.resizable(False, False)
        self.apply = apply
        self.mode = tk.StringVar(value=saved["mode"])
        self.url = tk.StringVar(value=saved["url"])
        self.token = tk.StringVar(value=saved["token"])
        body = ttk.Frame(self, padding=14)
        body.pack(fill="both", expand=True)
        for row, (value, text) in enumerate((("usb", "Charger on this computer (USB)"),
                                             ("api", "Another computer running the OpenD400 API"))):
            ttk.Radiobutton(body, text=text, value=value, variable=self.mode,
                            command=self.refresh).grid(row=row, column=0, columnspan=2,
                                                       sticky="w", pady=2)
        ttk.Label(body, text="Address").grid(row=2, column=0, sticky="e", padx=(24, 6), pady=(10, 2))
        self.url_entry = ttk.Entry(body, textvariable=self.url, width=34)
        self.url_entry.grid(row=2, column=1, sticky="w", pady=(10, 2))
        ttk.Label(body, text="Token").grid(row=3, column=0, sticky="e", padx=(24, 6), pady=2)
        self.token_entry = ttk.Entry(body, textvariable=self.token, width=34, show="•")
        self.token_entry.grid(row=3, column=1, sticky="w", pady=2)
        ttk.Label(body, justify="left", foreground="gray",
                  text="Address: a host name or IP address, such as myhost.local or 192.168.1.20\n"
                       "(port 8400 if you leave it out).\n"
                       "Token: the one that computer's API was started with.\n"
                       "The token is saved in ~/.opend400/config.json, readable by you only."
                  ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 4))
        self.result = ttk.Label(body, text="", wraplength=420, justify="left")
        self.result.grid(row=5, column=0, columnspan=2, sticky="w", pady=4)
        buttons = ttk.Frame(body)
        buttons.grid(row=6, column=0, columnspan=2, sticky="e", pady=(8, 0))
        self.test_button = ttk.Button(buttons, text="Test", command=self.test)
        self.test_button.pack(side="left", padx=4)
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="left", padx=4)
        ttk.Button(buttons, text="Save and connect", command=self.save).pack(side="left", padx=4)
        self.bind("<Escape>", lambda _e: self.destroy())
        self.refresh()
        self.grab_set()

    def refresh(self):
        state = "normal" if self.mode.get() == "api" else "disabled"
        for widget in (self.url_entry, self.token_entry, self.test_button):
            widget.configure(state=state)

    def _client(self):
        return ApiClient(normalise_url(self.url.get()), self.token.get().strip())

    def test(self):
        try:
            client = self._client()
        except ValueError as exc:
            self.result["text"] = str(exc)
            return
        self.result["text"] = "Testing..."
        box = []

        def work():
            try:
                box.append(client.status())
            except ApiError as exc:
                box.append(str(exc))

        threading.Thread(target=work, daemon=True).start()
        self.after(100, lambda: self._finish_test(box))

    def _finish_test(self, box):
        if not self.winfo_exists():
            return
        if not box:
            self.after(100, lambda: self._finish_test(box))
            return
        answer = box[0]
        if isinstance(answer, str):
            self.result["text"] = answer
        elif not answer["connected"]:
            self.result["text"] = ("Reached the server, but it cannot see the charger: "
                                   + (answer["error"] or "unknown reason"))
        else:
            self.result["text"] = f"Connected. Charger firmware {answer['firmware']:.2f}."

    def save(self):
        chosen = {"mode": self.mode.get(), "url": self.url.get().strip(),
                  "token": self.token.get().strip()}
        if chosen["mode"] == "api":
            try:
                chosen["url"] = normalise_url(chosen["url"])
            except ValueError as exc:
                self.result["text"] = str(exc)
                return
        self.apply(chosen)
        self.destroy()


class Monitor(tk.Tk):
    def __init__(self, source):
        super().__init__()
        top = ttk.Frame(self)
        top.pack(fill="x")
        self.status = ttk.Label(top, padding=8, wraplength=720)
        self.status.pack(side="left", fill="x", expand=True)
        ttk.Button(top, text="Connection…", command=self.open_connection).pack(side="right", padx=8)
        book = ttk.Notebook(self)
        book.pack(fill="both", expand=True)
        self.panels = [Panel(book, port, self) for port in (0, 1)]
        for name, panel in zip("AB", self.panels):
            book.add(panel, text=f"Channel {name}")
        self.worker = None
        self.connected = ""
        self.control = None
        self.notice, self.notice_until = "", 0.0
        self.set_source(source)
        self.after(200, self.drain)

    def set_source(self, source):
        if self.worker:
            self.worker.halt.set()  # it closes its own source when it notices
        for panel in self.panels:
            panel.reset()
        self.control = None
        self.notice = ""
        self.title("OpenD400 monitor (read only)" + source.suffix)
        self.status["text"] = f"Connecting to {source.label}..."
        self.worker = Worker(source)
        self.worker.start()

    def open_connection(self):
        ConnectionDialog(self, settings.load(), self.change_connection)

    def change_connection(self, chosen):
        try:
            settings.save(chosen)
        except OSError as exc:
            self.status["text"] = f"Could not save the connection settings: {exc}"
        self.set_source(source_from_settings(chosen))

    def drain(self):
        try:
            while True:
                kind, *args = self.worker.out.get_nowait()
                getattr(self, "on_" + kind)(*args)
        except queue.Empty:
            pass
        self.after(200, self.drain)

    def on_open(self, text, history, last_start):
        self.connected = text
        self.status["text"] = text
        for panel, entry in zip(self.panels, last_start or ()):
            if entry:  # the form starts from what was last started, not from the defaults
                panel.controls.prefill(entry.get("request"))
        if history:
            for panel, readings in zip(self.panels, history):
                panel.load(readings)

    def on_data(self, readings, control):
        if control != self.control:
            self.control = control
            self.title("OpenD400 monitor (" + ("CONTROL ENABLED" if control else "read only") + ")"
                       + self.worker.source.suffix)
        for panel, r in zip(self.panels, readings):
            panel.set_control(bool(control))
            panel.update_reading(r)
        self.show_status()

    def show_status(self):
        if self.notice and time.monotonic() < self.notice_until:
            self.status["text"] = self.notice
            return
        note = {None: "", True: " Control is enabled on the server.", False: " Read only."}[self.control]
        self.status["text"] = self.connected + note

    # --- control (only through a server that allows it) ---------------------------
    def begin_start(self, port, settings, skip_cell_check):
        if not self.control:
            return
        body = start_request(settings, skip_cell_check)
        self.send(f"Channel {'AB'[port]}: start sent.", lambda client: client.start(port, body))

    def stop_run(self, port):
        if self.control:
            self.send(f"Channel {'AB'[port]}: stop sent.", lambda client: client.stop(port))

    def send(self, done_text, action):
        """Run `action(client)` off the window's thread and report what the server answered."""
        source = self.worker.source
        box = []

        def work():
            try:
                box.append(action(source.client))
            except ApiError as exc:
                box.append(exc)

        threading.Thread(target=work, daemon=True).start()
        self.after(100, lambda: self._sent(box, done_text))

    def _sent(self, box, done_text):
        if not box:
            self.after(100, lambda: self._sent(box, done_text))
            return
        if isinstance(box[0], ApiError):
            messagebox.showerror("Not done", f"{box[0]}\n\nCheck the charger's own screen.",
                                 parent=self)
        else:
            self.notice, self.notice_until = done_text + " Check the charger's screen.", time.monotonic() + 8
            self.show_status()

    def on_error(self, message, lost):
        if lost:
            self.control = None
            for panel in self.panels:
                panel.set_control(False)
            self.status["text"] = f"{message} Trying again every few seconds."
            for panel in self.panels:
                panel.readout["text"] = "No data"
        else:
            self.status["text"] = message

    def destroy(self):
        if self.worker:
            self.worker.halt.set()
            self.worker.join(timeout=2)
        super().destroy()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--simulate", action="store_true", help="run without a charger")
    ap.add_argument("--api", metavar="ADDRESS",
                    help="read from another computer running d400.api, e.g. myhost.local")
    ap.add_argument("--token-file", help="file holding the API token (with --api)")
    args = ap.parse_args()
    if args.simulate and args.api:
        ap.error("--simulate and --api cannot be combined")
    saved = settings.load()
    try:
        if args.simulate:
            source = LocalSource(simulate=True)
        elif args.api:
            token = (Path(args.token_file).expanduser().read_text().strip() if args.token_file
                     else os.environ.get("D400_API_TOKEN") or saved["token"])
            source = RemoteSource(normalise_url(args.api), token)
        else:
            source = source_from_settings(saved)
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc))
    Monitor(source).mainloop()


if __name__ == "__main__":
    main()
