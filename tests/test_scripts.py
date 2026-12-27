"""Tests for running timer actions through Home Assistant's script engine."""

import asyncio
from datetime import timedelta

from homeassistant.core import Context, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.script import DATA_SCRIPTS
import pytest
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.dynamic_timers.const import DOMAIN, STORAGE_KEY

CALL = {"action": "test.automation"}


async def create(hass, actions, context=None, **kwargs) -> None:
    """Create a timer via the service."""
    await hass.services.async_call(
        DOMAIN,
        "create",
        {"name": "t", "duration": 60, "actions": actions, **kwargs},
        blocking=True,
        context=context,
    )


async def advance(hass, freezer, seconds: float) -> None:
    """Advance time without waiting for scripts that are in a delay."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    for _ in range(20):
        await asyncio.sleep(0)


async def test_delay(hass, init_integration, freezer):
    """Test a delay postpones the actions after it."""
    calls = async_mock_service(hass, "test", "automation")
    await create(hass, [CALL, {"delay": {"minutes": 5}}, CALL])

    await advance(hass, freezer, 61)
    assert len(calls) == 1
    await advance(hass, freezer, 290)
    assert len(calls) == 1
    await advance(hass, freezer, 11)
    assert len(calls) == 2


async def test_choose_uses_state_at_expiry(hass, init_integration, freezer):
    """Test conditions are evaluated when the timer expires, not on creation."""
    calls = async_mock_service(hass, "test", "automation")
    hass.states.async_set("binary_sensor.door", "off")
    await create(
        hass,
        [
            {
                "choose": {
                    "conditions": {
                        "condition": "state",
                        "entity_id": "binary_sensor.door",
                        "state": "on",
                    },
                    "sequence": {**CALL, "data": {"door": "open"}},
                },
                "default": {**CALL, "data": {"door": "closed"}},
            }
        ],
    )
    hass.states.async_set("binary_sensor.door", "on")
    await advance(hass, freezer, 61)
    assert [call.data for call in calls] == [{"door": "open"}]


async def test_failed_condition_stops_quietly(hass, init_integration, freezer, caplog):
    """Test a false condition ends the sequence without an error."""
    calls = async_mock_service(hass, "test", "automation")
    await create(hass, [CALL, {"condition": "template", "value_template": "0"}, CALL])
    await advance(hass, freezer, 61)
    assert len(calls) == 1
    assert "stopped by an error" not in caplog.text


async def test_response_variable(hass, init_integration, freezer):
    """Test an action can use the response of an earlier one."""
    calls = async_mock_service(hass, "test", "automation")

    async def lookup(call):
        return {"value": 42}

    hass.services.async_register(
        "test", "lookup", lookup, supports_response=SupportsResponse.ONLY
    )
    await create(
        hass,
        [
            {"action": "test.lookup", "response_variable": "found"},
            {**CALL, "data": {"value": "{{ found.value }}"}},
        ],
    )
    await advance(hass, freezer, 61)
    assert calls[0].data == {"value": 42}


async def test_scripted_timer_survives_reload(
    hass, init_integration, hass_storage, freezer
):
    """Test templates, conditions and delays are stored and restored."""
    calls = async_mock_service(hass, "test", "automation")
    actions = [
        {"if": "{{ is_state('sensor.x', 'go') }}", "then": [{"delay": 5}, CALL]},
    ]
    await create(hass, actions)
    await hass.config_entries.async_reload(init_integration.entry_id)
    assert hass_storage[STORAGE_KEY]["data"]["timers"]["t"]["actions"] == actions

    hass.states.async_set("sensor.x", "go")
    await advance(hass, freezer, 61)
    assert len(calls) == 0
    await advance(hass, freezer, 6)
    assert len(calls) == 1


async def test_unload_stops_running_actions(hass, init_integration, freezer):
    """Test unloading stops a sequence that is part way through."""
    calls = async_mock_service(hass, "test", "automation")
    await create(hass, [CALL, {"delay": 60}, CALL])
    await advance(hass, freezer, 61)
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    await advance(hass, freezer, 120)
    assert len(calls) == 1


async def test_actions_can_reload_integration(hass, init_integration, freezer):
    """Test a timer reloading this integration does not deadlock."""
    calls = async_mock_service(hass, "test", "automation")

    async def reload(call):
        await hass.config_entries.async_reload(init_integration.entry_id)

    hass.services.async_register("test", "reload", reload)
    await create(hass, [{"action": "test.reload"}, CALL])
    await advance(hass, freezer, 61)
    async with asyncio.timeout(5):
        await hass.async_block_till_done()
    assert len(calls) == 1


async def test_finished_scripts_are_released(hass, init_integration, freezer):
    """Test expired timers do not accumulate in Home Assistant's script list."""
    async_mock_service(hass, "test", "automation")
    for _ in range(5):
        await create(hass, [CALL])
        await advance(hass, freezer, 61)
    assert len(hass.data[DATA_SCRIPTS]) == 1


async def test_invalid_stored_actions_logged(hass, init_integration, freezer, caplog):
    """Test actions that became invalid after creation are reported."""
    await create(hass, [CALL])
    manager = hass.data[DOMAIN]["manager"]
    manager._timers["t"]["actions"] = [{"foo": 1}]
    await advance(hass, freezer, 61)
    assert "Cannot run the actions of timer 't'" in caplog.text


EVENT = {"event": "evt"}
ADMIN_ONLY = [
    EVENT,
    {"wait_for_trigger": {"platform": "event", "event_type": "evt"}},
    {"choose": {"conditions": [], "sequence": EVENT}},
    {"choose": [], "default": EVENT},
    {"if": [], "then": EVENT},
    {"if": [], "then": CALL, "else": EVENT},
    {"parallel": [CALL, EVENT]},
    {"parallel": [{"sequence": [CALL, EVENT]}]},
    {"repeat": {"count": 1, "sequence": EVENT}},
    {"sequence": [CALL, {"sequence": EVENT}]},
]


@pytest.mark.parametrize("step", ADMIN_ONLY)
async def test_admin_only_steps(
    hass, init_integration, hass_read_only_user, hass_admin_user, step
):
    """Test non-admins cannot use restricted steps at any nesting level."""
    with pytest.raises(ServiceValidationError, match="Only administrators"):
        await create(hass, [step], Context(user_id=hass_read_only_user.id))
    await create(hass, [step], Context(user_id=hass_admin_user.id))
    await create(hass, [step])


async def test_non_admin_can_use_script_syntax(
    hass, init_integration, freezer, hass_read_only_user
):
    """Test unrestricted steps work for non-admins, as does data named 'event'."""
    calls = async_mock_service(hass, "test", "automation")
    events = async_capture_events(hass, "evt")
    call = {**CALL, "data": {"event": "evt"}}
    await create(
        hass,
        [{"if": [], "then": [{"repeat": {"count": 2, "sequence": call}}]}],
        Context(user_id=hass_read_only_user.id),
    )
    await advance(hass, freezer, 61)
    assert len(calls) == 2
    assert events == []
