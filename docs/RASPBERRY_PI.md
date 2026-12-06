# Running OpenD400 on a Raspberry Pi (HTTP API)

The Pi stays connected to the charger by USB and serves its readings over your network.
You can then watch the charger from the monitor window on your Mac (or any computer), read
it from a script or dashboard, and, if you turn it on, start a run (including its
discharge cut-off) remotely.

**Tested** on a Raspberry Pi 3 B+ with Raspberry Pi OS Lite 64-bit (Debian 13, "Trixie"):
the read-only API, starting on boot, and the monitor window reading from the Pi. **Seen on a real charger:** Start
starts a run. **Not yet verified:** Stop, and that the cut-off and other settings are applied
as chosen. Other Pi models and
32-bit Pi OS should work but have not been tried.

## Safety

- Charging unattended is dangerous. Remote start does not change that.
- The charger carries on by itself if the Pi, the network or this program stops.
- Control is **off by default**. Turn it on only if you need it, and use a token.
- The API uses plain HTTP, so the token is sent unencrypted. Keep it on a network you
  trust, or reach it through an SSH tunnel or a VPN.

## Steps at a glance

1. Put Raspberry Pi OS on the SD card, with SSH and Wi-Fi set up (below).
2. Install OpenD400 on the Pi and let your user open the charger (below).
3. Create a token (below).
4. Start the API by hand to check it, then make it start on boot (below).
5. On your computer, run the monitor and enter the Pi's address and the token. (The API is not tied to a Pi:
   any computer with the charger connected can run it.)

## 1. The SD card and first boot

Use Raspberry Pi Imager and pick *Raspberry Pi OS Lite (64-bit)*. In its settings, before
writing, set:

- a **hostname** (this guide uses `d400pi`, reachable as `d400pi.local`),
- a **user name** (this guide uses `pi`) and **allow SSH with your public key**,
- your **Wi-Fi** name, password and country,
- your **time zone**.

Put the card in the Pi and power it on. After a minute or two, `ssh pi@d400pi.local` should
work. The Pi 3 B+ cannot join WPA3-only networks. If it does not appear on your
network, connect it to the router with an Ethernet cable, find its address in your router's
device list, and check the Wi-Fi settings with `nmcli device wifi list` on the Pi.

Optional, if you ever connect a screen: log in automatically on the Pi's own console, so no
keyboard is needed (anyone who can touch the Pi then gets a shell):

```bash
sudo raspi-config nonint do_boot_behaviour B2
```

