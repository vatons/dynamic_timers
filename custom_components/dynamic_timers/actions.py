"""Validation of timer actions."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers import config_validation as cv, template
import voluptuous as vol

from .const import ACTION_EVENT, ACTION_SERVICE


def _data(value: Any) -> Any:
    """Validate action data: a mapping, a template producing one, or empty."""
    if (
        value is None
        or isinstance(value, dict)
        or (isinstance(value, str) and template.is_template_string(value))
    ):
        return value
    raise vol.Invalid("expected a mapping or a template")


_COMMON = {
    vol.Optional("alias"): cv.string,
    vol.Optional("enabled"): cv.boolean,
    vol.Optional("continue_on_error"): cv.boolean,
}

_EVENT_SCHEMA = vol.Schema(
    {
        **_COMMON,
        vol.Optional("action_type"): ACTION_EVENT,
        vol.Required("event"): vol.All(cv.string, vol.Length(min=1)),
        vol.Optional("event_data"): _data,
    }
)

_SERVICE_SCHEMA = vol.Schema(
    {
        **_COMMON,
        vol.Optional("action_type"): ACTION_SERVICE,
        # 'service' is the legacy name for 'action'
        vol.Exclusive("action", "service"): cv.service,
        vol.Exclusive("service", "service"): cv.service,
        vol.Optional("data"): _data,
        vol.Optional("target"): _data,
        # Added by the Home Assistant UI editor; has no effect
        vol.Optional("metadata"): dict,
    }
)


def _action(value: Any) -> dict[str, Any]:
    """Validate a single timer action."""
    if not isinstance(value, dict):
        raise vol.Invalid("expected a mapping")
    if "event" in value:
        return _EVENT_SCHEMA(value)
    if "action" in value or "service" in value:
        return _SERVICE_SCHEMA(value)
    raise vol.Invalid(
        "unsupported timer action: expected 'action' (or 'service') or 'event', "
        f"got {', '.join(map(str, value)) or 'nothing'}"
    )


ACTIONS_SCHEMA = vol.All(cv.ensure_list, vol.Length(min=1), [_action])
