"""Tests for Dynamic Timers services and timer behavior."""

from datetime import datetime, timedelta

from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)
import voluptuous as vol

from custom_components.dynamic_timers.const import (
    DOMAIN,
    EVENT_TIMER_CANCELLED,
    EVENT_TIMER_CREATED,
    EVENT_TIMER_EXPIRED,
)

SENSOR = "sensor.dynamic_timers"


def get_timers(hass) -> dict:
    """Return the timers attribute of the sensor."""
    state = hass.states.get(SENSOR)
    assert state is not None
    return state.attributes["timers"]


async def create_timer(hass, **kwargs):
    """Create a timer via the service."""
    data = {
        "name": "test_timer",
        "duration": 60,
        "actions": [{"action": "test.automation"}],
    }
    data.update(kwargs)
    await hass.services.async_call(DOMAIN, "create", data, blocking=True)
    await hass.async_block_till_done()


def advance(hass, freezer, seconds: float) -> None:
    """Advance frozen time and fire the time changed event."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)


async def test_create_and_expire(hass, init_integration, freezer):
    """Test a timer executes its action at the exact expiry time."""
    calls = async_mock_service(hass, "test", "automation")
    expired_events = async_capture_events(hass, EVENT_TIMER_EXPIRED)
    created_events = async_capture_events(hass, EVENT_TIMER_CREATED)

    await create_timer(hass, duration=60)
    assert hass.states.get(SENSOR).state == "1"
    assert len(created_events) == 1
    assert created_events[0].data["name"] == "test_timer"

    # Not yet expired
    advance(hass, freezer, 59)
    await hass.async_block_till_done()
    assert len(calls) == 0

    # Expired
    advance(hass, freezer, 2)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert len(expired_events) == 1
    assert expired_events[0].data["name"] == "test_timer"
    assert hass.states.get(SENSOR).state == "0"


async def test_create_returns_name(hass, init_integration):
    """Test the create service returns the timer name as response data."""
    response = await hass.services.async_call(
        DOMAIN,
        "create",
        {"duration": 60, "actions": [{"action": "test.automation"}]},
        blocking=True,
        return_response=True,
    )
    assert "name" in response
    # Auto-generated UUID name
    assert len(response["name"]) == 36
    assert response["name"] in get_timers(hass)


async def test_create_replaces_existing(hass, init_integration, freezer):
    """Test creating a timer with an existing name replaces it."""
    calls = async_mock_service(hass, "test", "automation")

    await create_timer(hass, duration=30)
    await create_timer(hass, duration=120)

    assert hass.states.get(SENSOR).state == "1"

    # Old schedule must not fire
    advance(hass, freezer, 60)
    await hass.async_block_till_done()
    assert len(calls) == 0

    advance(hass, freezer, 61)
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_create_validation(hass, init_integration):
    """Test the create service rejects invalid data."""
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "create",
            {"actions": [{"action": "test.automation"}]},  # missing duration
            blocking=True,
        )

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "create",
            {"duration": 0, "actions": [{"action": "test.automation"}]},
            blocking=True,
        )

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "create",
            {"duration": 60, "actions": [], "restart_behavior": "bogus"},
            blocking=True,
        )


async def test_pause_and_resume(hass, init_integration, freezer):
    """Test pausing preserves remaining time and resuming continues."""
    calls = async_mock_service(hass, "test", "automation")

    await create_timer(hass, duration=100)

    advance(hass, freezer, 30)
    await hass.async_block_till_done()

    await hass.services.async_call(
        DOMAIN, "pause", {"name": "test_timer"}, blocking=True
    )
    await hass.async_block_till_done()

    timers = get_timers(hass)
    assert timers["test_timer"]["state"] == "paused"
    assert timers["test_timer"]["paused_duration"] == pytest.approx(70, abs=1)

    # Time passing while paused must not fire the timer
    advance(hass, freezer, 500)
    await hass.async_block_till_done()
    assert len(calls) == 0

    await hass.services.async_call(
        DOMAIN, "resume", {"name": "test_timer"}, blocking=True
    )
    await hass.async_block_till_done()
    assert get_timers(hass)["test_timer"]["state"] == "active"

    advance(hass, freezer, 71)
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_pause_unknown_timer_raises(hass, init_integration):
    """Test pausing an unknown timer raises a validation error."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "pause", {"name": "nope"}, blocking=True)


async def test_pause_requires_name_or_group(hass, init_integration):
    """Test pause requires either name or group."""
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(DOMAIN, "pause", {}, blocking=True)


