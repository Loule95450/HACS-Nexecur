from __future__ import annotations

import uuid

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    DOMAIN,
    CONF_ALARM_VERSION,
    CONF_ID_SITE,
    CONF_PASSWORD,
    CONF_DEVICE_NAME,
    CONF_PHONE,
    CONF_EMAIL,
    CONF_ACCOUNT,
    CONF_COUNTRY_CODE,
    CONF_SSID,
    CONF_FEATURE_CODE,
    CONF_SMS_CODE,
    CONF_LOGIN_METHOD,
    CONF_DISARM_CODE,
    CONF_ARM_CODE,
    CONF_INVERT_STATUS,
    CONF_USERNAME,
    CONF_SITE_ID,
    CONF_CLIENT_SECRET,
    CONF_PHONE_ID,
    CONF_REFRESH_TOKEN,
    ALARM_VERSION_VIDEOFIED,
    ALARM_VERSION_HIKVISION,
    ALARM_VERSION_MAPROTECTION,
    LOGIN_METHOD_PHONE,
    LOGIN_METHOD_EMAIL,
)
from .nexecur_api import (
    NexecurClient,
    NexecurAuthError,
    NexecurAccountLockedError,
    NexecurError,
    NexecurUnavailableError,
)
from .nexecur_api_maprotection import NexecurMaProtectionClient

# Step 1: Choose alarm version
VERSION_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ALARM_VERSION, default=ALARM_VERSION_VIDEOFIED): vol.In(
            {
                ALARM_VERSION_VIDEOFIED: "Mon Nexecur (Videofied)",
                ALARM_VERSION_HIKVISION: "Nexecur Protection (Hikvision)",
                ALARM_VERSION_MAPROTECTION: "Ma Protection Maison",
            }
        ),
    }
)

# Step 2a: Videofied credentials
VIDEOFIED_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ID_SITE): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_DEVICE_NAME, default="Home Assistant"): str,
        vol.Optional(CONF_DISARM_CODE): str,
        vol.Optional(CONF_ARM_CODE): str,
        vol.Optional(CONF_INVERT_STATUS, default=False): bool,
    }
)

# Step 2b: Hikvision - Choose login method
HIKVISION_METHOD_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_LOGIN_METHOD, default=LOGIN_METHOD_PHONE): vol.In(
            {
                LOGIN_METHOD_PHONE: "Téléphone",
                LOGIN_METHOD_EMAIL: "Email",
            }
        ),
    }
)

# Step 3a: Hikvision - Phone credentials
HIKVISION_PHONE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PHONE): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_COUNTRY_CODE, default="33"): str,
        vol.Optional(CONF_SSID, default=""): str,
        vol.Optional(CONF_DEVICE_NAME, default="Home Assistant"): str,
    }
)

# Step 3b: Hikvision - Email credentials
HIKVISION_EMAIL_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_SSID, default=""): str,
        vol.Optional(CONF_DEVICE_NAME, default="Home Assistant"): str,
    }
)

# Step 2c: Ma Protection credentials
MAPROTECTION_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_CLIENT_SECRET, default=""): str,
        vol.Optional(CONF_DEVICE_NAME, default="Home Assistant"): str,
        vol.Optional(CONF_DISARM_CODE): str,
        vol.Optional(CONF_ARM_CODE): str,
    }
)

# Re-auth: enrol this terminal with the code received by SMS
REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_SMS_CODE): str,
    }
)


