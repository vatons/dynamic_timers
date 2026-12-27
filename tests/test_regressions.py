"""Regression tests for bugs fixed in 2.1.0."""

import asyncio
from datetime import timedelta

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import Context, CoreState, callback
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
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
    STORAGE_KEY,
)

SENSOR = "sensor.dynamic_timers"
ACTIONS = [{"action": "test.automation"}]


def get_timers(hass) -> dict:
    """Return the timers attribute of the sensor."""
    return hass.states.get(SENSOR).attributes["timers"]


async def create(hass, context=None, **kwargs) -> None:
    """Create a timer via the service."""
    data = {"name": "t", "duration": 60, "actions": ACTIONS, **kwargs}
    await hass.services.async_call(
        DOMAIN, "create", data, blocking=True, context=context
    )
    await hass.async_block_till_done()


async def advance(hass, freezer, seconds: float) -> None:
    """Advance frozen time and let due timers run."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def stored(offset: float, restart_behavior: str = "resume", action="test.automation"):
    """Build a stored timer expiring at an offset from now."""
    return {
        "state": "active",
        "actions": [{"action": action}],
        "restart_behavior": restart_behavior,
        "groups": [],
        "expiry": (dt_util.utcnow() + timedelta(seconds=offset)).isoformat(),
    }


def seed(hass_storage, timers: dict) -> None:
    """Seed storage as if persisted by a previous run."""
    hass_storage[STORAGE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {"timers": timers},
    }


async def setup_entry(hass) -> MockConfigEntry:
    """Set up the integration."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def finish_startup(hass) -> None:
    """Complete Home Assistant startup."""
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()


# --- Permissions ------------------------------------------------------


@pytest.mark.parametrize("reload", [False, True])
async def test_actions_run_as_creator(
    hass,
    init_integration,
    freezer,
    hass_read_only_user,
    hass_admin_user,
    reload,
):
    """Test timers cannot be used to bypass the creator's permissions."""
    calls = []

    async def handler(call):
        calls.append(call.context.user_id)

    async_register_admin_service(hass, "test", "admin_only", handler)
    read_only = Context(user_id=hass_read_only_user.id)
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            "test", "admin_only", {}, blocking=True, context=read_only
        )

    actions = [{"action": "test.admin_only"}]
    await create(hass, name="user", actions=actions, context=read_only)
    await create(
        hass,
        name="admin",
        actions=actions,
        context=Context(user_id=hass_admin_user.id),
    )
    if reload:  # the creator must also survive being stored
        await hass.config_entries.async_reload(init_integration.entry_id)
        await hass.async_block_till_done()

    await advance(hass, freezer, 61)
    assert calls == [hass_admin_user.id]


async def test_event_actions_require_admin(
    hass, init_integration, freezer, hass_read_only_user, hass_admin_user
):
    """Test non-admins cannot fire arbitrary events through a timer."""
    events = async_capture_events(hass, "evt")
    actions = [*ACTIONS, {"event": "evt"}]
    user = Context(user_id=hass_read_only_user.id)
    with pytest.raises(ServiceValidationError):
        await create(hass, actions=actions, context=user)
    assert get_timers(hass) == {}

    # Nor by nesting the event in a timer created by another timer
    nested = {"name": "inner", "duration": 60, "actions": [{"event": "evt"}]}
    await create(
        hass,
        actions=[{"action": "dynamic_timers.create", "data": nested}],
        context=user,
    )
    await advance(hass, freezer, 61)
    assert get_timers(hass) == {}

    # Admins and automations (no user) still can
    admin = Context(user_id=hass_admin_user.id)
    await create(hass, name="admin", actions=[{"event": "evt"}], context=admin)
    await create(hass, name="automation", actions=[{"event": "evt"}])
    await advance(hass, freezer, 61)
    assert len(events) == 2


# --- Action execution -------------------------------------------------


async def test_plain_strings_not_converted(hass, init_integration, freezer):
    """Test only real templates are rendered to native types."""
    events = async_capture_events(hass, "evt")
    plain = {
        "phone": "+447700900123",
        "pin": "1234",
        "version": "1.10",
        "bool": "True",
        "spaces": "  hi\n",
    }
    await create(
        hass,
        actions=[{"event": "evt", "event_data": {**plain, "tpl": "{{ 1 + 1 }}"}}],
    )
    await advance(hass, freezer, 61)
    assert events[0].data == {**plain, "tpl": 2}


async def test_actions_run_in_order(hass, init_integration, freezer):
    """Test each action completes before the next starts."""
    log = []
    release = asyncio.Event()

    async def slow(call):
        log.append("slow start")
        await release.wait()
        log.append("slow end")

    async def fast(call):
        log.append("fast")

    hass.services.async_register("test", "slow", slow)
    hass.services.async_register("test", "fast", fast)
    await create(hass, actions=[{"action": "test.slow"}, {"action": "test.fast"}])

    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    for _ in range(5):
        await asyncio.sleep(0)
    assert log == ["slow start"]

    release.set()
    await hass.async_block_till_done()
    assert log == ["slow start", "slow end", "fast"]


