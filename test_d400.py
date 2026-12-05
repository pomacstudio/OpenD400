import unittest

from d400 import monitor, protocol as p
from d400.device import Charger, DeviceError, SimulatedTransport


class ProtocolTests(unittest.TestCase):
    def test_query_packet(self):
        pkt = p.build_packet(p.CMD_REALTIME, 1)
        self.assertEqual(len(pkt), 65)
        self.assertEqual(pkt[:9], bytes((0, 0x0F, 4, 0x55, 0, 1, 0x56, 0xFF, 0xFF)))

    def test_start_payload(self):
        s = p.ChargeSettings(cells=3, charge_ma=5000)
        self.assertEqual(s.payload(), bytes((
            0, 3, 4,  0x13, 0x88,  0x03, 0xE8,  1, 10, 0, 4,
            0x25, 0x80,  0x10, 0x68,  0, 0,  1)))

    def test_limits(self):
        for bad in (dict(cells=8), dict(cells=0), dict(charge_ma=20100),
                    dict(charge_ma=150), dict(discharge_ma=5100),
                    dict(battery_type=6, mode=4)):
            with self.subTest(bad), self.assertRaises(ValueError):
                p.ChargeSettings(**bad).payload()

    def test_status(self):
        self.assertEqual(p.status_text(128), "Error: Input low")
        self.assertEqual(p.status_text(4), "Finished")


# Replies captured from a real D400 (firmware 1.04), 4-cell pack idle on channel A.
def reply(text):
    return bytes.fromhex(text).ljust(65, b"\0")


LIVE_A = reply("00 55 00 02 00 00 11 3e 1c 51 00 00 04 73 17 00 00 00 "
               "0e 1b 0e 27 0e 20 0e 03 00 84 00 82 00 a6")


class HardwareReplyTests(unittest.TestCase):
    def test_machine_info(self):
        info = p.parse_machine_info(reply(
            "00 0f 14 57 00 00 31 30 30 31 32 33 01 00 00 00 00 01 04 01"))
        self.assertEqual((info.core_type, info.software_version), ("100123", 1.04))

    def test_system(self):
        s = p.SystemSettings.parse(reply(
            "00 5a 00 00 00 01 01 00 32 c8 01 c2 32 0a 6e 04 04 c8 01"))
        self.assertEqual((s.capacity_cut_mah, s.time_cut_min, s.temp_cut,
                          s.dc_input_min_decivolts), (13000, 450, 50, 110))

    def test_live(self):
        r = p.parse_realtime(LIVE_A)
        self.assertEqual(r.cell_mv, [3611, 3623, 3616, 3587, 0, 0, 0])
        self.assertEqual((r.cell_count, r.charger_temp_c, r.probe_temp_c), (4, 23, 0))

    def test_cell_count_guard(self):
        r = p.parse_realtime(LIVE_A)
        self.assertIn("reads 4", p.start_problem(p.ChargeSettings(cells=2), r))
        self.assertEqual(p.start_problem(p.ChargeSettings(cells=4), r), "")


class SimulatorTests(unittest.TestCase):
    def test_session(self):
        sim = SimulatedTransport()
        c = Charger(sim)
        self.assertEqual(c.machine_info().core_type, p.D400_CORE_TYPE)
        c.start(0, p.ChargeSettings())
        self.assertEqual(c.realtime(0).status, 1)
        self.assertEqual(c.realtime(1).status, 0)
        c.stop(0)
        self.assertEqual(c.realtime(0).status, 0)

    def test_read_only_sends_no_control_commands(self):
        sim = SimulatedTransport()
        c = Charger(sim, read_only=True)
        c.machine_info()
        c.realtime(0)
        settings = c.read_system(0)
        sent = len(sim.sent)
        for action in (lambda: c.start(0, p.ChargeSettings()), lambda: c.stop(0),
                       lambda: c.write_system(0, settings)):
            with self.assertRaises(DeviceError):
                action()
        self.assertEqual(len(sim.sent), sent)

    def test_system_round_trip(self):
        sim = SimulatedTransport()
        c = Charger(sim)
        s = c.read_system(0)
        self.assertEqual((s.capacity_cut_mah, s.time_cut_min), (5000, 120))
        c.write_system(0, s)
        self.assertEqual(sim.sent[-1][6:21], s.payload())

class AxisTests(unittest.TestCase):
    def test_value_ticks_enclose_data(self):
        for low, high in ((14.43, 15.28), (0, 1.535), (0, 136), (3.597, 3.84), (5, 5), (0, 0)):
            ticks = monitor.value_ticks(low, high)
            self.assertLessEqual(ticks[0], low)
            self.assertGreaterEqual(ticks[-1], high)
            self.assertTrue(3 <= len(ticks) <= 7, ticks)

    def test_time_axis(self):
        self.assertEqual(monitor.time_ticks(29, 133), [30, 45, 60, 75, 90, 105, 120])
        self.assertEqual((monitor.clock(75), monitor.clock(3725)), ("1:15", "1:02:05"))


if __name__ == "__main__":
    unittest.main()
