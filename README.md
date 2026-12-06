# OpenD400

Monitor a SkyRC D400 charger from your computer over USB.
Written in Python.

This is an unofficial, independent project. It is not affiliated with, endorsed by or
supported by SkyRC. SkyRC and D400 are names belonging to their owner.

## Status

| Feature | State |
|---|---|
| Identify charger, read settings and cells | Works on a D400 with firmware 1.04 |
| Monitor a running charge | Works on a 4-cell pack |
| Monitor balance, discharge and other modes | Not specifically verified |
| Start, stop, write settings | **Not verified on hardware** |

Tested on macOS with Python 3.12. Windows and Linux are untested.

## Safety

Charging batteries can cause fire and injury. Never leave a charge unattended, use the
correct battery type and cell count, and treat the charger's own screen as the truth.
Use this software at your own risk; it comes with no warranty.

## Requirements

- Python 3 with Tkinter
- A USB data cable (not a charge-only cable) to the charger's micro USB port
- The charger powered from its own supply

## Install

Once:

```bash
git clone https://github.com/pomacstudio/OpenD400.git
cd OpenD400
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

On Windows, use `python` instead of `python3`, and `.venv\Scripts\` instead of `.venv/bin/`.

## Monitor (recommended)

With the charger on this computer's USB port it sends read commands only: it cannot start,
stop or change anything. (Through a Raspberry Pi it can, if you switch that on: see below.)

```bash
.venv/bin/python -m d400.monitor
```

Start the charge on the charger itself. Each channel shows time, voltage, current,
capacity, charger temperature, cell voltages and graphs. Every reading is saved to a CSV
file in `logs/`, in the folder you run the command from.

To watch a charger connected to a Raspberry Pi instead, click **Connection...** in the
window, choose *Another computer running the OpenD400 API* and enter its address and token (see [docs/RASPBERRY_PI.md](docs/RASPBERRY_PI.md)).
If the Pi has control enabled, each channel also shows its run settings (battery, action, cells, currents and the
discharge cut-off) with **Start** and **Stop** buttons. Start and stop are not yet verified on a real charger.

On a Mac, stop it sleeping during long sessions:

```bash
caffeinate -i .venv/bin/python -m d400.monitor
```

## Raspberry Pi and HTTP API

Run it on a Raspberry Pi and query the charger over your network, including starting a run
with a chosen discharge cut-off: see [docs/RASPBERRY_PI.md](docs/RASPBERRY_PI.md). The read-only API has run on a Raspberry Pi 3 B+; a first Start has been seen to start a run on a real charger, but Stop and the
discharge cut-off being honoured are not yet verified.

## Other commands

```bash
.venv/bin/python -m d400.probe               # print the charger's raw replies (read only)
.venv/bin/python -m d400                     # control window with Start and Stop (experimental)
.venv/bin/python -m d400.monitor --simulate  # try the monitor without a charger
.venv/bin/python -m d400 --simulate          # try the control window without a charger
```

Run one program at a time, and close other charger software first.

Before using the control window, read this: start with a healthy pack and a low current,
stay with it, check that the charger's screen shows what you selected, and confirm that
Stop really stops it.

## Troubleshooting

| Message or problem | What to do |
|---|---|
| `Missing dependency: pip install hidapi` | Run with `.venv/bin/python`, not `python3` |
| `Charger not found` | Check power, use a data cable, replug, and allow the USB accessory if macOS asks |
| No `tkinter` module | Install Tk support for your Python (Homebrew: `brew install python-tk`) |
| Linux cannot open the charger | You probably need a udev rule granting access to USB ID `0000:0001` |

## Limitations

- No firmware update, saved battery programs or Excel export.
- No screen for system settings or the full-charge (end) voltage. The discharge cut-off can
  be set in the control window, within limits chosen by this project; this is unverified
  on a charger.
- D400 only. Other models are refused.
- Cell readings below 2.5 V are hidden.
- Without a temperature probe there is no battery temperature. Probe support is untested.

## Development

```bash
python3 -m unittest -v     # no charger or extra packages needed
```

The protocol is described in [docs/PROTOCOL.md](docs/PROTOCOL.md). Bug reports are most
useful with your firmware version, the probe output and what the charger's screen showed.

Please do not add SkyRC's software, decompiled code or images to this repository.

## License

[MIT](LICENSE)