@pytest.mark.parametrize(("continue_on_error", "expected"), [(False, 0), (True, 1)])
async def test_failed_action_stops_sequence(
    hass, init_integration, freezer, continue_on_error, expected
):
    """Test a failing action stops the rest unless continue_on_error is set."""

    async def fail(call):
        raise HomeAssistantError("boom")

    hass.services.async_register("test", "fail", fail)
    calls = async_mock_service(hass, "test", "automation")
    await create(
        hass,
        actions=[
            {"action": "test.fail", "continue_on_error": continue_on_error},
            *ACTIONS,
        ],
    )
    await advance(hass, freezer, 61)
    assert len(calls) == expected


async def test_disabled_action_skipped(hass, init_integration, freezer):
    """Test an action with enabled: false does not run."""
    calls = async_mock_service(hass, "test", "automation")
    await create(hass, actions=[{**ACTIONS[0], "enabled": False}, *ACTIONS])
    await advance(hass, freezer, 61)
    assert len(calls) == 1


@pytest.mark.parametrize("actions", [[], None])
async def test_empty_actions_rejected(hass, init_integration, actions):
    """Test a timer needs at least one action."""
    with pytest.raises(vol.Invalid):
        await create(hass, actions=actions)


@pytest.mark.parametrize(
    "actions",
    [
        [{}],
        ["text"],
        [{"foo": 1}],
        [{"action": "nodot"}],
        [{"action": "a.b", "service": "a.b"}],
        [{"action": "a.b", "unknown": 1}],
        [{"action": "a.b", "data": {"x": "{{ broken"}}],
        [{"delay": "nonsense"}],
        [{"device_id": "missing", "domain": "light", "type": "turn_on"}],
        [{"if": [], "then": [{"foo": 1}]}],
        [{"action_type": "service", "service": "a.b"}],
        [{"action_type": "event", "event": "evt"}],
    ],
)
async def test_invalid_actions_rejected(hass, init_integration, actions):
    """Test invalid actions are rejected when the timer is created."""
    with pytest.raises(ServiceValidationError):
        await create(hass, actions=actions)
    assert get_timers(hass) == {}


@pytest.mark.parametrize(
    "actions",
    [
        {"action": "test.automation"},
        [{"service": "test.automation"}],
        [{"service": "test.automation", "entity_id": "light.x"}],
        [{"alias": "x", "action": "test.automation", "metadata": {}, "target": {}}],
        [{"action": "test.automation", "data": "{{ {'a': 1} }}"}],
    ],
)
async def test_supported_action_formats(hass, init_integration, freezer, actions):
    """Test every documented service action format still works."""
    calls = async_mock_service(hass, "test", "automation")
    await create(hass, actions=actions)
    await advance(hass, freezer, 61)
    assert len(calls) == 1


# --- Lifecycle --------------------------------------------------------


async def test_reload_is_not_a_restart(hass, init_integration, freezer):
    """Test reloading does not fire running 'execute' timers early."""
    calls = async_mock_service(hass, "test", "automation")
    await create(hass, duration=3600, restart_behavior="execute")

    await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert len(calls) == 0
    assert "t" in get_timers(hass)

    await advance(hass, freezer, 3601)
    assert len(calls) == 1


async def test_execute_timer_expiring_while_unloaded(hass, init_integration, freezer):
    """Test an 'execute' timer that expired while unloaded runs on setup."""
    calls = async_mock_service(hass, "test", "automation")
    await create(hass, restart_behavior="execute")
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await advance(hass, freezer, 61)
    assert len(calls) == 0

    assert await hass.config_entries.async_setup(init_integration.entry_id)
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_remove_deletes_timers(hass, init_integration, hass_storage, freezer):
    """Test removing the integration deletes its stored timers."""
    calls = async_mock_service(hass, "test", "automation")
    await create(hass)
    await hass.config_entries.async_remove(init_integration.entry_id)
    await hass.async_block_till_done()
    assert STORAGE_KEY not in hass_storage

    freezer.tick(timedelta(days=30))
    await setup_entry(hass)
    assert len(calls) == 0


async def test_timer_replaced_during_startup(hass, hass_storage):
    """Test a replacement for a restored timer is not treated as restored."""
    old = async_mock_service(hass, "test", "old")
    fresh = async_mock_service(hass, "test", "fresh")
    seed(hass_storage, {"t": stored(3600, "execute", "test.old")})
    hass.set_state(CoreState.not_running)
    await setup_entry(hass)

    await create(
        hass,
        duration=7200,
        restart_behavior="execute",
        actions=[{"action": "test.fresh"}],
    )
    await finish_startup(hass)

    assert (len(old), len(fresh)) == (0, 0)
    assert "t" in get_timers(hass)


