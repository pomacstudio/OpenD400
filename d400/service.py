"""Background poller and controller that owns the USB connection (used by d400.api)."""
import csv
import json
import logging
import math
import os
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from . import protocol as p
from .device import DeviceError
from .estimate import progress
from .record import HEADER, csv_row, spread_mv
from .runs import start_request

MAX_FAILURES = 3
log = logging.getLogger("d400.service")
HISTORY_SIZE = 21600     # readings kept per channel: six hours at one a second
RESTORE_FILES = 3        # newest log files read at startup to rebuild the history


class Refused(Exception):
    """A valid request that should not be carried out right now."""


class NotConnected(Exception):
    pass


def reading_dict(r, when, mode="", info=None):
    """JSON-friendly reading. While idle the charger repeats old values, so they are null.

    `mode` is the action this program started on the channel, and `info` the result of
    estimate.progress for it, if known (see Service)."""
    idle = r.status == 0
    info = info or {}
    return {
        "channel": "AB"[r.port],
        "time": when,
        "status": r.status,
        "state": p.status_text(r.status, mode, info.get("phase", "")),
        "phase": info.get("phase") or None,
        "remaining_s": info.get("remaining_s"),
        "remaining_to": info.get("remaining_to") or None,
        "seconds": None if idle else r.seconds,
        "volts": None if idle else r.millivolts / 1000,
        "amps": None if idle else r.milliamps / 1000,
        "mah": None if idle else r.mah,
        "charger_temp_c": r.charger_temp_c,
        "probe_temp_c": r.probe_temp_c or None,
        "cell_count": r.cell_count,
        "cells_v": [v / 1000 if v else None for v in r.cell_mv],
        "cell_sum_v": round(sum(r.cell_mv) / 1000, 3) if r.cell_count else None,
        "cell_spread_mv": spread_mv(r.cell_mv),
    }


