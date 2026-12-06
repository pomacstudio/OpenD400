"""The monitor window's saved connection choice (USB, or a server's API address and token)."""
import json
import os
from pathlib import Path

DEFAULTS = {"mode": "usb", "url": "", "token": ""}


def config_path():
    return Path(os.environ.get("OPEND400_CONFIG") or Path.home() / ".opend400" / "config.json")


def load(path=None):
    path = Path(path) if path else config_path()
    result = dict(DEFAULTS)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return result
    if isinstance(data, dict):
        for key in DEFAULTS:
            if isinstance(data.get(key), str):
                result[key] = data[key]
    if result["mode"] not in ("usb", "api"):
        result["mode"] = "usb"
    return result


def save(settings, path=None):
    """Write the settings readable by this user only: the file holds the API token."""
    path = Path(path) if path else config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(path.name + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({key: settings.get(key, DEFAULTS[key]) for key in DEFAULTS}, f, indent=2)
    os.replace(temp, path)
