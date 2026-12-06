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
| 05 | start | partly: the charger starts a run, see below |
| FE | stop | no |
| 11 | write system settings | no |

Reply and payload layouts are in [`d400/protocol.py`](../d400/protocol.py). Real replies
used as test data are in [`test_d400.py`](../test_d400.py).

## Replies to start and stop

The first Start sent to a real D400 (2026-12-06, a discharge through the Raspberry Pi API)
made the charger start. It did **not** send the `F0` acknowledgement this project had
assumed, so that version reported "No reply to command 0x05" for a run that had started.
The original software does not wait for a reply either: it writes the packet and returns.

So this project now sends start and stop, then reads the channel's state until it shows
running (or not running), and reports a failure only if that does not happen within 5 s.
Whatever the charger does send back is written to the log (`journalctl -u d400-api`, lines
"charger sent back ...") so the real reply can be worked out. Whether the settings that
were sent (battery type, mode, currents and the discharge cut-off) were applied as chosen
has to be checked on the charger's screen.

## Open questions

- The power-distribution byte in system settings is not understood. It is written back as read.
- The original software sends a separately stored temperature unit when writing settings;
  this version writes back the unit it read.
- The charger temperature byte is inferred from replies; the original software ignores it.
- The probe temperature byte reads 0 with no probe connected. Not checked with a probe.
- While idle, time, voltage, current and capacity appear to be left over from earlier use.
- How replies distinguish charge, balance and discharge is not yet known.
