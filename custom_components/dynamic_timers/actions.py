"""Validation of timer actions, which use Home Assistant's script syntax."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.json import json_bytes
from homeassistant.helpers.script import async_validate_actions_config
from homeassistant.util.json import json_loads
import voluptuous as vol

from .const import DOMAIN

# Steps a non-admin may use. Home Assistant only lets administrators fire events
# and subscribe to triggers, and device actions are not guaranteed to check the
# user's permissions. This is an allow-list so that step types added by future
# Home Assistant versions are not exposed by accident.
_NON_ADMIN_STEPS = {
    cv.SCRIPT_ACTION_ACTIVATE_SCENE,
    cv.SCRIPT_ACTION_CALL_SERVICE,
    cv.SCRIPT_ACTION_CHECK_CONDITION,
    cv.SCRIPT_ACTION_CHOOSE,
    cv.SCRIPT_ACTION_DELAY,
    cv.SCRIPT_ACTION_IF,
    cv.SCRIPT_ACTION_PARALLEL,
    cv.SCRIPT_ACTION_REPEAT,
    cv.SCRIPT_ACTION_SEQUENCE,
    cv.SCRIPT_ACTION_STOP,
    cv.SCRIPT_ACTION_VARIABLES,
    cv.SCRIPT_ACTION_WAIT_TEMPLATE,
}


def to_storable(actions: list[Any]) -> list[Any]:
    """Return actions as they will be read back from storage.

    All timers share one storage file, so a single value that cannot be
    serialized would prevent every timer from being persisted.
    """
    try:
        return json_loads(json_bytes(actions))
    except (TypeError, ValueError) as err:
        raise ServiceValidationError(
            f"Timer actions contain data that cannot be saved: {err}",
            translation_domain=DOMAIN,
            translation_key="not_storable",
            translation_placeholders={"error": str(err)},
        ) from err


async def async_compile_actions(
    hass: HomeAssistant, actions: list[Any]
) -> list[dict[str, Any]]:
    """Validate raw actions and return a sequence ready for a Script.

    The result contains template objects and cannot be stored.
    """
    # Validation may modify nested data, so work on a copy
    actions = to_storable(actions)
    try:
        return await async_validate_actions_config(hass, cv.SCRIPT_SCHEMA(actions))
    except (vol.Invalid, HomeAssistantError) as err:
        raise ServiceValidationError(
            f"Invalid timer actions: {err}",
            translation_domain=DOMAIN,
            translation_key="invalid_actions",
            translation_placeholders={"error": str(err)},
        ) from err


def _iter_step_types(sequence: list[dict[str, Any]]) -> Iterator[str]:
    """Yield the type of every step in a compiled sequence, including nested."""
    for step in sequence:
        step_type = cv.determine_script_action(step)
        yield step_type

        nested: list[list[dict[str, Any]]] = []
        if step_type == cv.SCRIPT_ACTION_CHOOSE:
            nested = [option["sequence"] for option in step["choose"]]
            nested.append(step.get("default", []))
        elif step_type == cv.SCRIPT_ACTION_IF:
            nested = [step["then"], step.get("else", [])]
        elif step_type == cv.SCRIPT_ACTION_PARALLEL:
            nested = [branch["sequence"] for branch in step["parallel"]]
        elif step_type == cv.SCRIPT_ACTION_REPEAT:
            nested = [step["repeat"]["sequence"]]
        elif step_type == cv.SCRIPT_ACTION_SEQUENCE:
            nested = [step["sequence"]]
        for nested_sequence in nested:
            yield from _iter_step_types(nested_sequence)


async def async_is_trusted(hass: HomeAssistant, user_id: str | None) -> bool:
    """Return if a caller is an administrator or has no user (automations)."""
    if user_id is None:
        return True
    user = await hass.auth.async_get_user(user_id)
    return user is not None and user.is_admin


async def async_check_permission(
    hass: HomeAssistant, sequence: list[dict[str, Any]], user_id: str | None
) -> None:
    """Reject steps that only administrators may use."""
    if await async_is_trusted(hass, user_id):
        return
    for step_type in _iter_step_types(sequence):
        if step_type not in _NON_ADMIN_STEPS:
            raise ServiceValidationError(
                f"Only administrators can use '{step_type}' in timer actions",
                translation_domain=DOMAIN,
                translation_key="action_requires_admin",
                translation_placeholders={"action": step_type},
            )
