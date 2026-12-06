import json
import math
import threading
import time
import unittest
import urllib.error
import urllib.request

from d400 import protocol as p
from d400.api import Api, make_connect
from d400.service import Service

TOKEN = "x" * 24
GOOD = {"battery": "LiPo", "cells": 2, "mode": "DISCHARGE", "charge_a": 1.0, "discharge_a": 1.0}


class Running:
    """A simulated charger behind the real HTTP server, on a free local port."""

    def __init__(self, allow_control, token=TOKEN):
        self.service = Service(make_connect(True, allow_control), poll_s=0.05, retry_s=0.05)
        self.service.start_polling()
        self.server = Api(("127.0.0.1", 0), self.service, token, allow_control)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.token = token
        for _ in range(100):
            if self.service.status()["channels"][1]:
                break
            time.sleep(0.05)

    def call(self, method, path, body=None, token="default"):
        token = self.token if token == "default" else token
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}{path}",
                                     data=data, method=method)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as err:
            return err.code, json.load(err)

    def run_channel(self, port):
        """Make the simulated charger run `port`, and wait until a reading of it is kept."""
        self.service._charger._t.started[port] = time.monotonic()
        for _ in range(100):
            if self.service.history[port]:
                return
            time.sleep(0.05)

    def start_packets(self):
        return [x for x in self.service._charger._t.sent if x[3] == p.CMD_START]

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.service.close()


class ReadOnlyTests(unittest.TestCase):
    def setUp(self):
        self.api = Running(allow_control=False)
        self.addCleanup(self.api.close)

    def test_status_and_history(self):
        code, body = self.api.call("GET", "/status")
        self.assertEqual(code, 200)
        self.assertTrue(body["connected"] and not body["control"])
        a = body["channels"][0]
        self.assertEqual((a["channel"], a["state"], a["volts"], a["cell_count"]), ("A", "Idle", None, 2))
        code, body = self.api.call("GET", "/channels/b/history?minutes=5")
        self.assertEqual((code, body["readings"]), (200, []))  # idle time is not kept
        self.api.run_channel(1)
        code, body = self.api.call("GET", "/channels/b/history?minutes=5")
        self.assertEqual(code, 200)
        self.assertGreater(len(body["readings"]), 0)
        self.assertEqual(body["readings"][-1]["state"], "Charging")

    def test_token(self):
        self.assertEqual(self.api.call("GET", "/status", token=None)[0], 401)
        self.assertEqual(self.api.call("GET", "/status", token="wrong" * 6)[0], 401)
        self.assertEqual(self.api.call("GET", "/health", token=None)[0], 200)

    def test_control_is_refused_and_sends_nothing(self):
        self.assertEqual(self.api.call("POST", "/channels/A/start", GOOD)[0], 403)
        self.assertEqual(self.api.call("POST", "/channels/A/stop", {})[0], 403)
        self.assertEqual(self.api.start_packets(), [])

    def test_unknown_routes(self):
        self.assertEqual(self.api.call("GET", "/nothing")[0], 404)
        self.assertEqual(self.api.call("GET", "/channels/C/history")[0], 400)


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.api = Running(allow_control=True)
        self.addCleanup(self.api.close)

    def test_start_sends_the_cut_off(self):
        code, body = self.api.call("POST", "/channels/A/start", dict(GOOD, cut_off_v_per_cell=3.4))
        self.assertEqual((code, body["cut_off_v_pack"]), (200, 6.8))
        packet, = self.api.start_packets()
        self.assertEqual(int.from_bytes(packet[17:19], "big"), 6800)
        self.assertEqual(packet[5], 0)  # channel A

    def test_default_cut_off(self):
        self.api.call("POST", "/channels/B/start", GOOD)
        packet, = self.api.start_packets()
        self.assertEqual((int.from_bytes(packet[17:19], "big"), packet[5]), (6400, 1))

    def test_bad_requests_send_nothing(self):
        bad = [dict(GOOD, cut_off_v_per_cell=2.0), dict(GOOD, cut_off_v_per_cell=0),
               dict(GOOD, cut_off_v_per_cell="3.4"), dict(GOOD, cutoff=3.4),
               dict(GOOD, battery="Lead"), dict(GOOD, mode="CHARGE2"), dict(GOOD, cells=8),
               dict(GOOD, cells=True), dict(GOOD, charge_a=25), {k: v for k, v in GOOD.items() if k != "mode"},
               [1, 2]]
        for body in bad:
            with self.subTest(body):
                self.assertEqual(self.api.call("POST", "/channels/A/start", body)[0], 400)
        self.assertEqual(self.api.start_packets(), [])

    def test_cell_count_mismatch_is_refused(self):
        code, body = self.api.call("POST", "/channels/A/start", dict(GOOD, cells=4))
        self.assertEqual(code, 409)
        self.assertIn("reads 2", body["error"])
        self.assertEqual(self.api.start_packets(), [])

    def test_second_start_and_stop(self):
        self.assertEqual(self.api.call("POST", "/channels/A/start", GOOD)[0], 200)
        deadline = time.time() + 3
        while time.time() < deadline and self.api.call("GET", "/status")[1]["channels"][0]["state"] != "Charging":
            time.sleep(0.05)
        self.assertEqual(self.api.call("POST", "/channels/A/start", GOOD)[0], 409)
        self.assertEqual(self.api.call("POST", "/channels/A/stop", {})[0], 200)
        self.assertEqual(len(self.api.start_packets()), 1)

    def test_control_needs_the_token(self):
        self.assertEqual(self.api.call("POST", "/channels/A/start", GOOD, token=None)[0], 401)
        self.assertEqual(self.api.start_packets(), [])