async def test_restart_execution_order_and_events(hass, hass_storage):
    """Test missed timers run in expiry order and fire expired events."""
    order = []

    async def handler(call):
        order.append(call.service)

    offsets = {"d": -10, "a": -40, "c": -20, "b": -30}
    for name in offsets:
        hass.services.async_register("test", name, handler)
    timers = {n: stored(o, action=f"test.{n}") for n, o in offsets.items()}
    timers["skipped"] = stored(-10, "skip")
    timers["early"] = stored(3600, "execute")
    seed(hass_storage, timers)
    events = async_capture_events(hass, EVENT_TIMER_EXPIRED)

    await setup_entry(hass)

    assert order == ["a", "b", "c", "d"]
    assert [e.data["name"] for e in events] == ["a", "b", "c", "d", "early"]


async def test_automation_sees_restart_expired_event(hass, hass_storage):
    """Test automations are listening when restart events are fired."""
    calls = async_mock_service(hass, "test", "seen")
    seed(hass_storage, {"t": stored(-10)})
    hass.set_state(CoreState.not_running)
    # Set up before the automation so our startup listener is registered first
    await setup_entry(hass)
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {"platform": "event", "event_type": EVENT_TIMER_EXPIRED},
                "action": {"action": "test.seen"},
            }
        },
    )
    await finish_startup(hass)
    assert len(calls) == 1


async def test_unload_before_started(hass, hass_storage):
    """Test unloading during startup leaves stored timers untouched."""
    calls = async_mock_service(hass, "test", "automation")
    seed(hass_storage, {"t": stored(-10)})
    hass.set_state(CoreState.not_running)
    entry = await setup_entry(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await finish_startup(hass)
    assert len(calls) == 0
    assert "t" in hass_storage[STORAGE_KEY]["data"]["timers"]


async def test_replace_fires_cancelled(hass, init_integration):
    """Test replacing a timer fires a cancelled event flagged as replaced."""
    log = []

    @callback
    def record(event):
        log.append((event.event_type, event.data.get("replaced")))

    for event_type in (EVENT_TIMER_CANCELLED, EVENT_TIMER_CREATED):
        hass.bus.async_listen(event_type, record)
    await create(hass)
    await create(hass)
    await hass.services.async_call(DOMAIN, "cancel", {"name": "t"}, blocking=True)
    await hass.async_block_till_done()
    assert log == [
        (EVENT_TIMER_CREATED, None),
        (EVENT_TIMER_CANCELLED, True),
        (EVENT_TIMER_CREATED, None),
        (EVENT_TIMER_CANCELLED, False),
    ]


# --- Input validation -------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"duration": 1e15},
        {"duration": float("inf")},
        {"actions": [{"action": "a.b", "data": {"x": timedelta(minutes=1)}}]},
    ],
)
async def test_rejected_create_keeps_existing(
    hass, init_integration, freezer, hass_storage, bad
):
    """Test a rejected create leaves the existing timer running and saved."""
    calls = async_mock_service(hass, "test", "automation")
    await create(hass)
    with pytest.raises((vol.Invalid, ServiceValidationError)):
        await create(hass, **bad)

    await advance(hass, freezer, 2)
    assert "t" in hass_storage[STORAGE_KEY]["data"]["timers"]
    await advance(hass, freezer, 60)
    assert len(calls) == 1


@pytest.mark.parametrize("service", ["pause", "resume", "cancel", "extend"])
@pytest.mark.parametrize(
    "target", [{"name": ""}, {"group": ""}, {"name": "t", "group": "g"}]
)
async def test_invalid_name_or_group(hass, init_integration, service, target):
    """Test empty and ambiguous targets are rejected."""
    data = {**target, "add_duration": 5} if service == "extend" else target
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(DOMAIN, service, data, blocking=True)


@pytest.mark.parametrize(
    "change",
    [
        {"add_duration": 1e15},
        {"add_duration": 1e12},
        {"new_expiry": "9999-12-31T23:59:59-05:00"},
    ],
)
async def test_extend_out_of_range(hass, init_integration, change):
    """Test an out-of-range extension is a validation error."""
    await create(hass)
    before = get_timers(hass)
    with pytest.raises((vol.Invalid, ServiceValidationError)):
        await hass.services.async_call(
            DOMAIN, "extend", {"name": "t", **change}, blocking=True
        )
    assert get_timers(hass) == before


async def test_extend_rejects_both_forms(hass, init_integration):
    """Test add_duration and new_expiry cannot be combined."""
    await create(hass)
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "extend",
            {"name": "t", "add_duration": 5, "new_expiry": "2100-01-01T00:00:00"},
            blocking=True,
        )


async def test_extend_group(hass, init_integration, freezer):
    """Test extending a group affects only its active members."""
    calls = async_mock_service(hass, "test", "automation")
    await create(hass, name="a", groups=["g"])
    await create(hass, name="paused", groups=["g"])
    await create(hass, name="other")
    await hass.services.async_call(DOMAIN, "pause", {"name": "paused"}, blocking=True)
    await hass.services.async_call(
        DOMAIN, "extend", {"group": "g", "add_duration": 60}, blocking=True
    )

    await advance(hass, freezer, 61)
    assert len(calls) == 1
    assert set(get_timers(hass)) == {"a", "paused"}
    await advance(hass, freezer, 60)
    assert len(calls) == 2
