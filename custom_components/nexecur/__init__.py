from __future__ import annotations

from datetime import timedelta
import logging
from typing import Union

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    DOMAIN,
    PLATFORMS,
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
    CONF_SESSION_ID,
    CONF_RF_SESSION_ID,
    CONF_USER_INFO,
    CONF_API_DOMAIN,
    CONF_INVERT_STATUS,
    CONF_USERNAME,
    CONF_SITE_ID,
    CONF_CLIENT_SECRET,
    CONF_PHONE_ID,
    CONF_REFRESH_TOKEN,
    ALARM_VERSION_VIDEOFIED,
    ALARM_VERSION_HIKVISION,
    ALARM_VERSION_MAPROTECTION,
)
from .device_removal import is_stale_sub_device
from .nexecur_api import NexecurAuthError, NexecurClient, NexecurError
from .nexecur_api_hikvision import (
    NexecurHikvisionClient,
    NexecurAuthError as HikvisionAuthError,
    NexecurError as HikvisionError,
    NexecurMfaRequired,
)
from .nexecur_api_maprotection import NexecurMaProtectionClient

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=30)

# Keys from raw API responses that must never reach coordinator.data:
# they would end up exposed in entity state attributes
SENSITIVE_RAW_KEYS = {"token", "password", "pin", "salt", "pwd", "sessionId", "session_id"}

# Type alias for all client types
NexecurClientType = Union[
    NexecurClient, NexecurHikvisionClient, NexecurMaProtectionClient
]


def _get_alarm_version(entry: ConfigEntry) -> str:
    """Get the alarm version from entry data, with backward compatibility."""
    # For backward compatibility: if no alarm_version key, assume Videofied
    return entry.data.get(CONF_ALARM_VERSION, ALARM_VERSION_VIDEOFIED)


# Entry keys that hold a rotating session rather than user configuration.
# They change on their own during normal operation, so a change to one of them
# must not be mistaken for the user editing the entry.
SESSION_KEYS = frozenset(
    {
        CONF_FEATURE_CODE,
        CONF_SESSION_ID,
        CONF_RF_SESSION_ID,
        CONF_USER_INFO,
        CONF_API_DOMAIN,
        CONF_REFRESH_TOKEN,
    }
)


def _reload_signature(entry: ConfigEntry) -> tuple:
    """The part of an entry that actually warrants a reload when it changes."""
    return (
        {k: v for k, v in entry.data.items() if k not in SESSION_KEYS},
        dict(entry.options),
    )


def hikvision_session_data(client: NexecurHikvisionClient) -> dict:
    """Everything about a Hikvision client that must survive a restart."""
    return {
        CONF_FEATURE_CODE: client.feature_code,
        CONF_SESSION_ID: client.token,
        CONF_RF_SESSION_ID: client.rf_session_id,
        CONF_USER_INFO: client.user_info,
        CONF_API_DOMAIN: client.api_domain,
    }


def _persist_session(
    hass: HomeAssistant, entry: ConfigEntry, client: NexecurHikvisionClient
) -> None:
    """Write the current session back to the entry when it changed.

    Entries created before session persistence get one written on their next
    successful setup, so existing installs upgrade without being reconfigured.
    """
    fresh = hikvision_session_data(client)
    if all(entry.data.get(k) == v for k, v in fresh.items()):
        return
    hass.config_entries.async_update_entry(entry, data={**entry.data, **fresh})