Give the Pi a fixed address by reserving it in your router (it is called "address
reservation" or "static lease"). Then it stays at the same address even if `.local` names
do not work on your network.

## 2. Install OpenD400

```bash
sudo apt install -y git python3-venv libusb-1.0-0-dev libudev-dev build-essential python3-dev
git clone https://github.com/pomacstudio/OpenD400.git
cd OpenD400
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

The compile packages are needed only if `pip` has to build `hidapi` itself, which is
common on 32-bit Pi OS.

Let a normal user open the charger. Create `/etc/udev/rules.d/99-d400.rules`:

```
SUBSYSTEM=="usb", ATTR{idVendor}=="0000", ATTR{idProduct}=="0001", MODE="0660", GROUP="plugdev"
KERNEL=="hidraw*", ATTRS{idVendor}=="0000", ATTRS{idProduct}=="0001", MODE="0660", GROUP="plugdev"
```

Then `sudo udevadm control --reload-rules && sudo udevadm trigger`, connect the charger (power
it on and use a USB data cable), and check that your user is in `plugdev` (`groups`).

To see whether the Pi sees the charger, run `lsusb`: it should list `ID 0000:0001`. Then
test with the read-only check:

```bash
.venv/bin/python -m d400.probe
```

## 3. The token

The token is a password for the API. It is not issued by anyone: you make it up, and the
Pi and your computer both need the same text. Any random string of 16 or more characters
works. This makes a good one and saves it so that only you can read it:

```bash
openssl rand -hex 24 > ~/.d400-token && chmod 600 ~/.d400-token
cat ~/.d400-token
```

Copy that text to the computer you will monitor from (you will paste it into the monitor
window, or save it in a file there). Do not put it in git. To change it, make a new one and
restart the API (`sudo systemctl restart d400-api`), then enter the new one on your computer.

## 4. Run it

Try it by hand first. Read-only (cannot start or stop anything):

```bash
.venv/bin/python -m d400.api --host 0.0.0.0 --token-file ~/.d400-token
```

With start and stop enabled:

```bash
.venv/bin/python -m d400.api --host 0.0.0.0 --token-file ~/.d400-token --allow-control
```

Without `--host` it listens on the Pi only. A token is required whenever it listens
beyond the Pi, and whenever control is enabled. Try it without a charger using `--simulate`.
Readings are logged to `logs/` (every second while a channel is running, otherwise once a
minute). Stop it with Ctrl-C before starting the boot service, because only one program can
use the charger at a time.

## 5. Start on boot

Create `/etc/systemd/system/d400-api.service` (change `pi` if your user is different):

```ini
[Unit]
Description=OpenD400 API
After=network-online.target
Wants=network-online.target

[Service]
User=pi
WorkingDirectory=/home/pi/OpenD400
ExecStart=/home/pi/OpenD400/.venv/bin/python -m d400.api --host 0.0.0.0 --token-file /home/pi/.d400-token --log-dir /home/pi/d400-logs
Restart=always
RestartSec=3
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
```

Then `sudo systemctl daemon-reload && sudo systemctl enable --now d400-api`. Check it with
`systemctl status d400-api` or `journalctl -u d400-api -f`. If the charger is unplugged or
powered off, the service keeps running and reconnects by itself.

This is read-only. To allow start and stop, add `--allow-control` to `ExecStart`, then
`sudo systemctl daemon-reload && sudo systemctl restart d400-api`.

## 6. Using it from your computer

### The monitor window

```bash
.venv/bin/python -m d400.monitor
```

Click **Connection...**, choose *Another computer running the OpenD400 API*, enter that
computer's address (here `d400pi.local`, or its IP address) and the token, press **Test**,
then **Save and connect**. The choice is remembered in `~/.opend400/config.json`, which holds
the token and is readable by you only. The window shows live readings and the latest run
from the server's memory, so you can open it in the middle of a charge and see the whole
graph. The server keeps the CSV log. Without the settings dialog:
`python -m d400.monitor --api <address> --token-file ~/.d400-token`.

Through the server the window can also start and stop runs, if the server allows it (next
section).

### Starting and stopping from the monitor window

When the Pi's API was started with `--allow-control`, the window's title says
**CONTROL ENABLED** and each channel shows its run settings under the readings: **Battery**
(LiPo, LiFe, LiIon, LiHV, NiMH, NiCd, Pb) and **Action** (CHARGE, DISCHARGE, STORAGE, BALANCE
and so on, depending on the battery). The rest depends on the action: a charge shows **Cells**
and **Charge A**; a discharge shows **Cells**, **Discharge A** and **Cut-off V/cell**, the
low-voltage cut-off; Storage adds the charge current, and Cycle also shows **Cycles**. The
confirmation lists the same settings. Picking a battery fills in its defaults, or the
settings you last started with that battery type, and the allowed range is shown under the
fields. Then press **Start** (or **Stop**).
The cut-off is sent with Start and cannot be changed during a run: stop, then start again.

Before anything is sent you get a confirmation with the pack's cut-off and what the balance
port reads. The Pi checks again: it refuses a channel that is already running, and a
lithium cell count that differs from the balance lead (or a missing balance lead, unless
you accepted the "NOT be checked" warning). Whatever the Pi answers is shown; the charger's
own screen is the final word.

**The form remembers.** The charger cannot be asked which battery type, action or cut-off a
run is using: the original software keeps them on the PC and does not read them back. So the
server remembers the settings of the last Start it carried out for each channel (in
`last_start.json` next to its logs, so it survives a restart), and the window fills the form
from them when it connects. Anything you have already typed is left alone. Runs started with
the charger's own buttons, or before the server began remembering, are not known, and the
form then shows the battery's defaults. The cell-count override is never remembered.

**Phase and time left.** For a run started from the window the readout says
"Charging (CC)" or "Charging (CV)" and, once the run is ten minutes old, "Left ~1:20 to CV"
(charge, until full voltage), "to end" (CV, until the current has tapered) or "to cut-off"
(discharge). These are worked out from the readings, not reported by the charger, and are
rough: voltage curves are not straight, so a discharge in particular can be off by a factor
of two until near the end. A run begun with the charger's own buttons shows neither.

To switch control on, add `--allow-control` to the `ExecStart` line of the service and
restart it; to switch it off again, remove it:

```bash
sudo sed -i 's/ --log-dir/ --allow-control --log-dir/' /etc/systemd/system/d400-api.service
sudo systemctl daemon-reload && sudo systemctl restart d400-api
```

**The first time,** try it on a battery you can afford to lose, at a low current, and stay
with it. Start has been seen to start a run on a real charger, but Stop and the settings were not
checked, so check that the
charger's screen shows exactly the battery type, mode, currents and cut-off you chose, and
that it stops when you press Stop (or use the charger's own buttons).

The token travels unencrypted over your network. That is fine at home; for anything else,
put the Pi behind a VPN or an HTTPS proxy.

### Plain HTTP

```bash
export D400=http://d400pi.local:8400
export AUTH="Authorization: Bearer $(cat ~/.d400-token)"  # the file holding your copy of the token

curl -H "$AUTH" $D400/status
curl -H "$AUTH" "$D400/channels/A/history?minutes=30"
```

| Request | Meaning |
|---|---|
| `GET /health` | Alive and connected? (no token needed) |
| `GET /status` | Both channels: state, time, volts, amps, mAh, temperature, cells |
| `GET /channels/A/history?minutes=30&points=1500` | Readings taken while the channel was running (up to 600 minutes); `points` thins them to about that many (10-50000) |
| `POST /channels/A/start` | Start a run (control must be enabled) |
| `POST /channels/A/stop` | Stop it (control must be enabled) |

**What the Pi remembers.** It keeps the readings from while a channel was running, up to
six hours' worth (21,600 per channel), for the graphs. Idle and finished time is not kept,
so a run that finished yesterday is still there today unless a newer run has pushed it out.
After a restart or a power cut the Pi rebuilds the history from its CSV logs (the newest
three files), so reconnecting the monitor shows the whole latest run. Readings from the
time the Pi was off are missing, and a run longer than six hours loses its start. The monitor
window shows the latest run only.

While a channel is idle, `seconds`, `volts`, `amps` and `mah` are `null` because the
charger repeats old values then. Cells below 2.5 V read as `null`.

## Setting the discharge cut-off

The cut-off is sent with the Start command. As far as is known it cannot be changed during
a run: stop, then start again.

```bash
curl -H "$AUTH" -X POST $D400/channels/A/start -d '{
  "battery": "LiPo", "cells": 4, "mode": "DISCHARGE",
  "charge_a": 1.0, "discharge_a": 1.0,
  "cut_off_v_per_cell": 3.4
}'
```

- `battery`, `cells`, `mode`, `charge_a` and `discharge_a` are always required, so nothing
  starts from a half-written request. Unknown fields are rejected, which catches typos.
- `cut_off_v_per_cell` is optional. Without it the original software's default is used
  (3.20 V for LiPo). Allowed range: from 3.00 V (LiPo, LiIon, LiHV), 2.50 V (LiFe), 0.90 V
  (NiMH, NiCd) or 1.75 V (Pb), up to 0.1 V below the full-charge voltage, in 0.01 V steps.
  These limits are this project's, not SkyRC's.
- For lithium batteries the cell count must match what the balance port reads, or the
  request is refused (HTTP 409). With no balance lead connected it is refused too, unless
  you add `"skip_cell_check": true`.
- A channel that is already running refuses a new start.

Error codes: 400 bad request, 401 wrong or missing token, 403 control disabled, 409 refused
for safety, 502 the charger did not answer, 503 not connected.

## Looking after it

- **Update:** `cd ~/OpenD400 && git pull && .venv/bin/pip install -r requirements.txt && sudo systemctl restart d400-api`
- **Logs of the service:** `journalctl -u d400-api -f`
- **Readings:** one CSV file per start of the service, in `/home/pi/d400-logs` with the unit
  above. Nothing deletes them, so clear out old ones now and then.
- **Stop it for good:** `sudo systemctl disable --now d400-api`

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `lsusb` does not list `0000:0001` | Charger off, a power-only USB cable, or another computer is using it |
| Monitor says "The Pi is reachable but cannot see the charger" | The udev rule is missing, or your user is not in `plugdev`; log out and in again |
| Monitor says "The Pi refused the token" | The text differs from the Pi's `~/.d400-token` (check for a missing or extra character) |
| Monitor says "Cannot reach ..." | Wrong address, Pi off, or not on the same network; try its IP address instead of the name |
| The `.local` name does not resolve | Use the Pi's IP address, and reserve it in your router |
| SSH warns that the host key changed | The address now belongs to a different or re-flashed Pi; check before you remove the old entry from `~/.ssh/known_hosts` |
| The API will not start: "address already in use" or the charger is busy | A copy is already running (by hand or as the service); only one can use the charger |
