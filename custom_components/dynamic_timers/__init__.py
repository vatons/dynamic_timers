"""Dynamic Timers Integration for Home Assistant."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
import voluptuous as vol

from .const import DOMAIN, RESTART_EXECUTE, RESTART_RESUME, RESTART_SKIP
from .timer_manager import TimerManager

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def _duration(value: Any) -> float:
    """Validate a duration of at least one second and return it in seconds.

    Accepts everything Home Assistant does elsewhere: a number of seconds,
    "HH:MM:SS", or a mapping such as {"minutes": 5}.
    """
    try:
        seconds = cv.time_period(value).total_seconds()
    except OverflowError as err:
        raise vol.Invalid("duration is too long") from err
    if seconds < 1:
        raise vol.Invalid("duration must be at least 1 second")
    return seconds


SERVICE_CREATE_SCHEMA = vol.Schema(
    {
        vol.Optional("name"): cv.string,
        vol.Required("duration"): _duration,
        # Validated in full by the manager
        vol.Required("actions"): vol.All(cv.ensure_list, vol.Length(min=1)),
        vol.Optional("restart_behavior", default=RESTART_RESUME): vol.In(
            [RESTART_RESUME, RESTART_SKIP, RESTART_EXECUTE]
        ),
        vol.Optional("groups", default=list): vol.All(cv.ensure_list, [cv.string]),
    }
)

NON_EMPTY_STRING = vol.All(cv.string, vol.Length(min=1))

SERVICE_NAME_OR_GROUP_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Optional("name"): NON_EMPTY_STRING,
            vol.Optional("group"): NON_EMPTY_STRING,
        }
    ),
    cv.has_at_least_one_key("name", "group"),
    cv.has_at_most_one_key("name", "group"),
)

SERVICE_EXTEND_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Optional("name"): NON_EMPTY_STRING,
            vol.Optional("group"): NON_EMPTY_STRING,
            vol.Optional("add_duration"): _duration,
            vol.Optional("new_expiry"): cv.string,
        }
    ),
    cv.has_at_least_one_key("name", "group"),
    cv.has_at_most_one_key("name", "group"),
    cv.has_at_least_one_key("add_duration", "new_expiry"),
    cv.has_at_most_one_key("add_duration", "new_expiry"),
)

SERVICE_LIST_SCHEMA = vol.All(
    vol.Schema(
        {
            vol.Optional("name"): NON_EMPTY_STRING,
            vol.Optional("group"): NON_EMPTY_STRING,
        }
    ),
    cv.has_at_most_one_key("name", "group"),
)


def _get_manager(hass: HomeAssistant) -> TimerManager:
    """Return the timer manager, raising if the integration is not loaded."""
    manager: TimerManager | None = hass.data.get(DOMAIN, {}).get("manager")
    if manager is None:
        raise ServiceValidationError(
            "Dynamic Timers is not set up",
            translation_domain=DOMAIN,
            translation_key="not_loaded",
        )
    return manager


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Dynamic Timers component."""
    hass.data.setdefault(DOMAIN, {})

    _register_services(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Dynamic Timers from a config entry."""
    manager = TimerManager(hass)
    hass.data[DOMAIN]["manager"] = manager

    # Load persisted timers (restart handling is deferred until HA has started)
    await manager.async_load()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Persist state and cancel scheduled callbacks on shutdown
    async def _async_on_stop(event) -> None:
        await manager.async_stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_on_stop)
    )

    _LOGGER.info("Dynamic Timers integration initialized")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        manager: TimerManager | None = hass.data[DOMAIN].pop("manager", None)
        if manager:
            await manager.async_stop()

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete stored timers so they do not come back if set up again later."""
    await TimerManager(hass).async_remove_storage()


def _register_services(hass: HomeAssistant) -> None:
    """Register all dynamic timer services."""

    async def handle_create(call: ServiceCall) -> ServiceResponse:
        """Handle the create timer service call."""
        manager = _get_manager(hass)
        name = await manager.create_timer(
            name=call.data.get("name"),
            duration=call.data["duration"],
            actions=call.data["actions"],
            restart_behavior=call.data["restart_behavior"],
            groups=call.data["groups"],
            context=call.context,
        )
        if call.return_response:
            return {"name": name}
        return None

    async def handle_pause(call: ServiceCall) -> None:
        """Handle the pause timer service call."""
        manager = _get_manager(hass)
        if name := call.data.get("name"):
            await manager.pause_timer(name, call.context)
        else:
            await manager.pause_group(call.data["group"], call.context)

    async def handle_resume(call: ServiceCall) -> None:
        """Handle the resume timer service call."""
        manager = _get_manager(hass)
        if name := call.data.get("name"):
            await manager.resume_timer(name, call.context)
        else:
            await manager.resume_group(call.data["group"], call.context)

    async def handle_cancel(call: ServiceCall) -> None:
        """Handle the cancel timer service call."""
        manager = _get_manager(hass)
        if name := call.data.get("name"):
            await manager.cancel_timer(name, call.context)
        else:
            await manager.cancel_group(call.data["group"], call.context)

    async def handle_extend(call: ServiceCall) -> None:
        """Handle the extend timer service call."""
        manager = _get_manager(hass)
        add_duration = call.data.get("add_duration")
        new_expiry = call.data.get("new_expiry")

        if name := call.data.get("name"):
            await manager.extend_timer(name, add_duration, new_expiry, call.context)
        else:
            await manager.extend_group(
                call.data["group"], add_duration, new_expiry, call.context
            )

    async def handle_list(call: ServiceCall) -> ServiceResponse:
        """Handle the list timers service call."""
        manager = _get_manager(hass)
        timers = await manager.list_timers(
            call.data.get("name"), call.data.get("group"), call.context
        )
        return {"timers": timers}

    hass.services.async_register(
        DOMAIN,
        "create",
        handle_create,
        schema=SERVICE_CREATE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, "pause", handle_pause, schema=SERVICE_NAME_OR_GROUP_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "resume", handle_resume, schema=SERVICE_NAME_OR_GROUP_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "cancel", handle_cancel, schema=SERVICE_NAME_OR_GROUP_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "extend", handle_extend, schema=SERVICE_EXTEND_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        "list",
        handle_list,
        schema=SERVICE_LIST_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