async def test_cancel(hass, init_integration, freezer):
    """Test cancelling a timer prevents execution and fires an event."""
    calls = async_mock_service(hass, "test", "automation")
    cancelled_events = async_capture_events(hass, EVENT_TIMER_CANCELLED)

    await create_timer(hass, duration=60)
    await hass.services.async_call(
        DOMAIN, "cancel", {"name": "test_timer"}, blocking=True
    )
    await hass.async_block_till_done()

    assert hass.states.get(SENSOR).state == "0"
    assert len(cancelled_events) == 1

    advance(hass, freezer, 120)
    await hass.async_block_till_done()
    assert len(calls) == 0


async def test_cancel_unknown_timer_is_idempotent(hass, init_integration):
    """Test cancelling an unknown timer is not an error."""
    await hass.services.async_call(DOMAIN, "cancel", {"name": "nope"}, blocking=True)


async def test_extend_add_duration(hass, init_integration, freezer):
    """Test extending a timer with add_duration."""
    calls = async_mock_service(hass, "test", "automation")

    await create_timer(hass, duration=60)
    await hass.services.async_call(
        DOMAIN, "extend", {"name": "test_timer", "add_duration": 60}, blocking=True
    )
    await hass.async_block_till_done()

    advance(hass, freezer, 90)
    await hass.async_block_till_done()
    assert len(calls) == 0

    advance(hass, freezer, 31)
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_extend_new_expiry(hass, init_integration, freezer):
    """Test extending a timer with an absolute new expiry."""
    calls = async_mock_service(hass, "test", "automation")

    await create_timer(hass, duration=60)
    new_expiry = dt_util.utcnow() + timedelta(seconds=300)
    await hass.services.async_call(
        DOMAIN,
        "extend",
        {"name": "test_timer", "new_expiry": new_expiry.isoformat()},
        blocking=True,
    )
    await hass.async_block_till_done()

    advance(hass, freezer, 200)
    await hass.async_block_till_done()
    assert len(calls) == 0

    advance(hass, freezer, 101)
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_extend_invalid_expiry_raises(hass, init_integration):
    """Test extending with an unparseable expiry raises."""
    await create_timer(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "extend",
            {"name": "test_timer", "new_expiry": "not-a-date"},
            blocking=True,
        )


async def test_extend_paused_timer_raises(hass, init_integration):
    """Test extending a paused timer raises a validation error."""
    await create_timer(hass)
    await hass.services.async_call(
        DOMAIN, "pause", {"name": "test_timer"}, blocking=True
    )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "extend", {"name": "test_timer", "add_duration": 60}, blocking=True
        )


async def test_extend_requires_duration_or_expiry(hass, init_integration):
    """Test extend requires add_duration or new_expiry."""
    await create_timer(hass)
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN, "extend", {"name": "test_timer"}, blocking=True
        )


async def test_group_operations(hass, init_integration, freezer):
    """Test pause/resume/cancel on groups only affect members."""
    calls = async_mock_service(hass, "test", "automation")

    await create_timer(hass, name="a", duration=60, groups=["lights"])
    await create_timer(hass, name="b", duration=60, groups=["lights", "other"])
    await create_timer(hass, name="c", duration=60)

    await hass.services.async_call(DOMAIN, "pause", {"group": "lights"}, blocking=True)
    await hass.async_block_till_done()

    timers = get_timers(hass)
    assert timers["a"]["state"] == "paused"
    assert timers["b"]["state"] == "paused"
    assert timers["c"]["state"] == "active"

    # Only the non-group timer fires
    advance(hass, freezer, 61)
    await hass.async_block_till_done()
    assert len(calls) == 1

    await hass.services.async_call(DOMAIN, "resume", {"group": "lights"}, blocking=True)
    await hass.async_block_till_done()
    timers = get_timers(hass)
    assert timers["a"]["state"] == "active"
    assert timers["b"]["state"] == "active"

    await hass.services.async_call(DOMAIN, "cancel", {"group": "lights"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get(SENSOR).state == "0"


async def test_expiry_is_stored_utc(hass, init_integration):
    """Test timer expiry attributes are timezone-aware UTC timestamps."""
    await create_timer(hass)
    expiry = get_timers(hass)["test_timer"]["expiry"]
    parsed = datetime.fromisoformat(expiry)
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == timedelta(0)


async def test_event_action(hass, init_integration, freezer):
    """Test a timer can fire a custom event with template rendering."""
    events = async_capture_events(hass, "my_custom_event")

    await create_timer(
        hass,
        duration=10,
        actions=[
            {
                "event": "my_custom_event",
                "event_data": {"answer": "{{ 21 * 2 }}"},
            }
        ],
    )

    advance(hass, freezer, 11)
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["answer"] == 42
