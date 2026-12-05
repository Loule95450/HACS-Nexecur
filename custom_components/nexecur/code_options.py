"""Apply the alarm code options to a Nexecur config entry.

Kept free of Home Assistant imports so it can be unit tested on its own.
Must use the same keys as CONF_DISARM_CODE / CONF_ARM_CODE / CONF_INVERT_STATUS.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

DISARM_CODE = "disarm_code"
ARM_CODE = "arm_code"
INVERT_STATUS = "invert_status"


def apply_code_options(
    entry_data: Mapping[str, Any], user_input: Mapping[str, Any]
) -> dict[str, Any]:
    """Return the entry data after the options form was submitted.

    The disarm code cannot be changed or removed once set, so a submitted one
    only counts when none exists yet. The arm code is replaced by what was
    submitted, and an empty field removes it.
    """
    data = dict(entry_data)

    if not data.get(DISARM_CODE) and user_input.get(DISARM_CODE):
        data[DISARM_CODE] = user_input[DISARM_CODE]

    if user_input.get(ARM_CODE):
        data[ARM_CODE] = user_input[ARM_CODE]
    else:
        data.pop(ARM_CODE, None)

    if INVERT_STATUS in user_input:
        data[INVERT_STATUS] = user_input[INVERT_STATUS]

    return data
