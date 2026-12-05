"""Shared helpers describing Ma Protection radio peripherals as HA devices.

Kept import-light (no Home Assistant imports) so it can be unit tested on its
own; the sensor and binary_sensor platforms build their device_info from it.
"""

from __future__ import annotations

from typing import Any, Dict

# Human-readable labels for the peripheral subtypes the backend reports.
SUBTYPE_LABELS = {
    "magnetShockDetector": "Détecteur d'ouverture",
    "pircam": "Détecteur de mouvement caméra",
    "smokeDetector": "Détecteur de fumée",
    "cardReader": "Lecteur de badge",
    "outdoorWirelessSiren": "Sirène extérieure",
    "indoorWirelessSiren": "Sirène intérieure",
    "indoorDualTechnologyDetector": "Détecteur double technologie",
    "glassBreakDetector": "Détecteur bris de glace",
    "waterDetector": "Détecteur d'eau",
}


def peripheral_label(device: Dict[str, Any]) -> str:
    """Readable device type from its subType, falling back to the raw value."""
    subtype = device.get("subType") or ""
    return SUBTYPE_LABELS.get(subtype, subtype or "Périphérique")


def peripheral_name(device: Dict[str, Any]) -> str:
    """Name to show: location when available, else the detail or the type."""
    location = (device.get("location") or "").strip()
    detail = (device.get("detail") or "").strip()
    base = peripheral_label(device)
    if location:
        return f"{base} {location}"
    if detail:
        return f"{base} {detail}"
    return base


def peripheral_device_info(
    domain: str, site_id: str, device: Dict[str, Any]
) -> Dict[str, Any]:
    """device_info linking a peripheral to the main Ma Protection device."""
    device_id = device.get("deviceId")
    return {
        "identifiers": {(domain, f"maprotection_{site_id}_{device_id}")},
        "via_device": (domain, f"maprotection_{site_id}"),
        "manufacturer": "Nexecur",
        "name": peripheral_name(device),
        "model": peripheral_label(device),
    }
