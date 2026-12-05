"""Tests for the Ma Protection client and its state mapping."""

import os
import sys
import time

import pytest

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "custom_components", "nexecur")
)

from alarm_mapping import maprotection_panel_state  # noqa: E402
from nexecur_api_maprotection import (  # noqa: E402
    ARM_MODE_TO_STATE,
    NexecurMaProtectionClient,
    SITE_STATE_NIGHT,
    SITE_STATE_OFF,
    SITE_STATE_TOTAL,
)
from nexecur_api import NexecurAuthError, NexecurUnavailableError  # noqa: E402


SITES_RESPONSE = [
    {"siteId": "SITE_A", "name": "Maison", "status": "ACTIV"},
    {"siteId": "SITE_B", "name": "Bureau", "status": "NIGHT"},
]


class _FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        return self._payload

    def release(self):
        pass


class _FakeSession:
    """Records requests and replays canned responses."""

    def __init__(self, request_payload=None, request_status=200, token_payload=None):
        self.closed = False
        self.calls = []
        self._request_payload = request_payload
        self._request_status = request_status
        self._token_payload = token_payload or {
            "access_token": "AT",
            "expires_in": 300,
            "refresh_token": "RT2",
        }

    def request(self, method, url, json=None, headers=None):
        self.calls.append((method, url, json, headers))
        return _FakeResponse(self._request_status, self._request_payload)

    def post(self, url, data=None, headers=None):
        self.calls.append(("POST", url, data, headers))
        return _FakeResponse(200, self._token_payload)


def _client(session, **kw):
    return NexecurMaProtectionClient(
        username="u@example.com",
        password="secret",
        phone_id="phone123",
        session=session,
        **kw,
    )


def test_state_mapping():
    assert maprotection_panel_state(0) == "disarmed"
    assert maprotection_panel_state(1) == "armed_away"
    assert maprotection_panel_state(3) == "armed_night"
    # Unknown status never becomes "disarmed".
    assert maprotection_panel_state(-1) is None
    assert maprotection_panel_state(99) is None


def test_arm_mode_to_state():
    assert ARM_MODE_TO_STATE["away"] == SITE_STATE_TOTAL
    assert ARM_MODE_TO_STATE["night"] == SITE_STATE_NIGHT
    # No distinct "home" mode: it falls back to night, not to disarmed.
    assert ARM_MODE_TO_STATE["home"] == SITE_STATE_NIGHT


async def test_login_stores_tokens_and_secret_omitted():
    session = _FakeSession()
    client = _client(session, site_id="SITE_A")
    await client.async_login()
    assert client.token == "AT"
    assert client.refresh_token == "RT2"
    # Public client: no client_secret sent.
    body = session.calls[-1][2]
    assert body["grant_type"] == "password"
    assert body["client_id"] == "nx-api"
    assert "client_secret" not in body


async def test_login_includes_client_secret_when_set():
    session = _FakeSession()
    client = _client(session, site_id="SITE_A", client_secret="shh")
    await client.async_login()
    assert session.calls[-1][2]["client_secret"] == "shh"


async def test_get_status_reads_configured_site():
    session = _FakeSession(request_payload=SITES_RESPONSE)
    client = _client(session, site_id="SITE_B")
    # Pre-authenticate so no token call is needed.
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000

    state = await client.async_get_status()
    assert state.status == 3  # NIGHT
    assert state.panel_sp2_available is True
    method, url, _, headers = session.calls[-1]
    assert method == "GET" and url.endswith("/sites")
    assert headers["phoneId"] == "phone123"
    assert headers["Authorization"] == "Bearer AT"


async def test_get_status_missing_site_raises():
    session = _FakeSession(request_payload=SITES_RESPONSE)
    client = _client(session, site_id="GONE")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    with pytest.raises(NexecurUnavailableError):
        await client.async_get_status()


async def test_set_site_state_puts_expected_body():
    session = _FakeSession(request_payload="OK")
    client = _client(session, site_id="SITE_A")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000

    await client.async_set_site_state(SITE_STATE_NIGHT)
    method, url, body, _ = session.calls[-1]
    assert method == "PUT"
    assert url.endswith("/sites/SITE_A/state")
    assert body == {"siteState": "NIGHT"}

    await client.async_set_armed(False)
    assert session.calls[-1][2] == {"siteState": SITE_STATE_OFF}


async def test_set_site_state_rejects_unknown_value():
    client = _client(_FakeSession(), site_id="SITE_A")
    with pytest.raises(ValueError):
        await client.async_set_site_state("BOGUS")