if __name__ == "__main__":
    unittest.main()


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.api = Running(allow_control=False)
        self.addCleanup(self.api.close)
        self.url = f"http://127.0.0.1:{self.api.server.server_port}"

    def test_status_and_history_become_readings(self):
        from d400.client import ApiClient, reading_from_dict
        client = ApiClient(self.url, TOKEN)
        self.api.run_channel(0)
        status = client.status()
        self.assertTrue(status["connected"])
        readings = [reading_from_dict(c) for c in status["channels"]]
        self.assertEqual([r.port for r in readings], [0, 1])
        self.assertEqual(readings[0].cell_count, len([v for v in status["channels"][0]["cells_v"] if v]))
        self.assertTrue(client.history(0, 5))

    def test_reading_round_trip_is_exact(self):
        from d400.client import reading_from_dict
        from d400.service import reading_dict
        original = p.Realtime(1, 4, 125, 16807, 1230, 2872, 0, 31, [4204, 4206, 0, 0, 0, 0, 0])
        self.assertEqual(reading_from_dict(reading_dict(original, "t")), original)

    def test_wrong_token_and_no_server_give_readable_errors(self):
        from d400.client import ApiClient, ApiError
        with self.assertRaisesRegex(ApiError, "refused the token"):
            ApiClient(self.url, "wrong").status()
        with self.assertRaisesRegex(ApiError, "Cannot reach"):
            ApiClient("http://127.0.0.1:9", TOKEN, timeout=1).status()

    def test_remote_source_reads_two_channels(self):
        try:
            from d400.monitor import RemoteSource
        except ImportError:
            self.skipTest("Tkinter not available")
        source = RemoteSource(self.url, TOKEN)
        self.assertIn("Firmware", source.open())
        self.assertEqual(len(source.read()), 2)
        self.assertEqual(len(source.history()), 2)