def _persist_maprotection_token(
    hass: HomeAssistant, entry: ConfigEntry, client: NexecurMaProtectionClient
) -> None:
    """Keep the stored OAuth refresh token current when it rotates."""
    token = client.refresh_token
    if not token or entry.data.get(CONF_REFRESH_TOKEN) == token:
        return
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_REFRESH_TOKEN: token}
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.setdefault(DOMAIN, {})

    session = async_get_clientsession(hass)
    alarm_version = _get_alarm_version(entry)

    client: NexecurClientType

    if alarm_version == ALARM_VERSION_HIKVISION:
        # Hikvision client
        # Get account from new format (CONF_ACCOUNT) or legacy format (CONF_PHONE/CONF_EMAIL)
        account = entry.data.get(CONF_ACCOUNT) or entry.data.get(CONF_PHONE) or entry.data.get(CONF_EMAIL, "")

        client = NexecurHikvisionClient(
            phone=account,
            password=entry.data[CONF_PASSWORD],
            country_code=entry.data.get(CONF_COUNTRY_CODE, "33"),
            ssid=entry.data.get(CONF_SSID, ""),
            device_name=entry.data.get(CONF_DEVICE_NAME, "Home Assistant"),
            session=session,
            feature_code=entry.data.get(CONF_FEATURE_CODE),
            session_id=entry.data.get(CONF_SESSION_ID, ""),
            rf_session_id=entry.data.get(CONF_RF_SESSION_ID, ""),
            user_info=entry.data.get(CONF_USER_INFO),
            api_domain=entry.data.get(CONF_API_DOMAIN, ""),
        )
        try:
            # Refresh the stored session rather than logging in again: a fresh
            # login from an untrusted terminal is what triggers the challenge.
            await client.async_ensure_session()
        except NexecurMfaRequired as err:
            # Keep the feature code the challenge was issued against.
            _persist_session(hass, entry, client)
            raise ConfigEntryAuthFailed(str(err)) from err
        except HikvisionAuthError as err:
            # The reauth flow only enrols the terminal by SMS; a rejected
            # password needs the entry set up again.
            raise ConfigEntryError(str(err)) from err
        except HikvisionError as err:
            raise ConfigEntryNotReady(str(err)) from err

        _persist_session(hass, entry, client)
        _LOGGER.debug(
            "Nexecur Hikvision setup: session=%s account=%s",
            "obtained" if client.token else "missing",
            account[:4] + "***" if account else "",
        )
    elif alarm_version == ALARM_VERSION_MAPROTECTION:
        client = NexecurMaProtectionClient(
            username=entry.data[CONF_USERNAME],
            password=entry.data[CONF_PASSWORD],
            phone_id=entry.data[CONF_PHONE_ID],
            site_id=entry.data[CONF_SITE_ID],
            client_secret=entry.data.get(CONF_CLIENT_SECRET, ""),
            device_name=entry.data.get(CONF_DEVICE_NAME, "Home Assistant"),
            session=session,
            refresh_token=entry.data.get(CONF_REFRESH_TOKEN, ""),
        )
        try:
            await client.async_login()
        except NexecurAuthError as err:
            raise ConfigEntryError(str(err)) from err
        except NexecurError as err:
            raise ConfigEntryNotReady(str(err)) from err
        _persist_maprotection_token(hass, entry, client)
        _LOGGER.debug(
            "Nexecur Ma Protection setup: token=%s site=%s",
            "obtained" if client.token else "missing",
            entry.data.get(CONF_SITE_ID),
        )
    else:
        # Videofied client (default)
        client = NexecurClient(
            id_site=entry.data[CONF_ID_SITE],
            password=entry.data[CONF_PASSWORD],
            device_name=entry.data.get(CONF_DEVICE_NAME, "Home Assistant"),
            session=session,
        )
        try:
            await client.async_login()
        except NexecurAuthError as err:
            raise ConfigEntryError(str(err)) from err
        except NexecurError as err:
            raise ConfigEntryNotReady(str(err)) from err

        _LOGGER.debug(
            "Nexecur Videofied setup: token=%s id_site=%s id_device=%s",
            "obtained" if getattr(client, "token", "") else "missing",
            entry.data.get(CONF_ID_SITE),
            getattr(client, "id_device", ""),
        )

        # Persist id_device to the entry for reuse (Videofied only)
        if not entry.data.get("id_device") and getattr(client, "id_device", None):
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, "id_device": client.id_device}
            )

    async def async_update():
        try:
            state = await client.async_get_status()

            # Start with existing coordinator data to preserve switch states
            data = coordinator.data.copy() if coordinator.data else {}

            # Update with current panel status. Strip credential-like keys from
            # the raw API response so they never leak into entity attributes.
            safe_raw = {
                k: v for k, v in (state.raw or {}).items() if k not in SENSITIVE_RAW_KEYS
            }
            data.update(
                {
                    "panel_status": state.status,
                    "panel_sp1_available": state.panel_sp1_available,
                    "panel_sp2_available": state.panel_sp2_available,
                    "alarm_version": alarm_version,
                    **safe_raw,
                }
            )

            # Extract devices and cameras from site data
            raw_data = state.raw or {}
            devices = raw_data.get("devices", [])
            cameras = raw_data.get("cameras", [])

            # For Hikvision, fetch sub-devices with pagination
            if alarm_version == ALARM_VERSION_HIKVISION and hasattr(client, "async_get_sub_devices"):
                sub_devices = await client.async_get_sub_devices()
                zones = sub_devices.get("zones", [])
                keypads = sub_devices.get("keypads", [])
                sirens = sub_devices.get("sirens", [])
            else:
                # Fallback to raw data (for Videofied or if method not available)
                zones = raw_data.get("zones", [])
                keypads = raw_data.get("keypads", [])
                sirens = raw_data.get("sirens", [])

            _LOGGER.debug("Nexecur API response keys: %s", list(raw_data.keys()))
            _LOGGER.debug("Nexecur devices count: %d", len(devices))
            _LOGGER.debug("Nexecur cameras count: %d", len(cameras))
            _LOGGER.debug(
                "Nexecur sub-devices: zones=%d, keypads=%d, sirens=%d",
                len(zones),
                len(keypads),
                len(sirens),
            )

            # Initialize stream data if not present
            if "camera_streams" not in data:
                data["camera_streams"] = {}
            if "stream_switches" not in data:
                data["stream_switches"] = {}

            data["devices"] = devices
            data["cameras"] = cameras
            data["zones"] = zones
            data["keypads"] = keypads
            data["sirens"] = sirens

            # Ma Protection: list the radio peripherals and read the site
            # temperature. A failure here must not drop the alarm state, so
            # keep the previous values when a sub-call fails.
            if alarm_version == ALARM_VERSION_MAPROTECTION:
                try:
                    all_devices = await client.async_get_all_devices()
                    data["mp_devices"] = [
                        d for d in all_devices if d.get("isConnected")
                    ]
                    data["mp_cameras"] = client.filter_cameras(all_devices)
                except (NexecurError, HikvisionError) as err:
                    _LOGGER.debug("Ma Protection devices unavailable: %s", err)
                    data.setdefault("mp_devices", [])
                    data.setdefault("mp_cameras", [])
                data["mp_temperature"] = await client.async_get_temperature()

            # The cloud rotates the session on every refresh; keep the stored
            # copy current or the next restart falls back to a full login.
            if alarm_version == ALARM_VERSION_HIKVISION:
                _persist_session(hass, entry, client)
            elif alarm_version == ALARM_VERSION_MAPROTECTION:
                _persist_maprotection_token(hass, entry, client)

            return data
        except NexecurMfaRequired as err:
            # The cloud dropped this terminal's enrolment while we were running.
            # Ask for a new code instead of retrying forever.
            raise ConfigEntryAuthFailed(str(err)) from err
        except (NexecurError, HikvisionError) as err:
            raise UpdateFailed(str(err)) from err

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=DOMAIN,
        update_method=async_update,
        update_interval=SCAN_INTERVAL,
    )
    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = {
        "client": client,
        "coordinator": coordinator,
        "alarm_version": alarm_version,
        "reload_signature": _reload_signature(entry),
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when its configuration is updated from the options flow.

    Skipped when only the stored session rotated: that happens on every session
    refresh, and reloading there would refresh again and loop forever.
    """
    stored = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if stored is not None:
        signature = _reload_signature(entry)
        if stored.get("reload_signature") == signature:
            return
        stored["reload_signature"] = signature

    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow deleting a sub-device the alarm no longer reports.

    When a detector is replaced or removed from the alarm, its device stays in
    Home Assistant with every entity unavailable. This enables the "Delete"
    button for such devices only; the panel, cameras and sub-devices that are
    still reported cannot be deleted.
    """
    stored = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if not stored or stored.get("alarm_version") != ALARM_VERSION_HIKVISION:
        return False

    # Same main device identifier as the sensor and binary_sensor platforms.
    account = entry.data.get(CONF_ACCOUNT) or entry.data.get(CONF_PHONE, "unknown")
    return is_stale_sub_device(
        device_entry.identifiers,
        DOMAIN,
        f"hikvision_{account}",
        stored["coordinator"].data,
    )


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Migrate old entry to new version."""
    _LOGGER.debug("Migrating from version %s", config_entry.version)

    new_data = {**config_entry.data}
    version = config_entry.version

    if version == 1:
        # Migration from version 1 to 2: add alarm_version field
        if CONF_ALARM_VERSION not in new_data:
            # Existing entries are Videofied
            new_data[CONF_ALARM_VERSION] = ALARM_VERSION_VIDEOFIED
        version = 2

    if version == 2:
        # Version 3 maps the documented NEXECUR statuses (1 = full arming,
        # 2 = partial 1, 3 = partial 2), which is what "invert status" used to
        # produce by hand. Sites that needed the option are now the default.
        if new_data.get(CONF_INVERT_STATUS):
            new_data[CONF_INVERT_STATUS] = False
        version = 3

    if version != config_entry.version:
        hass.config_entries.async_update_entry(
            config_entry, data=new_data, version=version
        )
        _LOGGER.info("Migration to version %s successful", version)

    return True