async def test_bad_credentials_raise_auth_error():
    session = _FakeSession()
    session._token_payload = {}  # no access_token

    class _AuthFail(_FakeSession):
        def post(self, url, data=None, headers=None):
            self.calls.append(("POST", url, data, headers))
            return _FakeResponse(401, {})

    client = _client(_AuthFail(), site_id="SITE_A")
    with pytest.raises(NexecurAuthError):
        await client.async_login()


# --- device listing / temperature / peripheral helpers --------------------
from maprotection_devices import (  # noqa: E402
    peripheral_device_info,
    peripheral_label,
    peripheral_name,
)

DEVICES_RESPONSE = [
    {"deviceId": "GW", "subType": "gateway", "isConnected": False},
    {
        "deviceId": "D1",
        "subType": "magnetShockDetector",
        "isConnected": True,
        "levelBatteryIsHigh": True,
        "isInhibited": False,
        "signalStrength": 5,
        "location": "cuisine",
    },
    {
        "deviceId": "D2",
        "subType": "smokeDetector",
        "isConnected": True,
        "levelBatteryIsHigh": False,
        "isInhibited": None,
        "signalStrength": 3,
        "location": "escalier",
    },
]


async def test_get_devices_keeps_only_connected_peripherals():
    session = _FakeSession(request_payload=DEVICES_RESPONSE)
    client = _client(session, site_id="SITE_A")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    devices = await client.async_get_devices()
    ids = [d["deviceId"] for d in devices]
    assert ids == ["D1", "D2"]  # gateway (isConnected False) dropped
    assert session.calls[-1][1].endswith("/sites/SITE_A/devices")


async def test_get_temperature_parses_and_tolerates_bad():
    client = _client(_FakeSession(request_payload={"temperature": "21.0"}), site_id="A")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    assert await client.async_get_temperature() == 21.0

    client2 = _client(_FakeSession(request_payload={"temperature": None}), site_id="A")
    client2._access_token = "AT"
    client2._access_expiry = time.monotonic() + 1000
    assert await client2.async_get_temperature() is None


def test_peripheral_label_and_name():
    assert peripheral_label({"subType": "smokeDetector"}) == "Détecteur de fumée"
    assert peripheral_label({"subType": "weird"}) == "weird"
    assert peripheral_name(DEVICES_RESPONSE[1]) == "Détecteur d'ouverture cuisine"


def test_peripheral_device_info_links_to_hub():
    info = peripheral_device_info("nexecur", "SITE_A", DEVICES_RESPONSE[1])
    assert info["identifiers"] == {("nexecur", "maprotection_SITE_A_D1")}
    assert info["via_device"] == ("nexecur", "maprotection_SITE_A")


# --- camera flow ----------------------------------------------------------
from nexecur_api_maprotection import RESOLUTION_HD  # noqa: E402

CAMERAS_DEVICES = [
    {"deviceId": "GW", "subType": "gateway", "isConnected": False},
    {"deviceId": "CAM1", "subType": "cameraHd", "isConnected": False},
    {"deviceId": "CAM2", "subType": "cameraSd", "isConnected": False},
    {"deviceId": "D1", "subType": "pircam", "isConnected": True, "signalStrength": 2},
]


class _CamSession(_FakeSession):
    def __init__(self, request_payload=None, image=b"JPEGBYTES"):
        super().__init__(request_payload=request_payload)
        self._image = image

    def get(self, url, headers=None):
        self.calls.append(("GET", url, None, headers))
        resp = _FakeResponse(200, None)
        resp.read = lambda: _coro(self._image)
        return resp


async def _coro(v):
    return v


def test_filter_cameras_picks_video_devices():
    cams = NexecurMaProtectionClient.filter_cameras(CAMERAS_DEVICES)
    assert [c["deviceId"] for c in cams] == ["CAM1", "CAM2"]


async def test_camera_stream_uses_hd_resolution():
    session = _FakeSession(request_payload={"url": "rtsp://x", "preview": "http://p"})
    client = _client(session, site_id="SITE_A")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    data = await client.async_get_camera_stream("CAM1")
    assert data["url"] == "rtsp://x"
    assert session.calls[-1][1].endswith(f"/devices/CAM1?resolution={RESOLUTION_HD}")


async def test_fetch_bytes_returns_image():
    session = _CamSession()
    client = _client(session, site_id="SITE_A")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    out = await client.async_fetch_bytes("http://preview")
    assert out == b"JPEGBYTES"