class AddressAndSettingsTests(unittest.TestCase):
    def test_normalise_url(self):
        from d400.client import normalise_url
        self.assertEqual(normalise_url("d400pi.local"), "http://d400pi.local:8400")
        self.assertEqual(normalise_url(" 192.168.1.5:9000 "), "http://192.168.1.5:9000")
        self.assertEqual(normalise_url("https://pi.example/"), "https://pi.example:8400")
        for bad in ("", "   ", "ftp://pi", "pi:notaport", "http://"):
            with self.assertRaises(ValueError, msg=bad):
                normalise_url(bad)

    def test_settings_round_trip_and_privacy(self):
        import os
        import stat
        import tempfile
        from pathlib import Path
        from d400 import settings
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sub" / "config.json"
            self.assertEqual(settings.load(path), settings.DEFAULTS)
            settings.save({"mode": "api", "url": "http://pi:8400", "token": "secret" * 4}, path)
            self.assertEqual(settings.load(path)["token"], "secret" * 4)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            path.write_text('{"mode": "bogus", "url": 5}')
            self.assertEqual(settings.load(path), settings.DEFAULTS)
            path.write_text("not json")
            self.assertEqual(settings.load(path), settings.DEFAULTS)


class ClientControlTests(unittest.TestCase):
    def settings(self, **kw):
        return p.ChargeSettings(**dict(dict(battery_type=0, cells=2, mode=3, charge_ma=1000,
                                            discharge_ma=1500, cut_mv_per_cell=3450), **kw))

    def test_request_body_is_accepted_by_the_api_unchanged(self):
        from d400.api import parse_start
        from d400.runs import start_request
        s = self.settings(cycles=2)
        parsed, skip = parse_start(start_request(s, skip_cell_check=True))
        self.assertEqual((parsed, skip), (s, True))
        self.assertNotIn("skip_cell_check", start_request(s))
        self.assertEqual(start_request(s)["cut_off_v_per_cell"], 3.45)

    def test_start_and_stop_through_the_client(self):
        from d400.client import ApiClient
        from d400.runs import start_request
        api = Running(allow_control=True)
        self.addCleanup(api.close)
        client = ApiClient(f"http://127.0.0.1:{api.server.server_port}", TOKEN)
        s = self.settings()
        client.start(0, start_request(s))
        packet, = api.start_packets()
        self.assertEqual(int.from_bytes(packet[17:19], "big"), 3450 * 2)
        self.assertEqual(packet[5], 0)  # channel A
        client.stop(0)
        self.assertTrue(any(x[3] == p.CMD_STOP for x in api.service._charger._t.sent))

    def test_refusals_carry_the_pis_explanation(self):
        from d400.client import ApiClient, ApiError
        from d400.runs import start_request
        api = Running(allow_control=False)
        self.addCleanup(api.close)
        client = ApiClient(f"http://127.0.0.1:{api.server.server_port}", TOKEN)
        with self.assertRaisesRegex(ApiError, "control is disabled"):
            client.start(0, start_request(self.settings()))
        with self.assertRaisesRegex(ApiError, "control is disabled"):
            client.stop(0)

    def test_summary_flags_an_unchecked_cell_count(self):
        from d400.runs import start_summary
        s = self.settings()
        text, unchecked = start_summary(0, s, None)
        self.assertTrue(unchecked)
        self.assertIn("NOT be checked", text)
        self.assertIn("3.45 V per cell (6.90 V pack)", text)
        live = p.Realtime(0, 0, 0, 0, 0, 0, 0, 30, [4000, 4000, 0, 0, 0, 0, 0])
        text, unchecked = start_summary(0, s, live)
        self.assertFalse(unchecked)
        self.assertIn("reads 2 cells", text)
        _, unchecked = start_summary(0, self.settings(battery_type=4, cells=1, mode=1), None)
        self.assertFalse(unchecked)  # lead-acid has no balance port


