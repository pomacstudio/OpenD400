# D400 USB protocol

Worked out by static analysis of the vendor's Windows software (v1.55) for
interoperability, and partly checked against a D400 with firmware 1.04.

USB HID, VID `0x0000`, PID `0x0001`. Model ID `100123`.

## Request

`0F  len  cmd  00  port  payload...  checksum  FF FF`

- `len` counts the bytes from `cmd` through `checksum`.
- `checksum` is the byte sum of `cmd` through the end of the payload, modulo 256.
- `port` is 0 for channel A and 1 for channel B.

| cmd | meaning | checked on hardware |
|-----|---------|---------------------|
| 55 | live readings | yes |
| 57 | model and version | yes |
| 5A | read system settings | yes |
| 5F | cell readings | yes |
| 05 | start | no |
| FE | stop | no |
| 11 | write system settings | no |

Reply and payload layouts are in [`d400/protocol.py`](../d400/protocol.py). Real replies
used as test data are in [`test_d400.py`](../test_d400.py).

## Open questions

- The power-distribution byte in system settings is not understood. It is written back as read.
- The original software sends a separately stored temperature unit when writing settings;
  this version writes back the unit it read.
- The charger temperature byte is inferred from replies; the original software ignores it.
- The probe temperature byte reads 0 with no probe connected. Not checked with a probe.
- While idle, time, voltage, current and capacity appear to be left over from earlier use.
- How replies distinguish charge, balance and discharge is not yet known.
