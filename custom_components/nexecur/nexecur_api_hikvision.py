"""Hikvision/GuardingVision API client for Nexecur alarm systems."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, NoReturn, Optional

from aiohttp import ClientError, ClientSession

_LOGGER = logging.getLogger(__name__)

GLOBAL_API_URL = "https://apiieu.guardingvision.com"


class NexecurError(Exception):
    """Base exception for Nexecur API errors."""


class NexecurAuthError(NexecurError):
    """Authentication error."""


class NexecurMfaRequired(NexecurAuthError):
    """The cloud refuses this terminal until it is enrolled with an SMS code.

    Raised when logging in from a featureCode the account has never seen.
    A verification code has been sent; retry the login passing ``sms_code``.
    """


class NexecurUnknownAccountError(NexecurAuthError):
    """The cloud has never heard of this account.

    Almost always a Videofied user who picked the Hikvision version: the two
    clouds hold different accounts, so valid Mon Nexecur credentials are
    simply unknown here.
    """


class NexecurAccountLockedError(NexecurAuthError):
    """The cloud locked the account after too many failed attempts."""


# Meta codes returned by the Hikvision cloud on /v3/users/login
CODE_OK = "200"
CODE_MFA_INVALID = "1012"
CODE_BAD_ACCOUNT = "1013"
CODE_BAD_PASSWORD = "1014"
CODE_USER_LOCKED = "1015"
CODE_MFA_REQUIRED = "6002"

# Human-readable reasons for the codes we can explain to the user.
AUTH_ERROR_MESSAGES = {
    CODE_BAD_ACCOUNT: "Unknown account",
    CODE_BAD_PASSWORD: "Incorrect password",
    CODE_USER_LOCKED: "Account locked by the cloud",
}

# Codes the caller can act on differently: a missing account means the wrong
# alarm version was chosen, a lock means waiting is the only option.
AUTH_ERROR_EXCEPTIONS = {
    CODE_BAD_ACCOUNT: NexecurUnknownAccountError,
    CODE_USER_LOCKED: NexecurAccountLockedError,
}


@dataclass
class NexecurState:
    """Represents the current state of the alarm."""
    status: int  # 0 = disarmed, 1 = armed_home/stay, 2 = armed_away
    panel_sp1_available: bool
    panel_sp2_available: bool
    raw: Dict[str, Any]


class NexecurHikvisionClient:
    """Client for the Hikvision/GuardingVision cloud API."""

    def __init__(
        self,
        phone: str,
        password: str,
        country_code: str = "33",
        ssid: str = "",
        device_name: str = "Home Assistant",
        session: Optional[ClientSession] = None,
        feature_code: Optional[str] = None,
        session_id: str = "",
        rf_session_id: str = "",
        user_info: Optional[Dict[str, Any]] = None,
        api_domain: str = "",
    ) -> None:
        self._account = self._format_account(country_code, phone)
        self._password = password
        self._ssid = ssid
        self._device_name = device_name
        # Reuse the caller's feature code when there is one. Generating a fresh
        # one on every start makes the cloud see a brand new terminal each time,
        # which it now refuses ("hardware feature code verification failed").
        self._feature_code = feature_code or self._generate_feature_code()
        self._session: Optional[ClientSession] = session
        # A session passed in belongs to Home Assistant: never close it.
        self._owns_session = session is None
        self._base_url = f"https://{api_domain}" if api_domain else GLOBAL_API_URL
        # A stored session is what actually keeps this terminal trusted: the
        # cloud refuses a plain password login from a terminal it has not
        # seen, even one whose feature code is already enrolled.
        self._session_id: str = session_id
        self._rf_session_id: str = rf_session_id
        self._user_info: Dict[str, Any] = dict(user_info or {})
        self._security_info: Dict[str, Any] = {}
        self._devices: List[Dict[str, Any]] = []
        self._current_device_serial: str = ""
        self._last_known_state: Optional[NexecurState] = None

    @staticmethod
    def _format_account(country_code: str, account: str) -> str:
        """Format account (phone or email) for API.

        If the account contains '@', it's an email and returned as-is.
        Otherwise, it's a phone number and formatted with country code.
        Note: For French phone numbers, this API expects the full number
        WITH the leading 0. Example: 33 + 0612345678 = 330612345678
        """
        clean_account = account.strip()

        # If it's an email, return as-is (no country code)
        if "@" in clean_account:
            return clean_account

        # It's a phone number, format with country code
        clean_phone = clean_account.replace(" ", "").replace("-", "").replace(".", "")
        clean_code = country_code.strip().lstrip("+")
        return f"{clean_code}{clean_phone}"

    @staticmethod
    def _generate_feature_code() -> str:
        """Generate a feature code for a terminal that has none yet.

        Only ever called once per config entry: the result is persisted and
        replayed on every subsequent login. See CONF_FEATURE_CODE.
        """
        return hashlib.md5(str(uuid.uuid4()).encode()).hexdigest()

    @staticmethod
    def _md5(s: str) -> str:
        """Compute MD5 hash of a string."""
        return hashlib.md5(s.encode()).hexdigest()

    def _get_headers(self) -> Dict[str, str]:
        """Get standard API headers."""
        headers = {
            "Host": "apiieu.guardingvision.com",
            "appId": "Nexecur",
            "lang": "fr-FR",
            "clientType": "1183",  # iOS
            "User-Agent": "HikConnect/1.0.2 (iPhone; iOS 26.2; Scale/3.00)",
            "clientVersion": "1.0.2.20250404",
            "ssid": self._ssid,  # WiFi network name
            "netType": "WIFI",
            "Connection": "keep-alive",
            "Accept-Language": "fr-FR;q=1, io-FR;q=0.9",
            "featureCode": self._feature_code,
            "osVersion": "26.2",
            "Accept": "*/*",
        }
        if self._session_id:
            headers["sessionId"] = self._session_id
        if "customno" in self._user_info:
            headers["customno"] = self._user_info["customno"]
        if "areaId" in self._user_info:
            headers["areaId"] = str(self._user_info["areaId"])
        return headers

    async def _session_ensure(self) -> ClientSession:
        """Ensure a valid session exists."""
        if self._session is None or self._session.closed:
            self._session = ClientSession()
        return self._session

    async def async_close(self) -> None:
        """Close the session."""
        if self._owns_session and self._session and not self._session.closed:
            await self._session.close()

    async def _handle_login_error(self, code: str, error_msg: str) -> NoReturn:
        """Turn a failed login meta code into a typed, actionable exception."""
        # The cloud rejects a feature code it has never seen. Depending on the
        # firmware it answers either 6002, or a localised "hardware feature
        # code verification failed" message; both mean the same thing, so match
        # on the message too rather than on the code alone.
        needs_enrolment = (
            code in (CODE_MFA_REQUIRED, CODE_MFA_INVALID)
            or "\u7279\u5f81\u7801" in error_msg  # 特征码 = "feature code"
        )

        if needs_enrolment:
            # Deliberately do NOT request a code here. Home Assistant retries
            # setup on a backoff, and each retry would send a fresh code that
            # invalidates the previous one, so the user could never type a
            # valid one. The code is requested by the reauth flow instead,
            # once, when the form is actually shown.
            _LOGGER.warning(
                "This Home Assistant terminal is not enrolled on the account "
                "(code %s: %s). Enrol it from the integration's reauth dialog.",
                code,
                error_msg,
            )
            raise NexecurMfaRequired(
                f"Terminal enrolment required [{code}]: {error_msg}"
            )

        reason = AUTH_ERROR_MESSAGES.get(code, error_msg)
        _LOGGER.error("Login failed [%s]: %s", code, reason)
        raise AUTH_ERROR_EXCEPTIONS.get(code, NexecurAuthError)(
            f"Login failed [{code}]: {reason}"
        )

    async def _async_refresh_session(self) -> bool:
        """Renew the session from the refresh token.

        Returns True when the session is usable afterwards. A False return
        means the caller has to fall back to a full login.
        """
        session = await self._session_ensure()
        url = f"{self._base_url}/v3/apigateway/login"
        data = {
            "refreshSessionId": self._rf_session_id,
            "featureCode": self._feature_code,
        }

        try:
            async with session.put(url, data=data, headers=self._get_headers(), timeout=30) as resp:
                resp.raise_for_status()
                res_json = await resp.json()
        except Exception as err:
            _LOGGER.warning("Could not refresh the Nexecur session: %s", err)
            return False

        meta = res_json.get("meta", {})
        code = str(meta.get("code"))
        if code != CODE_OK:
            # 403 means the refresh token itself is spent; anything else is
            # unexpected but equally unrecoverable without a fresh login.
            _LOGGER.info(
                "Session refresh refused [%s]: %s. Falling back to a full login.",
                code,
                meta.get("message", "Unknown error"),
            )
            return False

        info = res_json.get("sessionInfo", {})
        self._session_id = info.get("sessionId", "")
        self._rf_session_id = info.get("refreshSessionId", self._rf_session_id)
        if not self._session_id:
            return False

        _LOGGER.debug("Nexecur session refreshed without a new login")
        return True

    async def async_ensure_session(self) -> None:
        """Get a usable session, preferring a refresh over a new login.

        The cloud only trusts terminals it already knows, so a full login is a
        last resort: it triggers the enrolment challenge every single time.
        """
        # Keyed on the refresh token alone: callers clear _session_id when they
        # hit a 401, and that is exactly when a refresh is most useful.
        if self._rf_session_id:
            if await self._async_refresh_session():
                await self._fetch_devices()
                return
            # The stored session is dead; don't replay it against the API.
            self._session_id = ""
            self._rf_session_id = ""

        await self.async_login()

    async def async_send_mfa_code(self) -> None:
        """Ask the cloud to text a verification code for terminal enrolment."""
        session = await self._session_ensure()
        url = f"{self._base_url}/v3/sms/nologin/checkcode"
        data = {"from": self._account, "bizType": "TERMINAL_BIND"}

        try:
            async with session.post(url, data=data, headers=self._get_headers(), timeout=30) as resp:
                resp.raise_for_status()
                res_json = await resp.json()
        except Exception as err:
            raise NexecurAuthError(f"Could not request a verification code: {err}") from err

        meta = res_json.get("meta", {})
        if str(meta.get("code")) != CODE_OK:
            raise NexecurAuthError(
                f"Could not request a verification code: "
                f"[{meta.get('code')}] {meta.get('message', 'Unknown error')}"
            )
        _LOGGER.info("Verification code requested for terminal enrolment")

    async def async_login(self, sms_code: Optional[str] = None) -> None:
        """Authenticate with the Hikvision cloud.

        Pass ``sms_code`` to enrol this terminal's feature code on the account;
        this is required the first time a given feature code is used.
        """
        session = await self._session_ensure()
        url = f"{self._base_url}/v3/users/login/v2"

        data = {
            "account": self._account,
            "password": self._md5(self._password),
            "featureCode": self._feature_code,
            "cuName": "aVBob25l",  # Base64 for "iPhone"
            "pushExtJson": '{\n  "language" : "zh"\n}',
            "pushRegisterJson": "[]",
            # Enrolling a new terminal switches the request into TERMINAL_BIND
            # mode, which is what makes the cloud trust this feature code.
            "msgType": "3" if sms_code else "0",
            "bizType": "TERMINAL_BIND" if sms_code else "",
            "smsCode": sms_code or "",
            "imageCode": "",
            "latitude": "",
            "longitude": "",
            "redirect": "",
            "smsToken": "",
        }

        _LOGGER.debug("Logging in to Hikvision cloud with account: %s", self._account)

        try:
            async with session.post(url, data=data, headers=self._get_headers(), timeout=30) as resp:
                resp.raise_for_status()
                res_json = await resp.json()

            # Never log the full response: it contains the auth sessionId
            _LOGGER.debug("Login response meta: %s", res_json.get("meta"))

            meta = res_json.get("meta", {})
            code = str(meta.get("code"))
            if code != CODE_OK:
                error_msg = meta.get("message", "Unknown error")
                await self._handle_login_error(code, error_msg)

            login_session = res_json["loginSession"]
            self._session_id = login_session["sessionId"]
            self._rf_session_id = login_session.get("rfSessionId", "")
            self._user_info = res_json.get("loginUser", {})

            # Update base URL if redirected
            login_area = res_json.get("loginArea", {})
            if login_area.get("apiDomain"):
                # Always force HTTPS, even if the server returns a plain-http domain
                domain = login_area["apiDomain"].removeprefix("https://").removeprefix("http://")
                self._base_url = f"https://{domain}"

            _LOGGER.debug("Hikvision login successful for user: %s", self._user_info.get("username", "unknown"))

            # Fetch devices
            await self._fetch_devices()

        except NexecurError:
            raise
        except (ClientError, asyncio.TimeoutError) as err:
            # The cloud could not be reached: nothing says the credentials are wrong.
            raise NexecurError(f"Connection failed during login: {err}") from err
        except Exception as err:
            _LOGGER.error("Login error: %s", err)
            raise NexecurAuthError(f"Login error: {err}") from err

    async def _fetch_devices(self) -> None:
        """Fetch the list of devices from the cloud."""
        session = await self._session_ensure()
        url = f"{self._base_url}/v3/userdevices/v1/devices/pagelist"
        params = {
            "groupId": -1,
            "limit": 20,
            "offset": 0,
            "filter": "CLOUD,TIME_PLAN,CONNECTION,SWITCH,STATUS,WIFI,STATUS_EXT,NODISTURB,P2P,TTS,KMS,HIDDNS",
        }

        try:
            async with session.get(url, params=params, headers=self._get_headers(), timeout=30) as resp:
                resp.raise_for_status()
                data = await resp.json()

            self._devices = data.get("deviceInfos", [])
            if self._devices:
                self._current_device_serial = self._devices[0].get("deviceSerial", "")
                _LOGGER.info("Found %d device(s). Primary: %s", len(self._devices), self._current_device_serial)
            else:
                _LOGGER.warning("No devices found in account")

        except Exception as err:
            _LOGGER.error("Error fetching devices: %s", err)
            raise NexecurError(f"Error fetching devices: {err}") from err

    async def _get_security_info(self, device_serial: str) -> tuple[Optional[str], Optional[str]]:
        """Fetch security info (nonce, realm, salts) from the device."""
        username = self._user_info.get("username", "")
        payload = {
            "GetUserInfoByType": {
                "mode": "userName",
                "UserNameMode": {"userName": username},
            }
        }

        uri = "/ISAPI/Security/CloudUserManage/users/byType?format=json"
        _LOGGER.debug("Fetching security info for device %s...", device_serial)

        response = await self._send_isapi(device_serial, "POST", uri, payload)

        raw_data = response.get("data", "")
        meta = response.get("meta", {})
        if meta.get("code") == 200 and raw_data:
            # Parse the response
            if "HTTP/1.1 200 OK" in raw_data:
                body_match = re.search(r"\r\n\r\n({.*})", raw_data, re.DOTALL)
                json_body = body_match.group(1) if body_match else raw_data
            else:
                json_body = raw_data

            try:
                data_obj = json.loads(json_body)
                nonce = data_obj.get("nonce")
                realm = data_obj.get("realm", "DVRNVRDVS")

                # Extract salts
                salt = None
                salt2 = None
                auth_hash = None
                if "List" in data_obj and len(data_obj["List"]) > 0:
                    cum = data_obj["List"][0].get("CloudUserManage", {})
                    salt = cum.get("salt")
                    salt2 = cum.get("salt2")
                    auth_hash = cum.get("userNameSessionAuthInfo")

                self._security_info = {
                    "nonce": nonce,
                    "realm": realm,
                    "salt": salt,
                    "salt2": salt2,
                    "auth_hash": auth_hash,
                }

                _LOGGER.debug("Security info obtained - Nonce: %s, Realm: %s", nonce, realm)
                return nonce, realm

            except json.JSONDecodeError as err:
                _LOGGER.error("Failed to parse security info JSON: %s", err)

        _LOGGER.warning("Failed to retrieve security info")
        return None, None

    def _calculate_digest_auth(self, method: str, uri: str, nonce: str, realm: str) -> str:
        """Calculate digest authentication header."""
        # Strip control characters: this value ends up in a hand-built HTTP
        # header inside the ISAPI tunnel, so CR/LF would allow header injection
        username = re.sub(r"[\r\n]", "", self._user_info.get("username", self._account))

        # Derive password using salts
        auth_password = self._security_info.get("auth_hash")
        salt1 = self._security_info.get("salt")
        salt2 = self._security_info.get("salt2")

        if not auth_password and salt1 and salt2:
            # Compute salted hash
            md5_pass = hashlib.md5(self._password.encode()).hexdigest().lower()
            h1_input = f"{username}{salt1}{md5_pass}"
            h1 = hashlib.sha256(h1_input.encode()).hexdigest().lower()

            h2_input = f"{username}{salt2}{h1}"
            auth_password = hashlib.sha256(h2_input.encode()).hexdigest().lower()

        if not auth_password:
            auth_password = self._password

        # Standard Digest Authentication
        ha1 = hashlib.md5(f"{username}:{realm}:{auth_password}".encode()).hexdigest().lower()
        ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest().lower()
        response = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest().lower()

        return (
            f'Digest username="{username}", realm="{realm}", nonce="{nonce}", '
            f'uri="{uri}", response="{response}", UserType="Operator"'
        )

    async def _send_isapi(
        self,
        device_serial: str,
        method: str,
        uri: str,
        payload: Optional[Dict[str, Any]] = None,
        digest_auth: Optional[str] = None,
        _retry: bool = True,
    ) -> Dict[str, Any]:
        """Send an ISAPI command through the cloud tunnel."""
        session = await self._session_ensure()
        tunnel_url = f"{self._base_url}/v3/userdevices/v1/isapi"

        inner_headers = f"{method} {uri} HTTP/1.1\r\n"
        inner_headers += "UserType: Operator\r\n"
        if digest_auth:
            inner_headers += f"Authorization: {digest_auth}\r\n"
        inner_headers += "\r\n"

        inner_body = json.dumps(payload) if payload else ""
        api_data = inner_headers + inner_body

        body_params = {
            "deviceSerial": device_serial,
            "apiKey": "todo",
            "apiData": api_data,
        }

        _LOGGER.debug("ISAPI tunnel request: %s %s", method, uri)

        try:
            async with session.post(tunnel_url, data=body_params, headers=self._get_headers(), timeout=30) as resp:
                # Check for 401 Unauthorized - session expired
                if resp.status == 401 and _retry:
                    _LOGGER.warning(
                        "Session expired (401) for device %s, %s %s - attempting to re-authenticate...",
                        device_serial,
                        method,
                        uri,
                    )
                    self._session_id = ""
                    try:
                        await self.async_ensure_session()
                        # Retry the request once with new session
                        return await self._send_isapi(device_serial, method, uri, payload, digest_auth, _retry=False)
                    except Exception as login_err:
                        _LOGGER.error(
                            "Failed to re-authenticate for device %s, %s %s: %s",
                            device_serial,
                            method,
                            uri,
                            login_err,
                        )
                        return {"meta": {"code": 401}, "data": ""}
                
                resp.raise_for_status()
                return await resp.json()
        except Exception as err:
            _LOGGER.error("ISAPI tunnel error for %s %s: %s", method, uri, err)
            return {"meta": {"code": 500}, "data": ""}

    async def _execute_isapi_command(
        self,
        device_serial: str,
        method: str,
        uri: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> tuple[bool, str]:
        """Execute an authenticated ISAPI command."""
        nonce, realm = await self._get_security_info(device_serial)

        auth_header = None
        if nonce and realm:
            auth_header = self._calculate_digest_auth(method, uri, nonce, realm)

        response = await self._send_isapi(device_serial, method, uri, payload, auth_header)

        raw_response = response.get("data", "")
        status_code = 0
        match = re.search(r"HTTP/1\.1 (\d+)", raw_response)
        if match:
            status_code = int(match.group(1))

        if status_code in [200, 201, 204] and "Unauthorized" not in raw_response:
            return True, raw_response

        return False, raw_response

    def _get_last_known_or_default_state(self) -> NexecurState:
        """Return the last known state, or raise if the real state was never observed.

        Never default to "disarmed": showing a disarmed panel while the alarm
        may actually be armed is a fail-open for a security system. Raising
        makes the coordinator mark the entity unavailable instead.
        """
        if self._last_known_state is not None:
            _LOGGER.debug("Returning last known state: status=%d", self._last_known_state.status)
            return self._last_known_state
        raise NexecurError("Alarm status unavailable and no previously known state")

    async def async_get_status(self) -> NexecurState:
        """Get the current alarm status."""
        if not self._session_id:
            await self.async_ensure_session()

        if not self._current_device_serial:
            _LOGGER.warning("No device serial available")
            # Return last known state if available, otherwise default
            return self._get_last_known_or_default_state()

        payload = {
            "AlarmHostStatusCond": {
                "communiStatus": True,
                "subSys": True,
                "hostStatus": True,
                "battery": True,
                "zoneList": True,
                "exDevStatus": True,
            }
        }

        success, raw_response = await self._execute_isapi_command(
            self._current_device_serial,
            "POST",
            "/ISAPI/SecurityCP/status/host?format=json",
            payload,
        )

        # Parse the status from response
        status = 0  # Default: disarmed
        raw_data: Dict[str, Any] = {"devices": self._devices}
        parsed_successfully = False

        if success:
            # Try to parse JSON from the response
            try:
                # Find JSON in the response
                json_match = re.search(r"\r\n\r\n({.*})", raw_response, re.DOTALL)
                if json_match:
                    status_data = json.loads(json_match.group(1))
                    raw_data["status_response"] = status_data

                    alarm_host_status = status_data.get("AlarmHostStatus", {})

                    # Parse subsystem status
                    # The API returns "arming" field with values: "disarm", "away", "stay"
                    sub_sys_list = alarm_host_status.get("SubSysList", [])
                    if sub_sys_list:
                        for sub_sys in sub_sys_list:
                            arm_status = sub_sys.get("SubSys", {}).get("arming", "")
                            _LOGGER.debug("SubSys arming status: %s", arm_status)
                            if arm_status == "away":
                                status = 2
                                break
                            elif arm_status == "stay":
                                status = 1
                                break
                            elif arm_status == "disarm":
                                status = 0

                    # Extract sub-devices: zones, keypads, sirens
                    zone_list = alarm_host_status.get("ZoneList", [])
                    raw_data["zones"] = [z.get("Zone", {}) for z in zone_list if z.get("Zone")]

                    ex_dev_status = alarm_host_status.get("ExDevStatus", {})
                    keypad_list = ex_dev_status.get("KeypadList", [])
                    raw_data["keypads"] = [k.get("Keypad", {}) for k in keypad_list if k.get("Keypad")]

                    siren_list = ex_dev_status.get("SirenList", [])
                    raw_data["sirens"] = [s.get("Siren", {}) for s in siren_list if s.get("Siren")]

                    # Extract base station data (HostStatus, CommuniStatus, BatteryList)
                    host_status = alarm_host_status.get("HostStatus", {})
                    if host_status:
                        raw_data["HostStatus"] = host_status

                    communi_status = alarm_host_status.get("CommuniStatus", {})
                    if communi_status:
                        raw_data["CommuniStatus"] = communi_status

                    battery_list = alarm_host_status.get("BatteryList", [])
                    if battery_list:
                        raw_data["BatteryList"] = battery_list

                    _LOGGER.debug(
                        "Parsed alarm status: %d, zones: %d, keypads: %d, sirens: %d",
                        status,
                        len(raw_data["zones"]),
                        len(raw_data["keypads"]),
                        len(raw_data["sirens"]),
                    )
                    parsed_successfully = True
            except (json.JSONDecodeError, KeyError) as err:
                _LOGGER.warning("Could not parse status response: %s - returning last known state", err)
                return self._get_last_known_or_default_state()
        else:
            # API call failed - return last known state if available
            _LOGGER.warning("Failed to get alarm status, returning last known state")
            return self._get_last_known_or_default_state()

        # Hikvision panels typically support both modes
        new_state = NexecurState(
            status=status,
            panel_sp1_available=True,
            panel_sp2_available=True,
            raw=raw_data,
        )
        
        # Store this as the last known valid state (only if we successfully parsed the response)
        if parsed_successfully:
            self._last_known_state = new_state
        
        return new_state

    async def async_get_sub_devices(self) -> Dict[str, List[Dict[str, Any]]]:
        """Fetch all sub-devices (zones, keypads, sirens) with pagination."""
        if not self._session_id:
            await self.async_ensure_session()

        if not self._current_device_serial:
            return {"zones": [], "keypads": [], "sirens": []}

        all_zones: List[Dict[str, Any]] = []
        all_keypads: List[Dict[str, Any]] = []
        all_sirens: List[Dict[str, Any]] = []

        search_id = ""
        position = 1
        page_size = 10

        while True:
            payload = {
                "AlarmHostStatusCond": {
                    "pagingQueryCond": {
                        "maxResults": page_size,
                        "searchID": search_id if search_id else "0",
                        "searchResultPosition": position,
                    }
                }
            }

            success, raw_response = await self._execute_isapi_command(
                self._current_device_serial,
                "POST",
                "/ISAPI/SecurityCP/status/host?format=json",
                payload,
            )

            if not success:
                _LOGGER.warning("Failed to fetch sub-devices page at position %d", position)
                break

            try:
                json_match = re.search(r"\r\n\r\n({.*})", raw_response, re.DOTALL)
                if not json_match:
                    break

                data = json.loads(json_match.group(1))
                alarm_host_status = data.get("AlarmHostStatus", {})

                # Collect zones
                zone_list = alarm_host_status.get("ZoneList", [])
                for z in zone_list:
                    zone_data = z.get("Zone")
                    if zone_data:
                        all_zones.append(zone_data)

                # Collect keypads
                ex_dev_status = alarm_host_status.get("ExDevStatus", {})
                keypad_list = ex_dev_status.get("KeypadList", [])
                for k in keypad_list:
                    keypad_data = k.get("Keypad")
                    if keypad_data:
                        all_keypads.append(keypad_data)

                # Collect sirens
                siren_list = ex_dev_status.get("SirenList", [])
                for s in siren_list:
                    siren_data = s.get("Siren")
                    if siren_data:
                        all_sirens.append(siren_data)

                # Check pagination
                query_result = alarm_host_status.get("pagingQueryResult", {})
                new_search_id = query_result.get("searchID")
                if new_search_id:
                    search_id = new_search_id

                num_matches = query_result.get("numOfMatches", 0)
                total_matches = query_result.get("totalMatches", 0)

                if position + num_matches > total_matches or num_matches == 0:
                    break

                position += num_matches

            except (json.JSONDecodeError, KeyError, AttributeError) as err:
                _LOGGER.warning("Error parsing sub-devices response: %s", err)
                break

        _LOGGER.debug(
            "Fetched sub-devices: %d zones, %d keypads, %d sirens",
            len(all_zones),
            len(all_keypads),
            len(all_sirens),
        )

        return {
            "zones": all_zones,
            "keypads": all_keypads,
            "sirens": all_sirens,
        }

    async def async_set_armed(self, armed: bool) -> None:
        """Arm or disarm the alarm (legacy method)."""
        if armed:
            await self.async_set_armed_away()
        else:
            await self._disarm()

    async def async_set_armed_home(self) -> None:
        """Set alarm to home/stay mode."""
        if not self._session_id:
            await self.async_ensure_session()

        if not self._current_device_serial:
            raise NexecurError("No device available")

        payload = {"subSysArmList": [{"armType": "stay", "operationMode": "all"}]}

        success, response = await self._execute_isapi_command(
            self._current_device_serial,
            "POST",
            "/ISAPI/SecurityCP/ArmAndsystemFault?format=json",
            payload,
        )

        if not success:
            _LOGGER.error("Failed to arm stay: %s", response)
            raise NexecurError("Failed to arm stay")

        _LOGGER.info("Alarm armed in stay mode")

    async def async_set_armed_away(self) -> None:
        """Set alarm to away mode."""
        if not self._session_id:
            await self.async_ensure_session()

        if not self._current_device_serial:
            raise NexecurError("No device available")

        payload = {"subSysArmList": [{"armType": "away", "operationMode": "all"}]}

        success, response = await self._execute_isapi_command(
            self._current_device_serial,
            "POST",
            "/ISAPI/SecurityCP/ArmAndsystemFault?format=json",
            payload,
        )

        if not success:
            _LOGGER.error("Failed to arm away: %s", response)
            raise NexecurError("Failed to arm away")

        _LOGGER.info("Alarm armed in away mode")

    async def _disarm(self) -> None:
        """Disarm the alarm."""
        if not self._session_id:
            await self.async_ensure_session()

        if not self._current_device_serial:
            raise NexecurError("No device available")

        payload = {"SubSysList": [{"SubSys": {"id": 1}}]}

        success, response = await self._execute_isapi_command(
            self._current_device_serial,
            "PUT",
            "/ISAPI/SecurityCP/control/disarm?format=json",
            payload,
        )

        if not success:
            _LOGGER.error("Failed to disarm: %s", response)
            raise NexecurError("Failed to disarm")

        _LOGGER.info("Alarm disarmed")

    async def async_get_stream(self, device_serial: str) -> Optional[str]:
        """Get stream URL for a camera device.

        Note: Camera streaming is not yet implemented for Hikvision.
        This is a placeholder for future implementation.
        """
        _LOGGER.warning("Camera streaming not yet implemented for Hikvision panels")
        return None

    @property
    def id_device(self) -> str:
        """Return the current device serial."""
        return self._current_device_serial

    @property
    def token(self) -> str:
        """Return the session ID."""
        return self._session_id

    @property
    def feature_code(self) -> str:
        """Return the terminal feature code, to be persisted by the caller."""
        return self._feature_code

    @property
    def rf_session_id(self) -> str:
        """Return the refresh token, to be persisted by the caller."""
        return self._rf_session_id

    @property
    def user_info(self) -> Dict[str, Any]:
        """Return the login user info; needed for headers after a refresh."""
        return self._user_info

    @property
    def api_domain(self) -> str:
        """Return the resolved API domain, so it survives a restart."""
        return self._base_url.removeprefix("https://")

    @property
    def devices(self) -> List[Dict[str, Any]]:
        """Return the list of devices."""
        return self._devices
