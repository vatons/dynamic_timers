# Dynamic Timers for Home Assistant

A Home Assistant custom integration that creates fully programmable, persistent timers that can be created and managed at runtime without configuration file changes or restarts.

## Features

- **Dynamic Timer Creation**: Create timers programmatically via service calls (no YAML configuration needed)
- **Exact Scheduling**: Each timer fires at its precise expiry moment — no polling
- **Persistent Storage**: Timers survive Home Assistant restarts with configurable behavior
- **Full Script Syntax**: Run anything a Home Assistant script can, including delays, conditions and `choose`
- **Lifecycle Events**: `created`, `paused`, `resumed`, `extended`, `cancelled` and `expired` events for automations
- **Timer Management**: Pause, resume, cancel, and extend timers on the fly
- **Group Operations**: Organize timers into groups for batch control
- **Template Support**: Use Home Assistant templates in action data
- **Real-time Monitoring**: Sensors show all timers and when the next one expires

## Installation

Requires Home Assistant 2024.8 or later.

### HACS (Recommended)

1. Open HACS in Home Assistant
2. Go to "Integrations"
3. Click the three dots in the top right and select "Custom repositories"
4. Add this repository URL and select "Integration" as the category
5. Click "Install"
6. Restart Home Assistant

### Manual Installation

1. Copy the `custom_components/dynamic_timers` directory to your Home Assistant `custom_components` directory
2. Restart Home Assistant

## Configuration

1. Go to **Settings → Devices & Services**
2. Click **Add Integration** and search for **Dynamic Timer System**
3. Click to add it — no configuration needed

## Usage

### Entities

The integration creates three entities:

- **`sensor.dynamic_timers`**: Shows the number of timers (active and paused) with full timer details in attributes
- **`sensor.dynamic_timers_next_expiry`**: When the next active timer expires, with its name in the `timer` attribute (`unknown` if there is none)
- **`binary_sensor.dynamic_timers_ready`**: Shows when the system is ready after restart

### Services

#### `dynamic_timers.create`

Create a new timer that executes actions when it expires.

**Parameters:**

