# Changelog

## 2.1.0

### Security

- Timer actions now run with the permissions of the user who created the timer. Previously they ran as the system, letting non-admin users call admin-only services. Timers stored by earlier versions have no recorded creator and still run as before.
- Only administrators, and automations, can use `event`, `wait_for_trigger`, device actions and `set_conversation_response` in timer actions.

### Removed

- The legacy `action_type` action format. Use `action` or `event` on its own.
- Import of `dynamic_timers:` YAML configuration. Add the integration through the UI and remove the YAML line.
- Migration of v1 stored timestamps.

### Added

- Timer actions now run on Home Assistant's own script engine, adding `delay`, `choose`, `if`, `repeat`, `parallel`, conditions, `wait_template`, device actions, response variables and templated action names.
- The visual action editor is available for `actions` in the UI.
- `duration` and `add_duration` accept `"HH:MM:SS"` and mappings such as `{minutes: 5}` as well as seconds, with a duration picker in the UI.
- `dynamic_timers.paused`, `dynamic_timers.resumed` and `dynamic_timers.extended` events.
- `sensor.dynamic_timers_next_expiry` shows when the next timer expires.
- `dynamic_timers.list` returns timer details, optionally filtered by name or group.

### Changed behavior

- Requires Home Assistant 2024.8 or later.
- `sensor.dynamic_timers` no longer exposes timer actions in its attributes, as they may contain codes and every user can read them. Use `dynamic_timers.list` instead.
- Lifecycle events fire after the sensors have updated and carry the context of the caller.
- Actions are validated when the timer is created. Invalid actions, unknown keys and empty action lists are rejected; previously they were accepted and ignored.
- Actions run in order, each finishing before the next starts. A failing action stops the rest unless it sets `continue_on_error: true`.
- An action whose template fails to render is no longer run with the raw template text.
- `pause`, `resume`, `cancel` and `extend` reject calls with both `name` and `group`, and `extend` rejects both `add_duration` and `new_expiry`; previously one was silently ignored.
- Replacing a timer fires `dynamic_timers.cancelled`. The event has a new `replaced` field to tell this apart from a cancellation.
- Timers whose actions run at restart now fire `dynamic_timers.expired`.

### Fixed

- Plain strings that look like numbers, booleans or lists (phone numbers, PINs, versions) are no longer converted to other types.
- `enabled: false` on an action is respected.
- Reloading the integration no longer immediately runs `execute` timers.
- Removing the integration deletes its stored timers, so they no longer run if it is added again.
- A timer replaced during startup is no longer mistaken for the restored one.
- Timers missed during a restart run in the order they were due.
- Values that cannot be saved are rejected instead of preventing all timers from being saved.
- Empty names and out-of-range durations give a clear validation error, and a rejected `create` leaves an existing timer with that name running.
- README: corrected the motion light example, template timing advice and sensor description.

## 2.0.0

### Breaking changes

- Setup is now via the UI (config flow). Existing `dynamic_timers:` YAML configuration is imported automatically on first restart and a repair issue reminds you to remove it.
- `pause`, `resume`, and `extend` now raise a validation error when the named timer does not exist (previously they logged a warning and silently succeeded). `cancel` remains idempotent.
- Service calls are now validated: `duration` must be a number ≥ 1, `restart_behavior` must be one of `resume`/`skip`/`execute`, `pause`/`resume`/`cancel`/`extend` require `name` or `group`, and `extend` requires `add_duration` or `new_expiry`.

### Added

- Exact per-timer scheduling: each timer fires at its precise expiry moment (previously checked once per second).
- Lifecycle events on the event bus: `dynamic_timers.created`, `dynamic_timers.expired`, `dynamic_timers.cancelled`.
- `dynamic_timers.create` optionally returns the timer name as response data (`response_variable`).
- Timers now store `duration` and `created_at`.
- Entities are grouped under a "Dynamic Timers" service device; the ready sensor is a diagnostic entity.
- Translations (`strings.json`/`en.json`) and service icons.
- Full test suite (pytest + pytest-homeassistant-custom-component) and CI running hassfest, HACS validation, ruff, and tests.

### Fixed

- All timestamps are stored as timezone-aware UTC; timers are no longer affected by DST transitions. Naive timestamps stored by v1 are migrated automatically.
- Restart-behavior actions now wait for Home Assistant to fully start before executing, so service calls reach integrations that are still loading.
- Timer state writes to disk are debounced; group operations persist once per batch instead of once per timer.
- Group operations no longer risk `dictionary changed size during iteration` under concurrent service calls.
- A timer re-created with the same name while its predecessor's actions are executing is no longer deleted.

## 1.0.0

- Initial release.
