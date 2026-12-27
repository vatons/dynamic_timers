"""Timer Manager for Dynamic Timers."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from functools import partial
import logging
from typing import Any
import uuid

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CALLBACK_TYPE, Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.script import DATA_SCRIPTS, Script, script_stack_cv
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .actions import (
    async_check_permission,
    async_compile_actions,
    async_is_trusted,
    to_storable,
)
from .const import (
    DATA_RESTART_HANDLED,
    DOMAIN,
    EVENT_TIMER_CANCELLED,
    EVENT_TIMER_CREATED,
    EVENT_TIMER_EXPIRED,
    EVENT_TIMER_EXTENDED,
    EVENT_TIMER_PAUSED,
    EVENT_TIMER_RESUMED,
    RESTART_EXECUTE,
    RESTART_RESUME,
    SAVE_DELAY,
    SIGNAL_TIMERS_UPDATED,
    STATE_ACTIVE,
    STATE_PAUSED,
    STORAGE_KEY,
    STORAGE_VERSION,
)

_LOGGER = logging.getLogger(__name__)


class TimerManager:
    """Manage dynamic timers.

    Active timers are stored as absolute UTC expiry timestamps and each has
    a single point-in-time callback scheduled for its exact expiry moment —
    there is no polling.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the timer manager."""
        self.hass = hass
        self._timers: dict[str, dict[str, Any]] = {}
        self._store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._unsub_expiry: dict[str, CALLBACK_TYPE] = {}
        self._unsub_started: CALLBACK_TYPE | None = None
        self._running: set[Script] = set()
        self._ready = False
        self._stopped = False

    @property
    def ready(self) -> bool:
        """Return if the manager is ready."""
        return self._ready

    @property
    def timers(self) -> dict[str, dict[str, Any]]:
        """Return all timers with their current state."""
        return {
            name: self._get_timer_state(name, timer)
            for name, timer in self._timers.items()
        }

    def _get_timer_state(self, name: str, timer: dict[str, Any]) -> dict[str, Any]:
        """Get the current state of a timer."""
        state = {
            "name": name,
            "state": timer["state"],
            "groups": timer.get("groups", []),
            "restart_behavior": timer.get("restart_behavior", RESTART_RESUME),
            "duration": timer.get("duration"),
            "created_at": timer.get("created_at"),
        }

        if timer["state"] == STATE_ACTIVE and timer.get("expiry"):
            state["expiry"] = timer["expiry"]
        elif timer["state"] == STATE_PAUSED:
            state["paused_duration"] = timer.get("remaining_duration", 0)

        return state

    @property
    def next_expiry(self) -> tuple[str, datetime] | None:
        """Return the name and expiry of the next timer to expire, if any."""
        expiries = [
            (name, expiry)
            for name, timer in self._timers.items()
            if timer.get("state") == STATE_ACTIVE
            and (expiry := self._parse_expiry(timer.get("expiry")))
        ]
        return min(expiries, key=lambda item: item[1], default=None)

    async def list_timers(
        self,
        name: str | None = None,
        group: str | None = None,
        context: Context | None = None,
    ) -> list[dict[str, Any]]:
        """Return details of matching timers.

        Actions may hold sensitive data such as lock codes, so they are only
        included for administrators and automations.
        """
        include_actions = await async_is_trusted(
            self.hass, context.user_id if context else None
        )
        result = []
        for timer_name, timer in self._timers.items():
            if name is not None and timer_name != name:
                continue
            if group is not None and group not in timer.get("groups", []):
                continue
            details = self._get_timer_state(timer_name, timer)
            details.pop("paused_duration", None)
            details["remaining"] = self._remaining(timer)
            if include_actions:
                details["actions"] = timer.get("actions", [])
            result.append(details)
        return result

    def _remaining(self, timer: dict[str, Any]) -> float:
        """Return the seconds left on a timer."""
        if timer["state"] == STATE_PAUSED:
            return timer.get("remaining_duration", 0)
        expiry = self._parse_expiry(timer.get("expiry"))
        if expiry is None:
            return 0
        return max(0, (expiry - dt_util.utcnow()).total_seconds())

    @staticmethod
    def _parse_expiry(value: Any) -> datetime | None:
        """Parse an expiry value into an aware UTC datetime.

        Naive timestamps (user-supplied new_expiry) are assumed to be local
        time.
        """
        if not isinstance(value, str):
            return None
        parsed = dt_util.parse_datetime(value)
        if parsed is None:
            return None
        try:
            return dt_util.as_utc(parsed)
        except OverflowError:
            return None

    @staticmethod
    def _add_seconds(start: datetime, seconds: float) -> datetime:
        """Add seconds to a datetime, raising a validation error on overflow."""
        try:
            return start + timedelta(seconds=seconds)
        except OverflowError as err:
            raise ServiceValidationError(
                f"Duration of {seconds} seconds is too long",
                translation_domain=DOMAIN,
                translation_key="duration_too_long",
                translation_placeholders={"duration": str(seconds)},
            ) from err

    def _raise_not_found(self, name: str) -> None:
        """Raise a validation error for an unknown timer."""
        raise ServiceValidationError(
            f"Timer '{name}' not found",
            translation_domain=DOMAIN,
            translation_key="timer_not_found",
            translation_placeholders={"name": name},
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def async_load(self) -> None:
        """Load timers from storage and start once HA is fully running."""
        data = await self._store.async_load()

        if data is not None:
            self._timers = data.get("timers", {})
            _LOGGER.debug("Loaded %d timer(s) from storage", len(self._timers))

        # Only timers restored from storage are subject to restart behavior;
        # timers created before startup completes must not be affected. Keep the
        # timer objects, not just names, so a replacement is recognised as new.
        restored = dict(self._timers)

        if self.hass.is_running:
            self._async_start(restored)
        else:
            # Restart-behavior actions may call services on integrations that
            # are still loading during setup, so wait for HA to fully start.
            async def _async_on_started(event) -> None:
                self._unsub_started = None
                # Automations attach their triggers on this same event. Yield so
                # they are listening before any expired events are fired.
                await asyncio.sleep(0)
                if not self._stopped:
                    self._async_start(restored)

            self._unsub_started = self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STARTED, _async_on_started
            )

    def _async_start(self, restored: dict[str, dict[str, Any]]) -> None:
        """Process restart behavior, schedule timers, and mark ready."""
        # Reloading the config entry is not a restart: 'execute' timers that are
        # still running must not be cut short by it.
        domain_data = self.hass.data.setdefault(DOMAIN, {})
        restarted = not domain_data.get(DATA_RESTART_HANDLED, False)
        domain_data[DATA_RESTART_HANDLED] = True

        to_execute = self._process_restored_timers(restored, restarted)

        for name in self._timers:
            if name not in self._unsub_expiry:
                self._schedule_timer(name)

        self._ready = True
        self._notify_update()
        _LOGGER.info("Timer manager ready with %d timer(s)", len(self._timers))

        # Execute last so a timer re-created with the same name during
        # execution is not clobbered by the cleanup above.
        for name, timer in to_execute:
            self._fire_expired(name, timer)
            self.hass.async_create_task(self._execute_timer_actions(name, timer))

    def _process_restored_timers(
        self, restored: dict[str, dict[str, Any]], restarted: bool
    ) -> list[tuple[str, dict[str, Any]]]:
        """Clean up restored timers and return those to execute, in expiry order.

        `restarted` is False when the config entry was merely reloaded, in which
        case only timers that have really expired are due.
        """
        timers_to_remove: list[str] = []
        timers_to_execute: list[tuple[datetime, str, dict[str, Any]]] = []
        now = dt_util.utcnow()

        for name, timer in restored.items():
            if self._timers.get(name) is not timer:
                # Cancelled or replaced before startup completed
                continue

            try:
                restart_behavior = timer.get("restart_behavior", RESTART_RESUME)

                if timer.get("state") == STATE_ACTIVE and timer.get("expiry"):
                    expiry = self._parse_expiry(timer["expiry"])
                    if expiry is None:
                        _LOGGER.error(
                            "Timer '%s' has invalid expiry timestamp '%s'. Removing timer.",
                            name,
                            timer.get("expiry"),
                        )
                        timers_to_remove.append(name)
                        continue

                    is_expired = expiry <= now

                    if restart_behavior == RESTART_EXECUTE and (
                        restarted or is_expired
                    ):
                        _LOGGER.info(
                            "Executing timer '%s' due to restart behavior", name
                        )
                        timers_to_remove.append(name)
                        timers_to_execute.append((expiry, name, timer))
                    elif is_expired:
                        if restart_behavior == RESTART_RESUME:
                            _LOGGER.info(
                                "Executing expired timer '%s' (resume behavior)", name
                            )
                            timers_to_execute.append((expiry, name, timer))
                        else:
                            _LOGGER.info("Skipping expired timer '%s'", name)
                        timers_to_remove.append(name)
                    else:
                        _LOGGER.debug(
                            "Timer '%s' will continue, expires at %s", name, expiry
                        )

                elif timer.get("state") == STATE_PAUSED:
                    _LOGGER.debug("Timer '%s' is paused, keeping", name)
                else:
                    _LOGGER.warning(
                        "Timer '%s' has invalid state '%s'. Removing timer.",
                        name,
                        timer.get("state"),
                    )
                    timers_to_remove.append(name)

            except Exception:
                _LOGGER.exception(
                    "Error processing timer '%s' during restart. Removing timer.", name
                )
                timers_to_remove.append(name)

        for name in timers_to_remove:
            self._timers.pop(name, None)
            self._unschedule_timer(name)

        if timers_to_remove:
            self._schedule_save()
            _LOGGER.info(
                "Processed %d expired/invalid timer(s) during startup",
                len(timers_to_remove),
            )

        timers_to_execute.sort(key=lambda item: item[0])
        return [(name, timer) for _, name, timer in timers_to_execute]

    async def async_stop(self) -> None:
        """Stop the timer manager and persist state."""
        self._stopped = True
        if self._unsub_started:
            self._unsub_started()
            self._unsub_started = None

        for unsub in self._unsub_expiry.values():
            unsub()
        self._unsub_expiry.clear()

        # Do not wait for a script that is waiting for us, which happens when a
        # timer's own actions reload this integration.
        stack = script_stack_cv.get() or []
        await asyncio.gather(
            *(
                script.async_stop(update_state=False)
                for script in self._running
                if script.unique_id not in stack
            )
        )

        self._ready = False
        await self._store.async_save({"timers": self._timers})
        _LOGGER.info("Timer manager stopped")

    async def async_remove_storage(self) -> None:
        """Delete all persisted timers."""
        await self._store.async_remove()

    # ------------------------------------------------------------------
    # Persistence and notifications
    # ------------------------------------------------------------------

    def _schedule_save(self) -> None:
        """Schedule a debounced save of timers to storage."""
        self._store.async_delay_save(lambda: {"timers": self._timers}, SAVE_DELAY)

    def _notify_update(self) -> None:
        """Notify entities that timer state changed."""
        async_dispatcher_send(self.hass, SIGNAL_TIMERS_UPDATED)

    # ------------------------------------------------------------------
    # Expiry scheduling
    # ------------------------------------------------------------------

    def _schedule_timer(self, name: str) -> None:
        """Schedule the expiry callback for an active timer."""
        self._unschedule_timer(name)

        timer = self._timers.get(name)
        if timer is None or timer.get("state") != STATE_ACTIVE:
            return

        expiry = self._parse_expiry(timer.get("expiry"))
        if expiry is None:
            _LOGGER.error(
                "Timer '%s' has invalid expiry timestamp '%s', not scheduling",
                name,
                timer.get("expiry"),
            )
            return

        self._unsub_expiry[name] = async_track_point_in_time(
            self.hass, partial(self._async_handle_expiry, name), expiry
        )

    def _unschedule_timer(self, name: str) -> None:
        """Cancel the expiry callback for a timer, if scheduled."""
        if unsub := self._unsub_expiry.pop(name, None):
            unsub()

    async def _async_handle_expiry(self, name: str, now: datetime) -> None:
        """Handle a timer reaching its expiry time."""
        self._unsub_expiry.pop(name, None)

        timer = self._timers.pop(name, None)
        if timer is None:
            return

        self._schedule_save()
        self._notify_update()

        _LOGGER.info("Timer '%s' expired", name)
        self._fire_expired(name, timer)

        await self._execute_timer_actions(name, timer)

    def _fire_expired(self, name: str, timer: dict[str, Any]) -> None:
        """Fire the expired lifecycle event for a timer."""
        self.hass.bus.async_fire(
            EVENT_TIMER_EXPIRED,
            {"name": name, "groups": timer.get("groups", [])},
            context=self._timer_context(timer),
        )

    # ------------------------------------------------------------------
    # Action execution
    # ------------------------------------------------------------------

    async def _execute_timer_actions(self, name: str, timer: dict[str, Any]) -> None:
        """Run a timer's actions as a Home Assistant script."""
        try:
            sequence = await async_compile_actions(self.hass, timer.get("actions", []))
        except ServiceValidationError as err:
            _LOGGER.error("Cannot run the actions of timer '%s': %s", name, err)
            return

        script = Script(
            self.hass,
            sequence,
            name,
            DOMAIN,
            running_description="timer actions",
            logger=_LOGGER,
        )
        self._running.add(script)
        try:
            await script.async_run(context=self._timer_context(timer))
        except Exception:  # noqa: BLE001
            # The script has already logged what went wrong and where
            _LOGGER.error("The actions of timer '%s' were stopped by an error", name)
        finally:
            self._running.discard(script)
            self._forget_script(script)

    def _forget_script(self, script: Script) -> None:
        """Remove a finished script from Home Assistant's list of scripts.

        Scripts are normally long-lived, so Home Assistant never drops them. We
        create one per expired timer, which would leak memory. The list must not
        be emptied: Home Assistant would register another shutdown listener.
        """
        scripts = self.hass.data.get(DATA_SCRIPTS, [])
        if len(scripts) > 1:
            scripts[:] = [item for item in scripts if item["instance"] is not script]

    @staticmethod
    def _timer_context(timer: dict[str, Any]) -> Context:
        """Return a context attributing work to the timer's creator.

        Without this, actions would run as the system and bypass the
        permission checks that apply to the user who created the timer.
        """
        return Context(user_id=timer.get("user_id"), parent_id=timer.get("context_id"))

    # ------------------------------------------------------------------
    # Timer operations
    # ------------------------------------------------------------------

    async def create_timer(
        self,
        name: str | None,
        duration: float,
        actions: list[dict[str, Any]] | dict[str, Any],
        restart_behavior: str = RESTART_RESUME,
        groups: list[str] | None = None,
        context: Context | None = None,
    ) -> str:
        """Create a new timer and return its name."""
        if groups is None:
            groups = []

        # Convert single action dict to list
        if isinstance(actions, dict):
            actions = [actions]

        # Validate before touching any existing timer with this name, so a
        # rejected call leaves it running.
        user_id = context.user_id if context else None
        actions = to_storable(actions)
        sequence = await async_compile_actions(self.hass, actions)
        await async_check_permission(self.hass, sequence, user_id)

        # Generate name if not provided
        if not name:
            name = str(uuid.uuid4())

        now = dt_util.utcnow()
        expiry = self._add_seconds(now, duration)

        timer = {
            "state": STATE_ACTIVE,
            "expiry": expiry.isoformat(),
            "duration": duration,
            "created_at": now.isoformat(),
            "actions": actions,
            "restart_behavior": restart_behavior,
            "groups": groups,
            "user_id": user_id,
            "context_id": context.id if context else None,
        }

        replaced = self._timers.pop(name, None)
        self._timers[name] = timer
        self._schedule_timer(name)

        events = []
        if replaced is not None:
            _LOGGER.debug("Replaced existing timer '%s'", name)
            events.append(
                self._event(EVENT_TIMER_CANCELLED, name, replaced, replaced=True)
            )
        events.append(
            self._event(EVENT_TIMER_CREATED, name, timer, expiry=timer["expiry"])
        )
        self._commit(events, context)

        _LOGGER.info("Created timer '%s' with duration %s seconds", name, duration)
        return name

    def _commit(
        self,
        events: list[tuple[str, dict[str, Any]]],
        context: Context | None,
    ) -> None:
        """Save, update entities, then fire events for changed timers.

        Events come last so that automations they trigger see current entities.
        """
        if not events:
            return
        self._schedule_save()
        self._notify_update()
        for event_type, data in events:
            self.hass.bus.async_fire(event_type, data, context=context)

    @staticmethod
    def _event(
        event_type: str, name: str, timer: dict[str, Any], **extra: Any
    ) -> tuple[str, dict[str, Any]]:
        """Build a lifecycle event."""
        return event_type, {"name": name, "groups": timer.get("groups", []), **extra}

    def _pause(self, names: list[str]) -> list[tuple[str, dict[str, Any]]]:
        """Pause the active timers among names and return the events to fire."""
        events = []
        for name in names:
            timer = self._timers[name]
            if timer["state"] != STATE_ACTIVE:
                _LOGGER.debug("Timer '%s' is already paused", name)
                continue

            self._unschedule_timer(name)
            remaining = self._remaining(timer)
            timer["state"] = STATE_PAUSED
            timer["remaining_duration"] = remaining
            timer.pop("expiry", None)

            _LOGGER.info("Paused timer '%s'", name)
            events.append(
                self._event(EVENT_TIMER_PAUSED, name, timer, remaining=remaining)
            )
        return events

    def _resume(self, names: list[str]) -> list[tuple[str, dict[str, Any]]]:
        """Resume the paused timers among names and return the events to fire."""
        # Work out every expiry first so an error leaves all timers unchanged
        now = dt_util.utcnow()
        expiries = {
            name: self._add_seconds(now, self._remaining(self._timers[name]))
            for name in names
            if self._timers[name]["state"] == STATE_PAUSED
        }

        events = []
        for name, expiry in expiries.items():
            timer = self._timers[name]
            timer["state"] = STATE_ACTIVE
            timer["expiry"] = expiry.isoformat()
            timer.pop("remaining_duration", None)
            self._schedule_timer(name)

            _LOGGER.info("Resumed timer '%s'", name)
            events.append(
                self._event(EVENT_TIMER_RESUMED, name, timer, expiry=timer["expiry"])
            )
        return events

    def _cancel(self, names: list[str]) -> list[tuple[str, dict[str, Any]]]:
        """Cancel timers and return the events to fire."""
        events = []
        for name in names:
            timer = self._timers.pop(name)
            self._unschedule_timer(name)
            _LOGGER.info("Cancelled timer '%s'", name)
            events.append(
                self._event(EVENT_TIMER_CANCELLED, name, timer, replaced=False)
            )
        return events

    def _extend(
        self, names: list[str], add_duration: float | None, new_expiry: str | None
    ) -> list[tuple[str, dict[str, Any]]]:
        """Change the expiry of active timers and return the events to fire."""
        # Work out every expiry first so an error leaves all timers unchanged
        expiries: dict[str, datetime] = {}
        for name in names:
            if new_expiry is not None:
                expiry = self._parse_expiry(new_expiry)
                if expiry is None:
                    raise ServiceValidationError(
                        f"Invalid new_expiry '{new_expiry}'",
                        translation_domain=DOMAIN,
                        translation_key="invalid_expiry",
                        translation_placeholders={"expiry": new_expiry},
                    )
            else:
                current = self._parse_expiry(self._timers[name].get("expiry"))
                if current is None:
                    _LOGGER.error("Timer '%s' has an invalid expiry", name)
                    continue
                expiry = self._add_seconds(current, add_duration)
            expiries[name] = expiry

        events = []
        for name, expiry in expiries.items():
            timer = self._timers[name]
            timer["expiry"] = expiry.isoformat()
            self._schedule_timer(name)

            _LOGGER.info("Timer '%s' now expires at %s", name, timer["expiry"])
            events.append(
                self._event(EVENT_TIMER_EXTENDED, name, timer, expiry=timer["expiry"])
            )
        return events

    async def pause_timer(self, name: str, context: Context | None = None) -> None:
        """Pause a timer."""
        if name not in self._timers:
            self._raise_not_found(name)
        self._commit(self._pause([name]), context)

    async def resume_timer(self, name: str, context: Context | None = None) -> None:
        """Resume a paused timer."""
        if name not in self._timers:
            self._raise_not_found(name)
        self._commit(self._resume([name]), context)

    async def cancel_timer(self, name: str, context: Context | None = None) -> None:
        """Cancel a timer.

        Cancelling is idempotent: cancelling a timer that does not exist is
        not an error, so automations can safely cancel-and-recreate.
        """
        if name not in self._timers:
            _LOGGER.debug("Timer '%s' not found, nothing to cancel", name)
            return
        self._commit(self._cancel([name]), context)

    async def extend_timer(
        self,
        name: str,
        add_duration: float | None = None,
        new_expiry: str | None = None,
        context: Context | None = None,
    ) -> None:
        """Extend a timer."""
        if name not in self._timers:
            self._raise_not_found(name)
        if self._timers[name]["state"] != STATE_ACTIVE:
            raise ServiceValidationError(
                f"Timer '{name}' is not active and cannot be extended",
                translation_domain=DOMAIN,
                translation_key="timer_not_active",
                translation_placeholders={"name": name},
            )
        self._commit(self._extend([name], add_duration, new_expiry), context)

    # ------------------------------------------------------------------
    # Group operations
    # ------------------------------------------------------------------

    def _group_members(self, group: str) -> list[str]:
        """Return a snapshot of timer names belonging to a group."""
        return [
            name
            for name, timer in self._timers.items()
            if group in timer.get("groups", [])
        ]

    async def pause_group(self, group: str, context: Context | None = None) -> None:
        """Pause all active timers in a group."""
        self._commit(self._pause(self._group_members(group)), context)

    async def resume_group(self, group: str, context: Context | None = None) -> None:
        """Resume all paused timers in a group."""
        self._commit(self._resume(self._group_members(group)), context)

    async def cancel_group(self, group: str, context: Context | None = None) -> None:
        """Cancel all timers in a group."""
        self._commit(self._cancel(self._group_members(group)), context)

    async def extend_group(
        self,
        group: str,
        add_duration: float | None = None,
        new_expiry: str | None = None,
        context: Context | None = None,
    ) -> None:
        """Extend all active timers in a group."""
        active = [
            name
            for name in self._group_members(group)
            if self._timers[name]["state"] == STATE_ACTIVE
        ]
        self._commit(self._extend(active, add_duration, new_expiry), context)