class HistoryTests(unittest.TestCase):
    def reading(self, seconds, status=1):
        return p.Realtime(0, status, seconds, 3700 + seconds, 1000, seconds, 0, 30,
                          [3900, 3900, 0, 0, 0, 0, 0])

    def service(self, **kw):
        return Service(make_connect(True, False), poll_s=0.05, retry_s=0.05, **kw)

    def test_only_running_readings_are_kept_and_the_buffer_is_large(self):
        from d400.service import HISTORY_SIZE
        self.assertGreaterEqual(HISTORY_SIZE, 20000)
        service = self.service()
        self.addCleanup(service.close)
        service.start_polling()
        for _ in range(100):
            if service.status()["channels"][1]:
                break
            time.sleep(0.05)
        self.assertEqual(list(service.history[0]), [])  # idle: nothing kept

    def test_thinning_keeps_the_newest_reading(self):
        service = self.service()
        now = time.time()
        for n in range(1000):
            service.history[0].append((now - 1000 + n, f"t{n}", self.reading(n)))
        full = service.recent(0, 60)
        thin = service.recent(0, 60, max_points=100)
        self.assertEqual(len(full), 1000)
        self.assertLessEqual(len(thin), 101)
        self.assertEqual(thin[0]["seconds"], 0)
        self.assertEqual(thin[-1]["seconds"], 999)
        self.assertEqual([r["seconds"] for r in thin], sorted(r["seconds"] for r in thin))

    def test_history_survives_a_restart(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            first = self.service(log_dir=folder)
            first.start_polling()
            for _ in range(100):
                if first._charger:
                    break
                time.sleep(0.05)
            first._charger._t.started[0] = time.monotonic()
            time.sleep(1.0)
            first.close()
            kept = len(first.history[0])
            self.assertGreater(kept, 3)
            second = self.service(log_dir=folder)
            second._restore()  # what start_polling does first
            self.assertEqual(len(second.history[0]), kept)
            self.assertEqual(len(second.history[1]), 0)
            restored = second.recent(0, 5)
            self.assertEqual(restored[0]["state"], "Charging")
            self.assertEqual(restored[0]["cell_count"], 2)

    def test_restore_ignores_damaged_rows_and_missing_folders(self):
        import tempfile
        from pathlib import Path
        self.service(log_dir="/nonexistent/folder")._restore()
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "api_20260101_000000.csv").write_text(
                "time,channel,status\n2026-01-01T00:00:00,A,1\nbroken,row\n\n")
            service = self.service(log_dir=folder)
            service._restore()
            self.assertEqual(len(service.history[0]), 0)

    def test_finished_channel_is_logged_rarely(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            service = self.service(log_dir=folder)
            for second in range(5):  # five readings of a finished channel, a moment apart
                service._record(0, self.reading(second, status=4), b"\0" * 40, "t")
            rows = Path(next(Path(folder).glob("api_*.csv"))).read_text().splitlines()
            self.assertEqual(len(rows), 2)  # header and one row
            service._log_file.close()


class LastStartTests(unittest.TestCase):
    def settings(self, **kw):
        return p.ChargeSettings(**dict(dict(battery_type=0, cells=2, mode=3, charge_ma=1000,
                                            discharge_ma=1500, cut_mv_per_cell=3450), **kw))

    def running_service(self, folder):
        service = Service(make_connect(True, True), log_dir=folder, poll_s=0.05, retry_s=0.05)
        service.start_polling()
        self.addCleanup(service.close)
        for _ in range(100):
            if service.status()["channels"][1]:
                break
            time.sleep(0.05)
        return service

    def test_remembered_after_a_start_and_across_a_restart(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            service = self.running_service(folder)
            self.assertEqual(service.status()["last_start"], [None, None])
            service.start(0, self.settings(), skip_cell_check=True)
            entry = service.status()["last_start"][0]
            self.assertEqual(entry["request"]["cut_off_v_per_cell"], 3.45)
            self.assertEqual(entry["request"]["mode"], "DISCHARGE")
            self.assertNotIn("skip_cell_check", entry["request"])  # never remembered
            self.assertIsNone(service.status()["last_start"][1])
            service.close()
            again = Service(make_connect(True, True), log_dir=folder)
            again._load_last_start()  # what start_polling does first
            self.assertEqual(again.last_start, service.last_start)

    def test_a_refused_start_is_not_remembered(self):
        import tempfile
        from d400.service import Refused
        with tempfile.TemporaryDirectory() as folder:
            service = self.running_service(folder)
            service.start(0, self.settings())
            kept = service.status()["last_start"][0]
            with self.assertRaises(Refused):  # the simulated battery has 2 cells, not 4
                service.start(1, self.settings(cells=4))
            self.assertIsNone(service.status()["last_start"][1])
            self.assertEqual(service.status()["last_start"][0], kept)

    def test_damaged_file_is_ignored_and_status_works_without_a_log_folder(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "last_start.json").write_text("{not json")
            service = Service(make_connect(True, True), log_dir=folder)
            service._load_last_start()
            self.assertEqual(service.last_start, [None, None])
        bare = Service(make_connect(True, True))
        bare._remember_start(0, self.settings())  # no folder: memory only, no error
        self.assertEqual(bare.status()["last_start"][0]["request"]["cells"], 2)


class FormFieldsTests(unittest.TestCase):
    def test_each_action_uses_only_its_settings(self):
        from d400.runs import fields_for
        self.assertEqual(fields_for("CHARGE"), ("cells", "charge"))
        self.assertEqual(fields_for("BALANCE"), ("cells", "charge"))
        self.assertEqual(fields_for("DISCHARGE"), ("cells", "discharge", "cutoff"))
        self.assertIn("cycles", fields_for("CYCLE"))

    def test_confirmation_leaves_out_what_the_action_does_not_use(self):
        from d400.runs import start_summary
        s = p.ChargeSettings(battery_type=0, cells=2, mode=0, charge_ma=1000,
                             discharge_ma=1500, cut_mv_per_cell=3450)
        text = start_summary(0, s, None)[0]
        self.assertIn("Charge 1 A", text)
        self.assertNotIn("ischarge", text)
        s.mode = 3
        text = start_summary(0, s, None)[0]
        self.assertIn("Discharge 1.5 A", text)
        self.assertIn("cut-off 3.45", text)
        self.assertNotIn("Charge 1 A", text)

    def test_form_shows_only_used_fields_and_remembers_per_battery(self):
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
        except Exception:
            self.skipTest("no display")
        self.addCleanup(root.destroy)
        from d400.startform import StartForm
        sent = []
        form = StartForm(root, 0, lambda: None, lambda *a: sent.append(a), lambda port: None)
        form.pack()
        root.update()
        shown = lambda: {n for n, (_l, w) in form.rows.items() if w.winfo_ismapped()}
        form.mode.set("CHARGE")
        form.update_fields()
        root.update()
        self.assertEqual(shown(), {"battery", "mode", "cells", "charge"})
        form.mode.set("DISCHARGE")
        form.update_fields()
        root.update()
        self.assertEqual(shown(), {"battery", "mode", "cells", "discharge", "cutoff"})
        form.vars["cutoff"].set("3.50")
        messagebox.askyesno = lambda *a, **k: True
        form.submit()
        form.battery.current(4)
        form.battery_changed()
        form.battery.current(0)
        form.battery_changed()
        self.assertEqual((form.mode.get(), form.vars["cutoff"].get()), ("DISCHARGE", "3.50"))


class StateNameTests(unittest.TestCase):
    def test_names(self):
        self.assertEqual(p.status_text(1), "Charging")
        self.assertEqual(p.status_text(1, "CHARGE"), "Charging")
        self.assertEqual(p.status_text(1, "BALANCE"), "Balancing")
        self.assertEqual(p.status_text(2), "Discharging")
        self.assertEqual(p.status_text(2, "BALANCE"), "Discharging")
        self.assertEqual(p.status_text(0, "BALANCE"), "Idle")

    def test_balance_is_only_claimed_for_the_run_we_started(self):
        from datetime import datetime, timedelta
        from d400.service import Service, reading_dict
        service = Service(make_connect(True, True))
        service._remember_start(0, p.ChargeSettings(battery_type=0, cells=2, mode=4,
                                                    charge_ma=1000, cut_mv_per_cell=3200))
        live = p.Realtime(0, 1, 30, 8000, 1000, 5, 0, 20, [4000, 4000])
        self.assertEqual((service._started_request(0, live) or {}).get("mode"), "BALANCE")
        self.assertEqual(reading_dict(live, "t", "BALANCE")["state"], "Balancing")
        later = p.Realtime(0, 1, 30 + 600, 8000, 1000, 5, 0, 20, [4000, 4000])
        self.assertEqual(service._started_request(0, later), None)  # another run, begun elsewhere
        self.assertEqual(service._started_request(1, live), None)   # nothing started on B
        service.last_start[0]["time"] = (datetime.now() - timedelta(hours=1)).isoformat()
        self.assertEqual(service._started_request(0, live), None)


class ProgressTests(unittest.TestCase):
    REQUEST = {"battery": "LiPo", "cells": 4, "mode": "CHARGE", "charge_a": 2.0,
               "discharge_a": 1.0, "cut_off_v_per_cell": 3.2}

    @staticmethod
    def reading(seconds, volts, amps):
        return p.Realtime(0, 1, seconds, round(volts * 1000), round(amps * 1000), 0, 0, 20,
                          [4000, 4000, 4000, 4000])

    def test_constant_current_counts_down_to_the_full_voltage(self):
        from d400.estimate import progress
        # 1 mV a second from 15.0 V; full is 16.8 V, so 1800 s from 15.0 V
        history = [self.reading(s, 15.0 + (s - 900) / 1000, 2.0) for s in range(900, 1500)]
        now = self.reading(1500, 15.6, 2.0)
        out = progress(self.REQUEST, now, history)
        self.assertEqual((out["phase"], out["remaining_to"]), ("CC", "CV"))
        self.assertAlmostEqual(out["remaining_s"], 1200, delta=30)
        self.assertEqual(p.status_text(1, "CHARGE", "CC"), "Charging (CC)")

    def test_constant_voltage_counts_down_to_the_end_current(self):
        from d400.estimate import progress
        decay = lambda s: 2.0 * math.exp(-(s - 3000) / 600)
        history = [self.reading(s, 16.8, decay(s)) for s in range(3000, 3600)]
        now = self.reading(3600, 16.8, decay(3600))
        out = progress(self.REQUEST, now, history)
        self.assertEqual((out["phase"], out["remaining_to"]), ("CV", "end"))
        # from the current now down to the assumed end current, 0.2 A: 600 * ln(decay(3600) / 0.2) seconds
        self.assertAlmostEqual(out["remaining_s"], 600 * math.log(decay(3600) / 0.2), delta=30)

    def test_discharge_and_unknowns(self):
        from d400.estimate import progress
        request = dict(self.REQUEST, mode="DISCHARGE")
        history = [self.reading(s, 15.0 - (s - 900) / 1000, 1.0) for s in range(900, 1500)]
        now = self.reading(1500, 14.4, 1.0)
        self.assertAlmostEqual(progress(request, now, history)["remaining_s"], 1600, delta=30)
        self.assertEqual(progress(request, self.reading(100, 15, 1.0), [])["remaining_s"], None)
        self.assertEqual(progress({}, now, history)["phase"], "")
        nickel = dict(self.REQUEST, battery="NiMH")
        self.assertEqual(progress(nickel, now, history)["remaining_s"], None)
        self.assertEqual(progress(self.REQUEST, self.reading(60, 14, 0.2), [])["phase"], "")

    def test_the_api_carries_it(self):
        from d400.service import reading_dict
        d = reading_dict(self.reading(10, 16.8, 1.0), "t", "BALANCE",
                         {"phase": "CV", "remaining_s": 90, "remaining_to": "end"})
        self.assertEqual((d["state"], d["remaining_s"], d["remaining_to"]),
                         ("Balancing (CV)", 90, "end"))
        from d400.client import reading_from_dict
        back = reading_from_dict(d)
        self.assertEqual((back.state, back.remaining_s), ("Balancing (CV)", 90))