| Parameter | Required | Description | Example |
|-----------|----------|-------------|---------|
| `name` | No | Unique timer name (auto-generated if omitted) | `living_room_light` |
| `duration` | Yes | Time until expiry, at least 1 second (see [Durations](#durations)) | `"00:05:00"` |
| `actions` | Yes | Script syntax: a single action or a list | See examples below |
| `restart_behavior` | No | What to do on HA restart: `resume`, `skip`, or `execute` (default: `resume`) | `resume` |
| `groups` | No | List of group names for batch operations | `["lights", "safety"]` |

Creating a timer with a name that is already in use replaces the existing timer.

**Actions** use the same syntax as Home Assistant scripts and automations, so everything they support works here: `delay`, `choose`, `if`, `repeat`, `parallel`, conditions, `wait_template`, response variables, `enabled` and so on. In the UI you can build them with the visual action editor (Home Assistant switches to YAML if they contain a template). Invalid actions are rejected when the timer is created.

- Actions run in order. If one fails, the rest are skipped. As in scripts, `continue_on_error: true` lets the sequence carry on past an ordinary action error, but not past a mistake such as an action that does not exist.
- Conditions and templates are evaluated when the timer expires. If you create the timer from an automation, a script or the UI, see [Using Templates in Actions](#using-templates-in-actions).
- Once a timer has expired it no longer exists, so cancelling or replacing it does not stop actions that are already running.
- A sequence that is part way through (for example in a `delay`) when Home Assistant restarts or the integration is reloaded is stopped and **not** resumed. For a long wait that must survive a restart, create a [second timer](#cascading-timers) instead of using `delay`.

**Permissions:** actions run with the permissions of the user who created the timer. Timers created by automations run with full access, as automations do. Only administrators can use `event`, `wait_for_trigger`, device actions and `set_conversation_response`, at any level of nesting; other users can trigger an automation from the `dynamic_timers.expired` event instead. A script started by a non-administrator counts as that user.

The service optionally returns the timer name as response data — useful when the name is auto-generated:

```yaml
- action: dynamic_timers.create
  data:
    duration: 300
    actions:
      - action: light.turn_off
        target:
          entity_id: light.living_room
  response_variable: timer
# timer.name now holds the generated timer name
```

**Example - Single action (simplified format):**

```yaml
service: dynamic_timers.create
data:
  name: living_room_auto_off
  duration: 300
  actions:
    action: light.turn_off
    target:
      entity_id: light.living_room
    data:
      transition: 5
```

**Example - Single action (list format):**

```yaml
service: dynamic_timers.create
data:
  name: living_room_auto_off
  duration: 300
  actions:
    - action: light.turn_off
      target:
        entity_id: light.living_room
      data:
        transition: 5
```

**Example - Fire event when timer expires:**

```yaml
service: dynamic_timers.create
data:
  name: motion_timeout
  duration: 600
  actions:
    - event: motion_timer_expired
      event_data:
        room: living_room
        timestamp: "{% raw %}{{ now().isoformat() }}{% endraw %}"
```

**Example - Multiple actions with groups:**

```yaml
service: dynamic_timers.create
data:
  name: safety_check
  duration: 1800
  groups:
    - safety
    - notifications
  restart_behavior: execute
  actions:
    - action: lock.lock
      target:
        entity_id: lock.front_door
    - action: notify.mobile_app
      data:
        message: "Front door auto-locked after 30 minutes"
    - event: safety_timer_completed
```

#### Durations

`duration` and `add_duration` accept the same formats as the rest of Home Assistant:

| Format | Example | Meaning |
|--------|---------|---------|
| Seconds | `300` | 5 minutes |
| `"HH:MM:SS"` | `"00:05:00"` | 5 minutes |
| `"HH:MM"` | `"01:30"` | 1 hour 30 minutes |
| Mapping of `days`, `hours`, `minutes`, `seconds` | `{minutes: 5}` | 5 minutes |

Always quote the colon formats: YAML reads an unquoted `10:30` as the number 630, which would be 630 seconds.

#### `dynamic_timers.pause`

Pause an active timer or all timers in a group.

```yaml
# Pause a single timer
service: dynamic_timers.pause
data:
  name: living_room_auto_off

# Pause all timers in a group
service: dynamic_timers.pause
data:
  group: lights
```

#### `dynamic_timers.resume`

Resume a paused timer or all timers in a group.

```yaml
# Resume a single timer
service: dynamic_timers.resume
data:
  name: living_room_auto_off

# Resume all timers in a group
service: dynamic_timers.resume
data:
  group: lights
```

#### `dynamic_timers.cancel`

Cancel a timer or all timers in a group. Actions will not be executed. Cancelling a timer that does not exist is **not** an error, so automations can safely cancel-and-recreate.

```yaml
# Cancel a single timer
service: dynamic_timers.cancel
data:
  name: living_room_auto_off

# Cancel all timers in a group
service: dynamic_timers.cancel
data:
  group: lights
```

#### `dynamic_timers.extend`

Extend a timer by adding duration or setting a new expiry time.

```yaml
# Add 5 minutes to a timer
service: dynamic_timers.extend
data:
  name: living_room_auto_off
  add_duration: 300

# Set a new absolute expiry time
service: dynamic_timers.extend
data:
  name: living_room_auto_off
  new_expiry: "2025-10-20T23:00:00"

# Extend all timers in a group
service: dynamic_timers.extend
data:
  group: lights
  add_duration: 600
```

#### `dynamic_timers.list`

Return the details of all timers, or only those matching a `name` or `group`. No match returns an empty list, so it can also be used to check whether a timer exists.

```yaml
- action: dynamic_timers.list
  data:
    group: lights
  response_variable: result
- action: notify.mobile_app
  data:
    message: "{{ result.timers | count }} light timer(s) running"
```

Each timer has `name`, `state`, `groups`, `restart_behavior`, `duration`, `created_at`, `remaining` (seconds) and, when active, `expiry`. `actions` is included only for administrators and automations, because it may contain codes or other private data.

### Error handling

`pause`, `resume`, and `extend` raise a validation error (visible in automation traces and the UI) if the named timer doesn't exist, and `extend` errors if the timer is paused — so typos surface instead of silently doing nothing. `cancel` is intentionally idempotent. Provide either `name` or `group`, not both; likewise `add_duration` or `new_expiry`. Group operations skip members that aren't in a compatible state.

## Events

The integration fires these events on the Home Assistant event bus, so you can trigger automations on any timer's lifecycle without embedding actions in the timer itself:

| Event | When | Data |
|-------|------|------|
| `dynamic_timers.created` | A timer is created | `name`, `expiry`, `groups` |
| `dynamic_timers.paused` | A timer is paused | `name`, `groups`, `remaining` (seconds) |
| `dynamic_timers.resumed` | A timer is resumed | `name`, `groups`, `expiry` |
| `dynamic_timers.extended` | A timer's expiry is changed, including to an earlier time | `name`, `groups`, `expiry` |
| `dynamic_timers.expired` | A timer's actions are about to run, including on restart | `name`, `groups` |
| `dynamic_timers.cancelled` | A timer is cancelled, or replaced by a new timer with the same name | `name`, `groups`, `replaced` |

Events fire after the sensors have updated, once per timer that changed. Group operations fire one event per timer.

`replaced` is `true` when the timer was replaced rather than cancelled. If your automation re-creates cancelled timers, check that it is `false` to avoid a loop. Timers discarded by `restart_behavior: skip` fire no event.

```yaml
automation:
  - alias: "Log expired timers"
    trigger:
      - platform: event
        event_type: dynamic_timers.expired
    action:
      - service: logbook.log
        data:
          name: Dynamic Timers
          message: "Timer {{ trigger.event.data.name }} expired"
```

## Use Cases

### Auto-off for Lights

Turn the light on with motion, start the timer when motion stops, and cancel it if motion returns:

```yaml
automation:
  - alias: "Living Room Motion - Light On"
    trigger:
      - platform: state
        entity_id: binary_sensor.living_room_motion
        to: "on"
    action:
      - service: dynamic_timers.cancel
        data:
          name: living_room_motion_timer
      - service: light.turn_on
        target:
          entity_id: light.living_room

  - alias: "Living Room Motion - Start Timer"
    trigger:
      - platform: state
        entity_id: binary_sensor.living_room_motion
        to: "off"
    action:
      - service: dynamic_timers.create
        data:
          name: living_room_motion_timer
          duration: 300
          groups: ["motion_lights"]
          actions:
            - action: light.turn_off
              target:
                entity_id: light.living_room
```

### Safety Timeout

Lock doors automatically if left unlocked:

```yaml
automation:
  - alias: "Front Door Unlocked - Safety Timer"
    trigger:
      - platform: state
        entity_id: lock.front_door
        to: "unlocked"
    action:
      - service: dynamic_timers.create
        data:
          name: front_door_auto_lock
          duration: 1800
          restart_behavior: execute
          groups: ["safety"]
          actions:
            - action: lock.lock
              target:
                entity_id: lock.front_door
            - action: notify.mobile_app
              data:
                message: "Front door auto-locked after 30 minutes"
```

### Pause All Timers on Presence

Pause all timer groups when you're home, resume when away:

```yaml
automation:
  - alias: "Presence - Manage Timers"
    trigger:
      - platform: state
        entity_id: binary_sensor.someone_home
    action:
      - choose:
          - conditions:
              - condition: state
                entity_id: binary_sensor.someone_home
                state: "on"
            sequence:
              - service: dynamic_timers.pause
                data:
                  group: lights
              - service: dynamic_timers.pause
                data:
                  group: safety
          - conditions:
              - condition: state
                entity_id: binary_sensor.someone_home
                state: "off"
            sequence:
              - service: dynamic_timers.resume
                data:
                  group: lights
              - service: dynamic_timers.resume
                data:
                  group: safety
```

### Monitor Timers

Create a dashboard card to show your timers:

```yaml
type: entities
entities:
  - entity: sensor.dynamic_timers
    name: Timers
  - entity: sensor.dynamic_timers_next_expiry
    name: Next Expiry
  - entity: binary_sensor.dynamic_timers_ready
    name: System Ready
```

View timer details in attributes:

```yaml
type: markdown
content: |
  {% for timer_name, timer in state_attr('sensor.dynamic_timers', 'timers').items() %}
  ## {{ timer_name }}
  - **State**: {{ timer.state }}
  - **Expiry**: {{ timer.expiry if timer.expiry is defined else 'N/A' }}
  - **Groups**: {{ timer.groups | join(', ') if timer.groups else 'None' }}
  - **Restart Behavior**: {{ timer.restart_behavior }}
  {% endfor %}
```

**Sensor Attributes Structure:**

Each timer in the `sensor.dynamic_timers` attributes includes:
- `name` - Timer identifier
- `state` - Current state (`active` or `paused`)
- `expiry` - ISO timestamp in UTC when timer expires (for active timers)
- `paused_duration` - Seconds remaining (for paused timers)
- `duration` - The originally requested duration in seconds
- `created_at` - ISO timestamp in UTC when the timer was created
- `groups` - List of groups this timer belongs to
- `restart_behavior` - What happens on restart (`resume`, `skip`, or `execute`)

Actions are not included, because every user can read entity attributes. Use [`dynamic_timers.list`](#dynamic_timerslist) to see them.

> The `timers` attribute is excluded from recorder history to keep the database small; it is always available on the live state.

## Restart Behavior

Timers use **absolute timestamps** (stored in UTC) instead of countdowns, so they automatically continue after Home Assistant restarts and are unaffected by daylight-saving changes. Restart handling — including executing any expired or `execute`-behavior timers — waits until Home Assistant has **fully started**, so actions always reach integrations that are still loading during startup. The `binary_sensor.dynamic_timers_ready` entity turns `on` once this is complete.

The `restart_behavior` setting controls what happens to timers:

- **`resume`** (default): Active timers continue running. If a timer expired while HA was down, its actions are executed immediately on restart.
- **`skip`**: Active timers continue running. If a timer expired while HA was down, it is discarded without executing actions.
- **`execute`**: Timer actions are executed immediately on restart regardless of expiry time.

Missed timers run in the order they were due. Reloading the integration is not a restart: running timers simply continue, and only those that expired in the meantime are handled. Removing the integration deletes all of its timers.

**Examples:**

```yaml
# Default behavior - timer continues, executes if it expired during restart
service: dynamic_timers.create
data:
  name: auto_lock
  duration: 1800
  restart_behavior: resume  # or omit (default)
  actions:
    - action: lock.lock
      target:
        entity_id: lock.front_door

# Safety-critical timer that always executes on restart
service: dynamic_timers.create
data:
  name: critical_shutdown
  duration: 3600
  restart_behavior: execute
  actions:
    - action: switch.turn_off
      target:
        entity_id: switch.water_heater

# Temporary timer that gets discarded if expired during restart
service: dynamic_timers.create
data:
  name: temp_notification
  duration: 300
  restart_behavior: skip
  actions:
    - action: notify.mobile_app
      data:
        message: "Timer expired"
```

## Using Templates in Actions

Templates in action data are **rendered when the timer expires** (at execution time), not when the timer is created. This means templates will use the current state when the timer actually fires.

### Important: Preventing Home Assistant from Pre-Rendering Templates

In automations, scripts and Developer Tools, Home Assistant renders `{{ }}` **before** calling the service, so the timer receives the value from when it was created. To have a template rendered at expiry instead, wrap it in a **raw block**:

```yaml
service: dynamic_timers.create
data:
  name: notification_timer
  duration: 300
  actions:
    action: notify.mobile_app
    data:
      message: "{% raw %}Current time: {{ now().strftime('%H:%M:%S') }}{% endraw %}"
      title: "{% raw %}Temperature: {{ states('sensor.temperature') }}°C{% endraw %}"
```

Quoting style makes no difference: single-quoted templates are rendered early too.

Text without template syntax is passed through unchanged, so values such as `"+447700900123"` or `"1234"` stay strings.

**Example - Send notification with current time when timer expires:**

```yaml
service: dynamic_timers.create
data:
  name: delayed_notification
  duration: 60
  actions:
    action: notify.mobile_app_s24_ultra
    data:
      message: "{% raw %}Timer expired at {{ now() }}{% endraw %}"
```

**Example - Control device based on current state:**

```yaml
service: dynamic_timers.create
data:
  name: conditional_lights
  duration: 1800
  actions:
    action: light.turn_off
    target:
      entity_id: "{% raw %}{{ area_entities('living_room') | select('match', 'light.') | list }}{% endraw %}"
```

## Advanced Examples

### Cascading Timers

Create a timer that starts another timer when it expires:

```yaml
service: dynamic_timers.create
data:
  name: first_timer
  duration: 300
  actions:
    - event: first_timer_expired
    - action: dynamic_timers.create
      data:
        name: second_timer
        duration: 300
        actions:
          - action: light.turn_off
            target:
              entity_id: light.bedroom
```

### Conditional Actions Based on State

Use `if` or `choose` to decide what to do when the timer expires:

```yaml
service: dynamic_timers.create
data:
  name: door_check
  duration: 600
  actions:
    - if:
        - condition: state
          entity_id: binary_sensor.door
          state: "on"
      then:
        - action: notify.mobile_app
          data:
            message: "Door still open after 10 minutes!"
        - delay: "00:01:00"
        - action: siren.turn_on
          target:
            entity_id: siren.hallway
```

Or use a template to change the content of an action (using raw template syntax):

```yaml
service: dynamic_timers.create
data:
  name: conditional_timer
  duration: 600
  actions:
    action: notify.mobile_app
    data:
      message: >
        {% raw %}{% if is_state('binary_sensor.door', 'on') %}
        Warning: Door still open after 10 minutes!
        {% else %}
        Door was closed properly.
        {% endif %}{% endraw %}
```

## Troubleshooting

### Timer not executing

- Check Home Assistant logs for errors
- Verify the timer exists: check `sensor.dynamic_timers` attributes
- Ensure `binary_sensor.dynamic_timers_ready` is `on`

### Timer lost after restart

- Check `restart_behavior` - default is `resume` which continues timers
- Use `skip` to discard expired timers or `execute` to always run on restart

### Templates not working or rendering too early

- **Use `{% raw %}` blocks** around templates to prevent Home Assistant from rendering them at service call time
- Example: `message: "{% raw %}{{ now() }}{% endraw %}"`
- Check template syntax in Home Assistant Template Dev Tools
- Review logs for template rendering errors; an action whose template fails to render is not run

## Contributing

Contributions are welcome! Please open an issue or pull request on GitHub.

## License

MIT License

## Support

For issues and feature requests, please use the [GitHub issue tracker](https://github.com/vatons/dynamic_timers/issues).
