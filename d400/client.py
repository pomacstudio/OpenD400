"""Client for the d400.api HTTP server (the monitor window uses it to read from another computer)."""
import json
import socket
import urllib.error
import urllib.parse
import urllib.request

from . import protocol as p

DEFAULT_PORT = 8400


class ApiError(Exception):
    """The API could not be reached or refused the request. The message is user-readable."""


def normalise_url(text):
    """'myhost.local' -> 'http://myhost.local:8400'. Raises ValueError for nonsense."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Enter the server's address, for example myhost.local or 192.168.1.20")
    if "://" not in text:
        text = "http://" + text
    parts = urllib.parse.urlsplit(text)
    try:
        port = parts.port
    except ValueError:
        raise ValueError("The port must be a number between 1 and 65535") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("The address must look like myhost.local or 192.168.1.20:8400")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host}:{port or DEFAULT_PORT}"


def reading_from_dict(d):
    """Turn one channel entry of the API's JSON back into a protocol.Realtime."""
    return p.Realtime(
        port="AB".index(d["channel"]), status=d["status"], seconds=d["seconds"] or 0,
        millivolts=round((d["volts"] or 0) * 1000), milliamps=round((d["amps"] or 0) * 1000),
        mah=d["mah"] or 0, probe_temp_c=d["probe_temp_c"] or 0,
        charger_temp_c=d["charger_temp_c"] or 0,
        cell_mv=[round(v * 1000) if v else 0 for v in d["cells_v"]], state=d.get("state", ""),
        remaining_s=d.get("remaining_s"), remaining_to=d.get("remaining_to", ""))


class ApiClient:
    def __init__(self, url, token="", timeout=5.0):
        self.url, self.token, self.timeout = url.rstrip("/"), token, timeout
        self._ipv4 = None

    def _base(self):
        """The URL with the host as an IPv4 address. A .local name often answers with an IPv6
        address first, which the API does not listen on, and every request then waits for
        the fallback. Looked up again after any failure, in case the server's address changed."""
        parts = urllib.parse.urlsplit(self.url)
        if self._ipv4 is None:
            try:
                self._ipv4 = socket.getaddrinfo(parts.hostname, None, socket.AF_INET)[0][4][0]
            except OSError:
                self._ipv4 = ""  # let the request itself report the problem
        if parts.scheme != "http" or not self._ipv4:
            return self.url
        return f"http://{self._ipv4}:{parts.port}"

    def _request(self, path, method="GET", body=None):
        try:
            return self._fetch(path, method, body)
        except ApiError:
            self._ipv4 = None
            raise

    def _fetch(self, path, method, body):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self._base() + path, data=data, method=method)
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        timeout = self.timeout if method == "GET" else max(self.timeout, 10)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as reply:
                return json.load(reply)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise ApiError("The server refused the token. Check it and try again.") from None
            try:
                detail = json.load(exc).get("error")  # the server explains refusals
            except (OSError, ValueError, AttributeError):
                detail = None
            raise ApiError(detail or f"The server answered with error {exc.code}.") from None
        except urllib.error.URLError as exc:
            raise ApiError(f"Cannot reach {self.url}: {exc.reason}") from None
        except (OSError, ValueError) as exc:  # timeouts, resets, a non-JSON answer
            raise ApiError(f"Cannot read an answer from {self.url}: {exc}") from None

    def status(self):
        return self._request("/status")

    def history(self, port, minutes=600, points=1500):
        """Readings from while the channel was running, thinned to about `points`."""
        return self._request(
            f"/channels/{'AB'[port]}/history?minutes={minutes}&points={points}")["readings"]

    def start(self, port, body):
        """Start a run (the server must have control enabled). `body` as built by runs.start_request."""
        return self._request(f"/channels/{'AB'[port]}/start", "POST", body)

    def stop(self, port):
        return self._request(f"/channels/{'AB'[port]}/stop", "POST", {})