# Options flow using custom class with selects
class NexecurOptionsFlow(config_entries.OptionsFlow):
    """Custom options flow with selects."""

    def __init__(self, entry):
        self.entry = entry

    async def async_step_init(self, user_input=None):
        """Show options with selects."""
        entry_data = dict(self.entry.data) if self.entry.data else {}
        
        disarm_code = entry_data.get(CONF_DISARM_CODE, "")
        arm_code = entry_data.get(CONF_ARM_CODE, "")
        invert_status = entry_data.get(CONF_INVERT_STATUS, False)
        
        # Determine state
        has_disarm_code = bool(disarm_code)
        has_arm_code = bool(arm_code)
        same_code = has_disarm_code and has_arm_code and disarm_code == arm_code
        
        if user_input is not None:
            # Handle form submission
            enable_disarm = user_input.get("enable_disarm", "no") == "yes"
            enable_arm = user_input.get("enable_arm", "no") == "yes"
            use_same_code = user_input.get("use_same_code", "yes") == "yes"
            
            # Start with existing data to preserve values not in form
            new_data = dict(entry_data)
            
            # Handle disarm code
            if enable_disarm:
                # Keep existing or use new
                new_disarm = user_input.get(CONF_DISARM_CODE, "")
                if new_disarm:
                    new_data[CONF_DISARM_CODE] = new_disarm
            else:
                new_data.pop(CONF_DISARM_CODE, None)
            
            # Handle arm code - can be set even without disarm code
            if enable_arm:
                if use_same_code:
                    # Use same code as disarm
                    new_data[CONF_ARM_CODE] = new_data.get(CONF_DISARM_CODE, "")
                else:
                    new_arm = user_input.get("arm_code_separate", "")
                    if new_arm:
                        new_data[CONF_ARM_CODE] = new_arm
            else:
                new_data.pop(CONF_ARM_CODE, None)
            
            # Handle invert status
            new_data[CONF_INVERT_STATUS] = user_input.get(CONF_INVERT_STATUS, False)
            
            self.hass.config_entries.async_update_entry(self.entry, data=new_data)
            return self.async_create_entry(title="", data={})

        # Build schema based on current state
        schema = {}
        
        # Disarm section - show info and locked toggle
        if has_disarm_code:
            schema[vol.Required("disarm_info", default="✅ Code de désarmement défini")] = str
        else:
            schema[vol.Required("enable_disarm", default="no")] = vol.In(["yes", "no"])
        
        # Arm section - show options based on state
        if same_code:
            schema[vol.Required("arm_info", default="✅ Même code que désarmement")] = str
        elif has_arm_code:
            schema[vol.Required("enable_arm", default="yes")] = vol.In(["yes", "no"])
            schema[vol.Required("use_same_code", default="no")] = vol.In(["yes", "no"])
            schema[vol.Required("arm_code_separate", default=arm_code)] = str
        else:
            schema[vol.Required("enable_arm", default="no")] = vol.In(["yes", "no"])
        
        # Invert status option (Videofied only)
        alarm_version = entry_data.get(CONF_ALARM_VERSION, ALARM_VERSION_VIDEOFIED)
        if alarm_version == ALARM_VERSION_VIDEOFIED:
            schema[vol.Required(CONF_INVERT_STATUS, default=invert_status)] = bool

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(schema),
        )


class NexecurConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    # One-shot guard: only request an enrolment code once per reauth flow.
    _enrolment_code_sent = False

    VERSION = 3

    def __init__(self):
        self._alarm_version: str = ""
        self._login_method: str = ""
        self._data: dict = {}
        self._sites: dict = {}

    async def async_step_user(self, user_input=None):
        """Step 1: Choose alarm version."""
        errors = {}
        if user_input is not None:
            self._alarm_version = user_input[CONF_ALARM_VERSION]
            self._data[CONF_ALARM_VERSION] = self._alarm_version

            if self._alarm_version == ALARM_VERSION_VIDEOFIED:
                return await self.async_step_videofied()
            elif self._alarm_version == ALARM_VERSION_MAPROTECTION:
                return await self.async_step_maprotection()
            else:
                return await self.async_step_hikvision_method()

        return self.async_show_form(
            step_id="user",
            data_schema=VERSION_SCHEMA,
            errors=errors,
        )

    async def async_step_videofied(self, user_input=None):
        """Step 2a: Configure Videofied alarm."""
        errors = {}
        if user_input is not None:
            client = NexecurClient(
                id_site=user_input[CONF_ID_SITE],
                password=user_input[CONF_PASSWORD],
                device_name=user_input.get(CONF_DEVICE_NAME, "Home Assistant"),
            )
            try:
                await client.async_login()
            except NexecurAccountLockedError:
                errors["base"] = "account_locked"
            except NexecurAuthError:
                errors["base"] = "auth"
            except NexecurUnavailableError:
                # Nothing proves the PIN is wrong: the service or the panel is down.
                errors["base"] = "service_unavailable"
            except Exception:
                errors["base"] = "unknown"
            else:
                self._data.update(user_input)
                await self.async_set_unique_id(f"videofied_{user_input[CONF_ID_SITE]}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Nexecur Videofied {user_input[CONF_ID_SITE]}",
                    data=self._data,
                )

        return self.async_show_form(
            step_id="videofied",
            data_schema=VIDEOFIED_SCHEMA,
            errors=errors,
        )

    async def async_step_hikvision_method(self, user_input=None):
        """Step 2b: Choose Hikvision login method (phone or email)."""
        errors = {}
        if user_input is not None:
            self._login_method = user_input[CONF_LOGIN_METHOD]
            self._data[CONF_LOGIN_METHOD] = self._login_method

            if self._login_method == LOGIN_METHOD_PHONE:
                return await self.async_step_hikvision_phone()
            else:
                return await self.async_step_hikvision_email()

        return self.async_show_form(
            step_id="hikvision_method",
            data_schema=HIKVISION_METHOD_SCHEMA,
            errors=errors,
        )

    async def async_step_hikvision_phone(self, user_input=None):
        """Step 3a: Configure Hikvision with phone number."""
        errors = {}
        if user_input is not None:
            from .nexecur_api_hikvision import (
                NexecurHikvisionClient,
                NexecurAccountLockedError as HikLockedError,
                NexecurAuthError as HikAuthError,
                NexecurUnknownAccountError as HikUnknownAccountError,
            )

            client = NexecurHikvisionClient(
                phone=user_input[CONF_PHONE],
                password=user_input[CONF_PASSWORD],
                country_code=user_input.get(CONF_COUNTRY_CODE, "33"),
                ssid=user_input.get(CONF_SSID, ""),
                device_name=user_input.get(CONF_DEVICE_NAME, "Home Assistant"),
            )
            try:
                await client.async_login()
            except HikUnknownAccountError:
                # The two clouds hold different accounts: this is nearly always
                # a Videofied user who picked the Hikvision version.
                errors["base"] = "unknown_account"
            except HikLockedError:
                errors["base"] = "account_locked"
            except HikAuthError:
                errors["base"] = "auth"
            except Exception:
                errors["base"] = "unknown"
            else:
                self._data.update(user_input)
                # Store account for unified access
                self._data[CONF_ACCOUNT] = user_input[CONF_PHONE]
                # Keep the session the cloud just handed us: re-logging in from
                # this terminal later would trigger the enrolment challenge.
                from . import hikvision_session_data

                self._data.update(hikvision_session_data(client))
                await self.async_set_unique_id(f"hikvision_{user_input[CONF_PHONE]}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Nexecur Hikvision {user_input[CONF_PHONE]}",
                    data=self._data,
                )
            finally:
                await client.async_close()

        return self.async_show_form(
            step_id="hikvision_phone",
            data_schema=HIKVISION_PHONE_SCHEMA,
            errors=errors,
        )

    async def async_step_hikvision_email(self, user_input=None):
        """Step 3b: Configure Hikvision with email."""
        errors = {}
        if user_input is not None:
            from .nexecur_api_hikvision import (
                NexecurHikvisionClient,
                NexecurAccountLockedError as HikLockedError,
                NexecurAuthError as HikAuthError,
                NexecurUnknownAccountError as HikUnknownAccountError,
            )

            client = NexecurHikvisionClient(
                phone=user_input[CONF_EMAIL],  # API uses same param
                password=user_input[CONF_PASSWORD],
                country_code="",  # Not needed for email
                ssid=user_input.get(CONF_SSID, ""),
                device_name=user_input.get(CONF_DEVICE_NAME, "Home Assistant"),
            )
            try:
                await client.async_login()
            except HikUnknownAccountError:
                # The two clouds hold different accounts: this is nearly always
                # a Videofied user who picked the Hikvision version.
                errors["base"] = "unknown_account"
            except HikLockedError:
                errors["base"] = "account_locked"
            except HikAuthError:
                errors["base"] = "auth"
            except Exception:
                errors["base"] = "unknown"
            else:
                self._data.update(user_input)
                # Store account for unified access
                self._data[CONF_ACCOUNT] = user_input[CONF_EMAIL]
                # Keep the session the cloud just handed us: re-logging in from
                # this terminal later would trigger the enrolment challenge.
                from . import hikvision_session_data

                self._data.update(hikvision_session_data(client))
                await self.async_set_unique_id(f"hikvision_{user_input[CONF_EMAIL]}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Nexecur Hikvision {user_input[CONF_EMAIL]}",
                    data=self._data,
                )
            finally:
                await client.async_close()

        return self.async_show_form(
            step_id="hikvision_email",
            data_schema=HIKVISION_EMAIL_SCHEMA,
            errors=errors,
        )

    async def async_step_maprotection(self, user_input=None):
        """Step 2c: Configure a Ma Protection account."""
        errors = {}
        if user_input is not None:
            # One stable phoneId per install, generated once.
            phone_id = self._data.get(CONF_PHONE_ID) or uuid.uuid4().hex
            client = NexecurMaProtectionClient(
                username=user_input[CONF_USERNAME],
                password=user_input[CONF_PASSWORD],
                phone_id=phone_id,
                client_secret=user_input.get(CONF_CLIENT_SECRET, ""),
                device_name=user_input.get(CONF_DEVICE_NAME, "Home Assistant"),
                session=async_get_clientsession(self.hass),
            )
            try:
                await client.async_login()
                sites = await client.async_get_sites()
            except NexecurAuthError:
                errors["base"] = "auth"
            except NexecurError:
                errors["base"] = "service_unavailable"
            except Exception:
                errors["base"] = "unknown"
            else:
                if not sites:
                    errors["base"] = "no_sites"
                else:
                    # Keep the credentials, the generated phoneId and the fresh
                    # refresh token so the entry survives restarts.
                    self._data.update(
                        {
                            CONF_USERNAME: user_input[CONF_USERNAME],
                            CONF_PASSWORD: user_input[CONF_PASSWORD],
                            CONF_ACCOUNT: user_input[CONF_USERNAME],
                            CONF_CLIENT_SECRET: user_input.get(CONF_CLIENT_SECRET, ""),
                            CONF_DEVICE_NAME: user_input.get(
                                CONF_DEVICE_NAME, "Home Assistant"
                            ),
                            CONF_PHONE_ID: phone_id,
                            CONF_REFRESH_TOKEN: client.refresh_token,
                        }
                    )
                    if user_input.get(CONF_DISARM_CODE):
                        self._data[CONF_DISARM_CODE] = user_input[CONF_DISARM_CODE]
                    if user_input.get(CONF_ARM_CODE):
                        self._data[CONF_ARM_CODE] = user_input[CONF_ARM_CODE]

                    self._sites = {
                        site["siteId"]: site.get("name") or site["siteId"]
                        for site in sites
                        if site.get("siteId")
                    }
                    if len(self._sites) == 1:
                        site_id = next(iter(self._sites))
                        return await self._create_maprotection_entry(site_id)
                    return await self.async_step_maprotection_site()

        return self.async_show_form(
            step_id="maprotection",
            data_schema=MAPROTECTION_SCHEMA,
            errors=errors,
        )

    async def async_step_maprotection_site(self, user_input=None):
        """Pick which site to control when the account has several."""
        if user_input is not None:
            return await self._create_maprotection_entry(user_input[CONF_SITE_ID])

        return self.async_show_form(
            step_id="maprotection_site",
            data_schema=vol.Schema(
                {vol.Required(CONF_SITE_ID): vol.In(self._sites)}
            ),
        )

    async def _create_maprotection_entry(self, site_id: str):
        """Finalise a Ma Protection entry for the chosen site."""
        self._data[CONF_SITE_ID] = site_id
        await self.async_set_unique_id(f"maprotection_{site_id}")
        self._abort_if_unique_id_configured()
        name = self._sites.get(site_id, site_id)
        return self.async_create_entry(
            title=f"Nexecur Ma Protection {name}",
            data=self._data,
        )

    async def async_step_reauth(self, entry_data):
        """Handle re-authentication triggered by ConfigEntryAuthFailed."""
        self._enrolment_code_sent = False
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        """Enrol this terminal by confirming the code sent by SMS.

        Updates the existing entry: the unique ID, entities and their history
        are preserved, so nothing has to be set up again.
        """
        from .nexecur_api_hikvision import (
            NexecurHikvisionClient,
            NexecurAuthError as HikAuthError,
            NexecurMfaRequired,
        )

        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        errors = {}
        account = (
            entry.data.get(CONF_ACCOUNT)
            or entry.data.get(CONF_PHONE)
            or entry.data.get(CONF_EMAIL, "")
        )
        client = NexecurHikvisionClient(
            phone=account,
            password=entry.data[CONF_PASSWORD],
            country_code=entry.data.get(CONF_COUNTRY_CODE, "33"),
            ssid=entry.data.get(CONF_SSID, ""),
            device_name=entry.data.get(CONF_DEVICE_NAME, "Home Assistant"),
            # Enrol the very feature code the code was issued for.
            feature_code=entry.data.get(CONF_FEATURE_CODE),
        )

        try:
            if user_input is None:
                # First time the form is shown: request exactly one code, so the
                # one the user is about to read stays the valid one.
                if not self._enrolment_code_sent:
                    try:
                        await client.async_send_mfa_code()
                    except HikAuthError:
                        errors["base"] = "code_request_failed"
                    else:
                        self._enrolment_code_sent = True
            else:
                try:
                    await client.async_login(sms_code=user_input[CONF_SMS_CODE].strip())
                except NexecurMfaRequired:
                    errors["base"] = "invalid_sms_code"
                except HikAuthError:
                    errors["base"] = "auth"
                except Exception:
                    errors["base"] = "unknown"
                else:
                    from . import hikvision_session_data

                    self.hass.config_entries.async_update_entry(
                        entry,
                        data={**entry.data, **hikvision_session_data(client)},
                    )
                    await self.hass.config_entries.async_reload(entry.entry_id)
                    return self.async_abort(reason="reauth_successful")
        finally:
            await client.async_close()

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return NexecurOptionsFlow(config_entry)
