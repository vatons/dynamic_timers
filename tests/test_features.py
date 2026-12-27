"""Tests for durations, lifecycle events, the next expiry sensor and listing."""

from datetime import datetime, timedelta

from homeassistant.core import Context, callback
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed
import voluptuous as vol

from custom_components.dynamic_timers.const import DOMAIN

SENSOR = "sensor.dynamic_timers"
NEXT = "sensor.dynamic_timers_next_expiry"
ACTIONS = [{"event": "evt"}]


async def call(hass, service, context=None, **data):
    """Call a Dynamic Timers service."""
    await hass.services.async_call(
        DOMAIN, service, data, blocking=True, context=context
    )
    await hass.async_block_till_done()


async def create(hass, name="t", duration=60, context=None, **data):
    """Create a timer."""
    data = {"actions": ACTIONS, **data}
    await call(hass, "create", context, name=name, duration=duration, **data)


async def list_timers(hass, context=None, **data):
    """Return the response of the list service."""
    response = await hass.services.async_call(
        DOMAIN, "list", data, blocking=True, return_response=True, context=context
    )
    return response["timers"]


def record_events(hass) -> list:
    """Record lifecycle events with the sensor state seen when they fire."""
    log = []

    @callback
    def record(event):
        log.append((event, hass.states.get(SENSOR).attributes["timers"]))

    for kind in ("created", "paused", "resumed", "extended", "cancelled", "expired"):
        hass.bus.async_listen(f"{DOMAIN}.{kind}", record)
    return log


# --- Durations --------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (90, 90),
        (1.5, 1.5),
        ("90", 90),
        ("00:05:00", 300),
        ("01:30", 5400),  # HH:MM, as elsewhere in Home Assistant
        ({"minutes": 5}, 300),
        ({"days": 1, "hours": 2, "minutes": 0, "seconds": 3}, 93603),
        (timedelta(minutes=2), 120),
    ],
)
async def test_duration_formats(hass, init_integration, value, seconds):
    """Test every duration format for create and extend."""
    await create(hass, duration=value)
    await call(hass, "extend", name="t", add_duration=value)
    timer = hass.states.get(SENSOR).attributes["timers"]["t"]
    assert timer["duration"] == seconds
    lifetime = datetime.fromisoformat(timer["expiry"]) - datetime.fromisoformat(
        timer["created_at"]
    )
    assert lifetime.total_seconds() == 2 * seconds


@pytest.mark.parametrize(
    "value",
    [0, 0.5, -5, "-00:05:00", {}, {"minutes": 0}, {"weeks": 1}, "soon", None, 1e15],
)
async def test_invalid_durations(hass, init_integration, value):
    """Test invalid durations are rejected for create and extend."""
    with pytest.raises(vol.Invalid):
        await create(hass, duration=value)
    await create(hass)
    with pytest.raises(vol.Invalid):
        await call(hass, "extend", name="t", add_duration=value)


# --- Events -----------------------------------------------------------


async def test_lifecycle_events(hass, init_integration, freezer, hass_admin_user):
    """Test each change fires one event after the sensor has updated."""
    log = record_events(hass)
    context = Context(user_id=hass_admin_user.id)
    now = dt_util.utcnow()

    await create(hass, groups=["g"], context=context)
    await call(hass, "extend", context, name="t", add_duration=40)
    freezer.tick(30)
    await call(hass, "pause", context, name="t")
    await call(hass, "pause", context, name="t")  # no change, so no event
    freezer.tick(500)
    await call(hass, "resume", context, name="t")
    await call(hass, "resume", context, name="t")  # no change, so no event
    await call(hass, "cancel", context, name="t")

    base = {"name": "t", "groups": ["g"]}

    def at(seconds):
        return (now + timedelta(seconds=seconds)).isoformat()

    assert [(e.event_type.split(".")[1], e.data) for e, _ in log] == [
        ("created", {**base, "expiry": at(60)}),
        ("extended", {**base, "expiry": at(100)}),
        ("paused", {**base, "remaining": 70}),
        ("resumed", {**base, "expiry": at(600)}),
        ("cancelled", {**base, "replaced": False}),
    ]
    assert all(event.context is context for event, _ in log)
    assert [timers.get("t", {}).get("state") for _, timers in log] == [
        "active",
        "active",
        "paused",
        "active",
        None,
    ]


async def test_group_events(hass, init_integration):
    """Test group operations fire an event per timer changed."""
    await create(hass, "a", groups=["g"])
    await create(hass, "b", groups=["g"])
    await create(hass, "other")
    await call(hass, "pause", name="b")
    log = record_events(hass)

    await call(hass, "extend", group="g", add_duration=5)
    await call(hass, "pause", group="g")
    await call(hass, "resume", group="g")
    await call(hass, "cancel", group="g")

    assert [(e.event_type.split(".")[1], e.data["name"]) for e, _ in log] == [
        ("extended", "a"),
        ("paused", "a"),
        ("resumed", "a"),
        ("resumed", "b"),
        ("cancelled", "a"),
        ("cancelled", "b"),
    ]


# --- Next expiry sensor -----------------------------------------------


async def test_next_expiry(hass, init_integration, freezer):
    """Test the sensor follows whichever active timer expires next."""

    def current():
        state = hass.states.get(NEXT)
        return state.state, state.attributes["timer"]

    def at(seconds):
        return (start + timedelta(seconds=seconds)).isoformat(timespec="seconds")

    start = dt_util.utcnow()
    assert current() == ("unknown", None)
    assert hass.states.get(NEXT).attributes["device_class"] == "timestamp"

    await create(hass, "late", 300)
    assert current() == (at(300), "late")
    await create(hass, "soon", 60)
    assert current() == (at(60), "soon")
    await call(hass, "pause", name="soon")
    assert current() == (at(300), "late")
    await call(hass, "resume", name="soon")
    assert current() == (at(60), "soon")

    freezer.tick(61)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert current() == (at(300), "late")
    await call(hass, "cancel", name="late")
    assert current() == ("unknown", None)


# --- Listing ----------------------------------------------------------


async def test_list(hass, init_integration, freezer):
    """Test listing and filtering timers."""
    assert await list_timers(hass) == []
    await create(hass, "a", groups=["g"])
    await create(hass, "b", 100)
    freezer.tick(10)
    await call(hass, "pause", name="b")
    freezer.tick(10)

    a, b = await list_timers(hass)
    assert (a["name"], a["state"], a["remaining"]) == ("a", "active", 40)
    assert (b["name"], b["state"], b["remaining"]) == ("b", "paused", 90)
    assert a["actions"] == ACTIONS
    assert a["groups"] == ["g"]

    assert await list_timers(hass, name="a") == [a]
    assert await list_timers(hass, group="g") == [a]
    assert await list_timers(hass, name="missing") == []
    with pytest.raises(vol.Invalid):
        await list_timers(hass, name="a", group="g")


async def test_actions_only_visible_to_admins(
    hass, init_integration, hass_admin_user, hass_read_only_user
):
    """Test action data, which may include codes, is not exposed to everyone."""
    await create(hass)
    assert "actions" not in hass.states.get(SENSOR).attributes["timers"]["t"]

    (timer,) = await list_timers(hass, Context(user_id=hass_read_only_user.id))
    assert "actions" not in timer
    (timer,) = await list_timers(hass, Context(user_id=hass_admin_user.id))
    assert timer["actions"] == ACTIONS
