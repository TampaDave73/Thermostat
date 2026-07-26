# NoLongerEvil Control API — capabilities for a logging dashboard

Research notes for building a temperature/runtime logging dashboard on top of a
[NoLongerEvil](https://github.com/codykociemba/NoLongerEvil-Thermostat) self-hosted server.
Source: <https://docs.nolongerevil.com> (`api-reference/control/*`).

## Summary

| Goal | Feasible? | Notes |
|---|---|---|
| Log temperature over time | Yes | You must store it yourself; the server keeps no history |
| Chart when HVAC is running | Yes, accurately | Per-stage boolean equipment state, pushed on change |
| Energy consumption | Modeled only | No power/energy field exists anywhere; derive from runtime |

The Control API is a **live-state** interface, not an archive. There is no history,
time-series, or energy endpoint. Every charting feature depends on a collector you run
continuously and a database you own.

## Three separate APIs

Per `api-reference/introduction`, NLE exposes three APIs. Which one you use is decided by
where your thermostat is registered:

| API | Base URL | Auth | Availability |
|---|---|---|---|
| Hosted Service API (v1) | `https://nolongerevil.com/api/v1` | `Authorization: Bearer nle_...` | Cloud only |
| Self-Hosted Control API | `http://your-server:8082` | None by default | Self-hosted only |
| Device Protocol API | `http://your-server:8000` | Basic Auth, password **not validated** | Self-hosted; used by firmware |

**The cloud service does have a REST API.** Issue #158 concluded otherwise, but it was
guessing hostnames (`/api`, `api.nolongerevil.com`) rather than `/api/v1/...`, and the
in-UI docs page was returning HTTP 500 at the time. Documented v1 routes: `devices`,
`get-status`, `set-temperature`, `set-temperature-range`, `set-mode`, `set-away`,
`set-fan`, `set-lock`, `schedule`, `delete-device`.

The docs do not describe how to obtain an `nle_` key — check the hosted dashboard's
settings, or ask the project.

### Cloud v1 vs self-hosted: what logging loses on cloud

`GET https://nolongerevil.com/api/v1/thermostat/{deviceId}/status` returns the raw Nest
object model rather than the flattened self-hosted shape:

```json
{
  "device": {"id": "dev_abc123xyz", "serial": "02AA01AB01234567", "name": "Living Room"},
  "state": {
    "shared.02AA01AB01234567": {"value": {
      "current_temperature": 20.2, "target_temperature": 21.5,
      "target_temperature_type": "heat",
      "hvac_heater_state": true, "hvac_ac_state": false,
      "fan_mode": "auto", "can_cool": true, "can_heat": true
    }},
    "device.02AA01AB01234567": {"value": {
      "temperature_scale": "C", "fan_timer_timeout": 0,
      "compressor_lockout_enabled": true, "eco_mode_enabled": false
    }},
    "structure.<uuid>": {"value": {"away": false, "time_zone": "America/Chicago"}}
  }
}
```

Three real losses for a logging dashboard:

1. **No SSE.** There is no cloud equivalent of `/api/events`, so you must poll. Runtime
   edges get rounded to the poll interval, and short cycles can be missed entirely.
2. **No stage detail.** You get `hvac_ac_state` and `hvac_heater_state` — booleans only.
   The self-hosted `hvac` object's `cool_x2`, `aux_heat`, `fan_cooling` are absent.
3. **Humidity is not in the documented example.** It may exist undocumented, but confirm
   before designing around it — in a humid climate that field is half the value.

Also unknown: rate limits. Poll conservatively (1–5 min) and honor any 429.

Both `object_revision` and `object_timestamp` are present, which is useful — the
timestamp is authoritative for when the state actually changed, better than your poll
time.

### Self-hosted server requirements

Not a real server: a Raspberry Pi, NAS, old laptop, or VPS all qualify. Deployment is
Docker (standalone/compose/NAS), the Home Assistant add-on, or plain Python 3.11+. The
only hard requirement is 24/7 uptime, because nothing else records history.

## Migrating cloud → self-hosted without reflashing

Reflashing is **not** required. The thermostat exposes its own small HTTP API on
**port 8080**, and the backend it talks to is just a settings field (`cloudregisterurl`).
Two Control API calls handle the move:

| Call | Effect |
|---|---|
| `POST /api/scan-network` | Probes all 254 hosts of the server's `/24` on port 8080 via `GET /cgi-bin/api/settings`. Returns each device's IP, name, current `cloudregisterurl`, and a `configured` flag. |
| `POST /api/configure-nest` | Body `{"ip": "...", "api_key": "..."}` (api_key only if the device returns 401). Rewrites `cloudregisterurl` to this server via `POST http://{ip}:8080/cgi-bin/api/settings`. |

The device picks up the change on its next boot or reconnect. Because this is only a
settings write, it is reversible — pointing back at the hosted service is the same
operation with a different URL.

Note the tradeoff: `cloudregisterurl` is a single value, so the thermostat talks to the
cloud service *or* to your server, never both. Moving it means giving up the hosted
dashboard, automatic updates, and zero-config remote access in exchange for the API and
your own data.

If the device is unreachable on port 8080, check that first — issue #112 is exactly this
symptom, and without it neither call above can work.

## Remote access when self-hosted

Self-hosting removes the hosted dashboard's works-from-anywhere access, but it does not
remove remote control — it just makes you choose how to provide it.

Start from the security facts, because they rule out the naive option:

- Control API (8082) has **no authentication at all** by default.
- Device Protocol (8000) uses Basic Auth but "does **not** validate passwords" when
  self-hosted.

So port-forwarding 8082 to the internet hands full control of the HVAC to anyone who
scans for it. The docs are explicit that a public deployment must sit behind a reverse
proxy (nginx, Caddy, Traefik) that supplies the authentication the app lacks.

Ranked options:

| Approach | Effort | Notes |
|---|---|---|
| **VPN (Tailscale / WireGuard)** | Low | Phone joins the home network; 8082 stays unexposed. Nothing is published to the internet, so the missing auth stops mattering. Best default. |
| **Home Assistant + Nabu Casa** | Low, paid | Turnkey remote access plus a real mobile app, and HA records history natively. |
| **Reverse proxy + TLS + auth** | Medium | Genuinely public. Every mistake is exploitable; you own patching. |
| **NLE server on a VPS** | Medium | Thermostat then talks to the VPS over the internet on port 8000 — the port whose auth does not validate passwords. Not recommended. |

The VPN route is worth emphasizing because it is strictly more private than the hosted
service: state never leaves the house, and remote control still works from anywhere.

## The two endpoints that matter

Base URL is `http://<server>:8082`. No authentication by default — it assumes a trusted LAN.

> The README and some issues mention port **8081**; the current docs say **8082**.
> Confirm against your own deployment before hardcoding.

### `GET /api/events` — Server-Sent Events

Streams a notification whenever any device's state changes. The payload carries only the
serial:

```json
{"serial": "02AB01AC012345678"}
```

Headers: `Content-Type: text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`.

Behavioral constraints that shape the collector:

- No initial burst on connect — only future changes are sent.
- No replay/backfill. Events missed while disconnected are gone.
- A server restart drops the connection; the client must reconnect.

### `GET /status?serial={serial}` — full device state

Called after each event to fetch what actually changed. Returns 400 without a serial,
404 for an unknown device. `GET /api/devices` lists all registered serials for bootstrap.

## State schema

All temperatures are **°C**. `temperature_scale` is a display preference only — do not
use it to interpret values.

```json
{
  "serial": "02AB01AC012345678",
  "is_available": true,
  "last_seen": "2026-04-01T12:00:00",
  "name": "Living Room",
  "current_temperature": 20.5,
  "target_temperature": 21.0,
  "target_temperature_high": null,
  "target_temperature_low": null,
  "humidity": 45,
  "mode": "heat",
  "hvac": {
    "heater": true, "heat_x2": false, "heat_x3": false,
    "ac": false, "cool_x2": false, "cool_x3": false,
    "fan": false, "aux_heat": false, "emer_heat": false, "alt_heat": false,
    "humidifier": false, "dehumidifier": false,
    "auto_dehum": false, "fan_cooling": false
  },
  "eco_temperatures": {"high": 26.0, "low": 15.5},
  "is_online": true,
  "has_leaf": false,
  "capabilities": {"can_heat": true, "can_cool": false, "has_fan": false, "has_emer_heat": false},
  "eco_mode": "schedule",
  "time_to_target": 15,
  "backplate_temperature": 20.1,
  "away": false,
  "schedule_mode": "HEAT"
}
```

Fields worth logging beyond the obvious:

- `hvac.*` — 14 booleans. This is the entire basis for runtime and energy charts.
  Multi-stage (`heat_x2`, `heat_x3`, `cool_x2`, `cool_x3`) and `aux_heat`/`emer_heat`
  have very different power draw from stage 1 and must be tracked separately.
- `backplate_temperature` — a second sensor. Diverges from `current_temperature` when
  the unit runs; useful as a sanity check and for detecting sensor drift.
- `time_to_target` — the device's own recovery estimate; chart predicted vs. actual.
- `away`, `eco_mode`, `has_leaf`, `schedule_mode` — context bands to overlay on charts.
- `is_available`, `last_seen` — distinguish "HVAC genuinely off" from "collector lost
  contact." Without this, gaps silently read as off-time and understate runtime.

## Control and schedule

`POST /command` with `{"serial", "command", "value"}`:

| Command | Value |
|---|---|
| `set_temperature` | number, or `{"high", "low"}` |
| `set_mode` | `off` \| `heat` \| `cool` \| `heat-cool` \| `emergency` |
| `set_away` | boolean (this is how eco is toggled, not `set_mode`) |
| `set_fan` | `"on"` \| `"auto"` \| seconds |
| `set_eco_temperatures` | `{"high", "low"}` |
| `set_schedule` / `set_schedule_mode` | schedule object / `HEAT` \| `COOL` \| `RANGE` |

Range is 4.5–32 °C. `GET /api/schedule` returns the weekly schedule — worth pulling to
draw setpoint steps on the timeline instead of inferring them from observed changes.

Other endpoints: `/health`, `/api/stats` (server stats, not device history),
`/notify-device`, `/api/register`, `/api/scan-network`, `/api/configure-nest`,
`/api/config`, `/api/mqtt-config`.

## Energy: what "consumption" can actually mean

No endpoint reports watts, amps, kWh, or therms. The thermostat is a switch, not a meter.
Energy has to be modeled the way Nest's own Energy History did it:

```
energy = runtime_minutes(stage) x nameplate_rating(stage)
```

So the pipeline is runtime intervals first, then a per-stage rating table you supply:

For a cooling-only system the rating table is short:

| Stage | Typical unit |
|---|---|
| Compressor (`ac`) | kW — nameplate RLA x volts, or tonnage x ~1.2 kW/ton as a rough start |
| Compressor stage 2 (`cool_x2`) | kW, if the unit is two-stage |
| Blower fan (`fan`) | kW (often ~0.3–0.5 kW; non-trivial since it runs with every cycle) |

Label these as **estimates** in the UI. Runtime is measured; cost is inferred. Compressor
draw rises with outdoor temperature, so a single fixed kW figure will read low on the
hottest afternoons — exactly when consumption peaks. For real numbers you would need a
separate CT clamp or metering device.

## Cooling-only profile (Florida)

On an AC-only system most of the schema is dead weight. Narrowing it early keeps the
database and the UI clean.

**Track:** `ac`, `cool_x2`, `cool_x3`, `fan`, `fan_cooling`, and — if wired —
`dehumidifier` / `auto_dehum`.

**Ignore:** `heater`, `heat_x2`, `heat_x3`, `aux_heat`, `emer_heat`, `alt_heat`,
`humidifier`. Expect `capabilities.can_heat: false`, `mode` to be only `cool` or `off`,
`schedule_mode: "COOL"`, and `target_temperature_low` / `eco_temperatures.low` to be
irrelevant. Assert on `capabilities` at startup rather than assuming — it is the
authoritative answer for what is actually wired.

**Humidity is a first-class metric here, not a footnote.** In a humid climate a large
share of the cooling load is latent (removing water) rather than sensible (lowering
temperature), and the thermostat only targets temperature. That produces the
characteristic failure mode: the house hits 75 °F and the compressor stops, but the air
is still clammy at 60%+ RH. Log `humidity` at the same fidelity as temperature and chart
the two together — the relationship between them is the most useful thing this dataset
can show in Florida.

This also inverts the usual short-cycling advice. Long, steady runs dehumidify well;
frequent short cycles cool the air without pulling much water out, because the coil never
stays cold long enough to condense. So short-cycling here is a comfort problem, not just
a wear problem, and an oversized unit is the common cause.

Use **cooling** degree days (base ~65 °F) for normalization, and expect the seasonal
shape to be the opposite of the northern case: a long high-runtime summer plateau with
mild shoulder seasons, rather than a winter peak.

Event-driven with a polling floor:

1. On start, `GET /api/devices` → serial list; write one baseline sample per device.
2. Open `GET /api/events`; on each event, `GET /status?serial=` and write a sample.
3. Independently poll every 30–60 s regardless of events. This covers dropped
   connections, missed events, and server restarts — SSE has no replay, so polling is
   the only thing that bounds data loss.
4. Reconnect the stream with exponential backoff.

Two tables. Raw samples are the source of truth; runtime intervals are derived and are
what makes the charts fast:

```sql
-- append-only, one row per observation
samples(ts, serial, current_temp, backplate_temp, target_temp,
        target_high, target_low, humidity, mode, away, eco_mode,
        has_leaf, time_to_target, is_available, hvac_json)

-- derived: closed when the stage flips off
runtime_intervals(serial, equipment, started_at, ended_at, duration_s)
```

Deriving intervals on write (compare each sample's `hvac` against the previous) beats
scanning raw samples at query time, and it makes "left open" intervals — a run still in
progress, or one truncated by a collector outage — explicit rather than invisible.

Note that `is_available: false` should close open intervals with an "unknown" flag rather
than an off-time, so outages don't quietly understate runtime.

MQTT is an alternative ingest path: the server has an MQTT integration
(`POST /api/mqtt-config`, plus Home Assistant auto-discovery), so if you already run a
broker you can subscribe to state topics and feed Telegraf/InfluxDB instead of writing a
custom SSE client.

## Dashboard feature ideas

**Core timeline** — the chart described in the original goal:

- Temperature line (ambient + setpoint) over 24 h with HVAC runtime as shaded bands
  underneath, color-coded per stage. This one view answers "when did it run and why."
- Overlay setpoint as a step function from `/api/schedule` and shade `away`/eco periods.
- Stack multiple thermostats on a shared time axis to compare zones.

**Runtime and efficiency:**

- Daily/weekly runtime totals, split compressor vs. fan-only.
- Duty cycle by hour — what fraction of each hour the compressor ran. Approaching 100%
  through the afternoon means the unit is at capacity and cannot hold setpoint.
- Cycle analysis: count, average duration, short-cycling detection (many runs under
  ~10 min suggests oversized equipment or a bad differential, and dehumidifies poorly).
- Cooling degree day normalization — runtime per CDD makes months comparable and turns
  "the August bill was higher" into either "it was hotter" or "efficiency dropped."
- Recovery rate: °C gained per hour of runtime, trended. A slow decline is the earliest
  quantitative sign of a failing system or lost insulation.
- Predicted vs. actual `time_to_target` accuracy.

**Energy and cost** (clearly labeled as modeled):

- kWh per day with a rate table for cost, and a time-of-use split if your utility has one.
- Cost per degree of cooling delivered; month-over-month comparison.
- Setback payback — what raising the daytime setpoint 1 °F actually saved, measured
  against logged runtime rather than guessed.

**Comfort and health:**

- Temperature deviation from setpoint — how long out of band, worst offender by room.
  In summer, sustained overshoot means the unit is losing ground, not misconfigured.
- Humidity vs. temperature on one chart, with a shaded comfort box (roughly 72–78 °F and
  under 55% RH). Time spent outside that box is the real comfort score.
- Humidity at the end of each cooling cycle — rising over weeks suggests a dirty coil,
  low charge, or oversizing.
- `current_temperature` vs. `backplate_temperature` divergence as a sensor-drift check.
- Offline/`last_seen` monitoring with alerting.

**Habit and pattern views:**

- Hour-of-day x day-of-week heatmap of runtime — the single best view for spotting
  schedule waste.
- Manual override tracking: how often setpoints get changed off-schedule, and what it costs.
- "What if" comparison: model a setback schedule against logged data before committing.

**Practical notes:**

- Down-sample old data (per-minute → hourly rollups after ~30 days) or the samples table
  grows without bound.
- Store °C, convert at render time.
- Since the API has no auth, keep both the NLE server and the dashboard off the public
  internet or behind a reverse proxy with auth.