class Service:
    def __init__(self, connect, log_dir=None, history_size=HISTORY_SIZE, poll_s=1.0,
                 retry_s=5.0, idle_log_s=60.0):
        """`connect()` returns (Charger, MachineInfo) or raises DeviceError."""
        self._connect = connect
        self._poll_s, self._retry_s, self._idle_log_s = poll_s, retry_s, idle_log_s
        self._log_dir = Path(log_dir) if log_dir else None
        self._lock = threading.Lock()      # guards the state below
        self._control = threading.Lock()   # one start or stop at a time
        self._stop = threading.Event()
        self._thread = None
        self._charger = None
        self._log_file = self._log = None
        self._last_logged = [0.0, 0.0]
        self.firmware = None
        self.last_error = "Not connected yet"
        self.latest = [None, None]
        # Readings taken while a channel was running, as (time.time(), iso time, Realtime).
        # Kept for the graphs of the latest run; not for idle or finished time.
        self.history = [deque(maxlen=history_size), deque(maxlen=history_size)]
        # The settings of the last start this service carried out, per channel. The charger
        # cannot be asked for them, so they are kept here (and on disk) for the clients' forms.
        self.last_start = [None, None]

    # --- lifecycle -------------------------------------------------------
    def start_polling(self):
        self._load_last_start()
        self._restore()
        self._thread = threading.Thread(target=self._run, daemon=True, name="d400-poll")
        self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._drop_charger()
        if self._log_file:
            self._log_file.close()

    def _drop_charger(self):
        with self._lock:
            charger, self._charger = self._charger, None
        if charger:
            try:
                charger.close()
            except Exception:
                pass

    def _run(self):
        failures = 0
        while not self._stop.is_set():
            if self._charger is None:
                try:
                    charger, info = self._connect()
                except (DeviceError, OSError) as exc:
                    self.last_error = str(exc)
                    self._stop.wait(self._retry_s)
                    continue
                with self._lock:
                    self._charger, self.firmware, self.last_error = charger, info.software_version, ""
                failures = 0
            try:
                for port in (0, 1):
                    self._poll(port)
                failures = 0
            except (DeviceError, OSError) as exc:
                failures += 1
                self.last_error = str(exc)
                if failures >= MAX_FAILURES:
                    self._drop_charger()
            self._stop.wait(self._poll_s)

    def _poll(self, port):
        raw = self._charger.realtime_raw(port)
        r = p.parse_realtime(raw)
        when = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            request = self._started_request(port, r)
            info = progress(request, r, self._this_run(port)) if request else None
            self.latest[port] = reading_dict(r, when, (request or {}).get("mode", ""), info)
            if r.status in p.STATUS_WORKING:
                self.history[port].append((time.time(), when, r))
        self._record(port, r, raw, when)

    def _last_start_path(self):
        return self._log_dir / "last_start.json" if self._log_dir else None

    def _load_last_start(self):
        path = self._last_start_path()
        try:
            saved = json.loads(path.read_text()) if path else {}
        except (OSError, ValueError):
            return
        for port, name in enumerate("AB"):
            entry = saved.get(name) if isinstance(saved, dict) else None
            if isinstance(entry, dict) and isinstance(entry.get("request"), dict):
                self.last_start[port] = entry

    def _started_request(self, port, r):
        """The start request of the running session, if it began at our last Start; else None.

        The charger reports a charge and a balance alike, and not its settings, so only our own
        record can tell. A run begun with the charger's buttons has no matching Start.
        """
        entry = self.last_start[port]
        if not entry or r.status not in p.STATUS_WORKING:
            return None
        try:
            begun = datetime.fromisoformat(entry["time"])
            ours = abs((datetime.now() - begun).total_seconds() - r.seconds) < 120
            return entry["request"] if ours and isinstance(entry["request"], dict) else None
        except (KeyError, ValueError, TypeError):
            return None

    def _this_run(self, port, limit=900):
        """The newest readings of the current session, oldest first (caller holds the lock)."""
        run = []
        for _stamp, _when, x in reversed(self.history[port]):
            if run and x.seconds >= run[-1].seconds:
                break  # the session before this one
            run.append(x)
            if len(run) >= limit:
                break
        return run[::-1]

    def _remember_start(self, port, settings):
        self.last_start[port] = {"time": datetime.now().isoformat(timespec="seconds"),
                                 "request": start_request(settings)}
        path = self._last_start_path()
        if not path:
            return
        try:  # a failure to save must not turn a successful start into an error
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + ".tmp")
            temp.write_text(json.dumps({name: self.last_start[i]
                                        for i, name in enumerate("AB") if self.last_start[i]}))
            os.replace(temp, path)
        except OSError as exc:
            log.warning("could not save the last start settings: %s", exc)

    def _restore(self):
        """Refill the history from the newest log files, so a restart keeps the graphs."""
        if not self._log_dir or not self._log_dir.is_dir():
            return
        for path in sorted(self._log_dir.glob("api_*.csv"))[-RESTORE_FILES:]:
            try:
                with open(path, newline="") as f:
                    rows = list(csv.reader(f))[1:]
            except (OSError, csv.Error):
                continue
            for row in rows:
                try:  # a row cut short by a power failure is skipped
                    r = p.parse_realtime(bytes.fromhex(row[-1]))
                    stamp = datetime.fromisoformat(row[0]).timestamp()
                except (ValueError, IndexError):
                    continue
                if r.status in p.STATUS_WORKING and r.port in (0, 1):
                    self.history[r.port].append((stamp, row[0], r))

    def _record(self, port, r, raw, when):
        """Log every reading while a channel is active, otherwise once per idle_log_s."""
        if not self._log_dir:
            return
        now = time.monotonic()
        if r.status not in p.STATUS_WORKING and now - self._last_logged[port] < self._idle_log_s:
            return
        self._last_logged[port] = now
        if self._log is None:
            self._log_dir.mkdir(parents=True, exist_ok=True)
            path = self._log_dir / f"api_{datetime.now():%Y%m%d_%H%M%S}.csv"
            self._log_file = open(path, "w", newline="")
            self._log = csv.writer(self._log_file)
            self._log.writerow(HEADER)
        self._log.writerow(csv_row(r, raw, when))
        self._log_file.flush()

    # --- reading ---------------------------------------------------------
    def status(self):
        with self._lock:
            return {"connected": self._charger is not None, "firmware": self.firmware,
                    "error": self.last_error or None, "channels": list(self.latest),
                    "last_start": list(self.last_start)}

    def recent(self, port, minutes, max_points=None):
        """Readings of the last `minutes`, oldest first. With `max_points`, every n-th one
        (the newest is always included), so a long run stays quick to send."""
        cutoff = time.time() - minutes * 60
        with self._lock:
            chosen = [(when, r) for stamp, when, r in self.history[port] if stamp >= cutoff]
        if max_points and len(chosen) > max_points:
            stride = math.ceil(len(chosen) / max_points)
            thinned = chosen[::stride]
            if thinned[-1] is not chosen[-1]:
                thinned.append(chosen[-1])
            chosen = thinned
        return [reading_dict(r, when) for when, r in chosen]

    # --- control ---------------------------------------------------------
    def _require(self):
        with self._lock:
            if self._charger is None:
                raise NotConnected(self.last_error or "Charger not connected")
            return self._charger

    def start(self, port, settings, skip_cell_check=False):
        with self._control:
            charger = self._require()
            live = charger.realtime(port)
            problem = p.start_problem(settings, live)
            if problem:
                raise Refused(problem)
            if settings.battery_type < 4 and not live.cell_count and not skip_cell_check:
                raise Refused("No balance lead detected, so the cell count cannot be checked. "
                              "Connect it, or send skip_cell_check: true.")
            try:
                charger.start(port, settings)
            finally:
                self._log_replies("start", port, charger)
            self._remember_start(port, settings)

    def stop(self, port):
        with self._control:
            charger = self._require()
            try:
                charger.stop(port)
            finally:
                self._log_replies("stop", port, charger)

    @staticmethod
    def _log_replies(what, port, charger):
        """What the charger sent back is not yet understood, so keep it for study."""
        log.info("%s channel %s: charger sent back %s", what, "AB"[port],
                 [r[:34].hex(" ") for r in charger.last_replies] or "nothing")
