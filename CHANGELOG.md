# Changelog

All notable changes to Spot. The version number lives in `app/version.py`
and is bumped with every change.

## 1.21.0 — 2026-12-28

No new packages: `git pull` and restart. Two tables (`fire_panels`,
`fire_events`) and two columns on `monitors` are added at start-up.

### Added
- **Fire panels** on the new page *Fire*. Spot reads the event history of a Siemens
  fire panel from its monitoring company.
  - After you add a panel, Spot loads the events of the last 12 months. Then it polls
    one time each hour. After an interruption it loads the events that it did not receive.
  - Each panel has two logs: `log` with all events, and `events` with fire alarms,
    troubles, supervisory signals, test mode and normal mode.
  - The page of the panel shows the state at the last poll, each fire alarm (and if
    the panel was on test), each test, and all events.
  - The event history contains names, phone numbers and email addresses. The logs do
    not contain them. When sign-in is on, only administrators see them.

## 1.20.0 — 2026-12-28

No new packages, no change to Spot's own tables: `git pull` and restart. Sign-in
operates as before until you set `SPOT_APP_ACCESS_ENFORCE=1`.

### Added
- **Access from 321Theater.** Spot puts its name in the list of apps of 321Theater
  (3.110.0 or later), where an administrator selects who can open Spot. Two new
  GRANT statements are necessary. Refer to *Access from 321Theater* in the README.
- The setting `SPOT_APP_ACCESS_ENFORCE`. Spot adds it to `.env` with the value `0`:
  the old rule decides, and the log shows who 321Theater would refuse. With `1`,
  321Theater decides at sign-in and on each request. Role `admin` alone then gives no
  access to Spot.

## 1.19.0 — 2026-12-23

No new packages, no database change: `git pull` and restart.

### Added
- **Uptime Kuma for each venue.** The new page *Amps → Uptime Kuma* shows the
  status and the health address of each venue, and has a push URL for each venue.
  A push message gives the names of the amps that are down or have a warning.

### Changed
- Health checks and Kuma pushes are "down" when an amp is offline, has an
  error or has a channel error. Warnings (standby, modified AmpPreset) are "up".
- Standby is now always a warning. The setting for it is removed. If you have an
  alert on the `status` monitor of an amp for values above 0.5, change it to
  1.5, or standby will cause an alert.
- A push message can have 1000 characters (it was 200).
- The JSON of the health checks contains `up`. The status of an amp in standby is
  `WARNING`, not `OK`. Thus, a keyword check for `"status": "OK"` will fail for it.

### Fixed
- After you enable an amp again, health checks do not use its status from before
  it was disabled.
- A push URL with a space or a special character is refused. Before, an error for
  such a URL could put its token in the log.
- An amp that has its address as its name gets the new address as its name when you
  change the address.

## 1.18.2 — 2026-12-23

No new packages, no database change: `git pull` and restart.

### Changed
- The README and the text in the web UI now follow ASD-STE100 Simplified
  Technical English, Issue 9. The names of pages, buttons and fields are the
  same as before, but "Colour" is now "Color".
- Some amplifier event lines have new words, for example "Amp is on".

### Fixed
- README: removed old statements about sign-in, the timezone and the version.
- Monitor form: the error for an incorrect retention now says that an empty
  field uses the default.

## 1.18.1 — 2026-12-23

No new packages: `git pull` and restart. One column is added at start-up.

### Added
- d&b amplifiers: the active input of each channel (analog or digital, and
  which one) is shown on the amp's page and every change of it is logged.

### Changed
- d&b amplifiers: the input signal graphs are on by default for new amps.
- d&b amplifiers: Spot no longer asks for a serial number. An amp that moves
  is recognised by its name and model, and its channel names are kept in the
  *Where this amplifier has been* list.

## 1.18.0 — 2026-12-23

No new packages: `git pull` and restart. Two tables (`dbamps`,
`dbamp_identities`) and two columns on `monitors` are added at start-up.

### Added
- **d&b audiotechnik amplifiers** (D90, D80, D40, D25, D20, 40D, 30D, 25D,
  10D, 5D, 5DM) on a new *Amps* page, grouped by venue. Spot keeps one
  read-only AES70 connection per amp and listens to what it pushes.
  - Every amp gets an event log (status, mutes, clips, errors, presets,
    connection), a status graph and graphs per channel for level, clips,
    limiting and mute; input signal and gain are optional.
  - IP, model, device name and serial number are kept with first and last
    seen times, so an amp that moves is recognised.
  - Bulk import from a list of addresses, a range or a network.
  - Events can be forwarded to the syslog server.
  - Reports, shows and the home page leave amplifier graphs out of their lists;
    open them from the amp's page.
- **Health checks** `/health`, `/health/amps` and `/health/amps/<id>` for
  Uptime Kuma, plus an optional Uptime Kuma push URL per amp.
- API: `GET /api/v1/amps` and `/api/v1/amps/{id}`. `/api/v1/monitors` leaves
  amplifier monitors out unless called with `?amps=1`.

## 1.17.1 — 2026-12-11

No new packages, no database change: `git pull` and restart.

### Added
- **OSC traffic view on QLab monitors.** The monitor page lists, live,
  every OSC message Spot sends to QLab and every one it receives (address,
  arguments, peer, time), including replies from an unexpected address that
  used to be dropped without a trace. A *Ping QLab* button sends `/version`
  and `/workspaces` to test the round trip. The passcode is masked.

### Fixed
- **QLab monitors never received anything.** QLab sends UDP replies and
  show control events to port 53001 on the client's machine, not back to the
  port the client sent from, so they never reached Spot's socket. Spot now
  sends `/udpReplyPort <its port>` first on every keep-alive cycle.

## 1.17.0 — 2026-12-08

**Upgrade: `git pull` and restart, as usual — but note that sign-in is ON
after this update.** At start-up Spot adds `SPOT_AUTH_DB_SCHEMA=shared` to
your existing `.env` (appended with a comment; nothing else in the file is
changed, and it is left alone if the key is already there) and logs that it
did. From then on the web UI asks for the same user name and password as
321Theater. To keep the old login-less UI, set `SPOT_AUTH_DB_SCHEMA=` (blank)
in `.env` and restart. Sign-in needs the `shared.users` and
`shared.app_sessions` tables (321Theater creates them) in the database Spot
already uses, with SELECT on `users` and SELECT/INSERT/UPDATE/DELETE on
`app_sessions` granted to Spot's role; if they are missing, the log names the
GRANT to run and pages answer 503 (Spot fails closed). No new Python
packages; no change to Spot's own tables.

### Added
- **Family sign-in.** Spot shares accounts and sessions with 321Theater,
  QSYSRadio, Leash and the other apps: signing in to any of them on the same
  host signs you in here, and *Sign out* signs you out of all of them.
  Sessions live in `shared.app_sessions` (the `session` cookie holds only a
  random id); users are read from `shared.users` and never changed. Spot
  keeps its own permission verdict and re-reads the account every 5 minutes,
  so a session made by another app never gives more rights here.
- **Who may do what.** Everyone with access (`is_app_user`, `is_app_admin` or
  role `admin`) can view everything; read-only accounts can't change
  anything; normal users can operate (enable / disable monitors and devices,
  acknowledge alerts, shows, poll now, test alert actions); administrators
  (`is_app_admin` or role `admin`) also get Setup (API keys, logging, units,
  storage, webhook test) and can create, edit or delete monitors, Modbus
  devices, Tempest stations and alert actions, and purge or clear data.
- Sign-in page in Spot's look, the signed-in name and *Sign out* in the menu,
  15 attempts per minute per IP, and sign-in events (success, failure,
  refusals, sign-out, rate limiting, sign-in unavailable, pages refused to
  read-only users or non-administrators) in the **Security** log category,
  which goes to syslog.
- Spot adds settings that are new in a version to an existing `.env` at
  start-up (append-only, keeps the file's permissions), so updates stay
  `git pull` + restart.

### Unchanged (still no sign-in needed)
- Ingest (`/api/ingest/<token>`, `/api/event/<token>`, TCP / UDP / Modbus /
  Tempest / QLab listeners), the external API `/api/v1` (API keys), static
  files, and the signage pages: the **wall display** (`/wall`) and **monitor
  live dashboards** (`/monitors/<id>/dashboard`) plus the read-only data they
  poll. Signage players can't sign in, so those pages stay public.

### Changed
- Database connections now give up after 5 s (`connect_timeout`) and a
  request waits at most 10 s for a free pooled connection.

## 1.16.0 — 2026-11-29

**No action needed to upgrade**: new columns on `monitors` are added
automatically at start-up. `git pull` and restart as usual.

### Added
- **QLab monitors.** A new listener type subscribes to a QLab 5 workspace's
  show control broadcast (OSC over UDP) and records every GO, cue start/stop,
  pause/resume/panic/stop/reset as a log line, e.g. `GO 24 · intro music
  (Audio)`. Spot re-sends `/udpKeepAlive` and `/listen` every 20 s (QLab
  forgets UDP clients after 61 s and after a workspace is reopened), supports
  a passcode and a workspace ID, and shows on the monitor page whether QLab
  is answering, with the latest events.
- **Log monitors.** HTTP, TCP and UDP monitors can record text lines instead
  of numbers (*Records → Log*). Logs get their own page instead of the chart
  dashboard: newest lines first, live, with a search box, QLab event-type
  filters with counts, an activity histogram, paging back and a filtered CSV
  export. Log tiles show the newest line and lines per hour; logs are left
  off the wall display, Reports and Shows.
- **Forwarding to syslog (e.g. FetchLog).** Set a destination on
  *Setup → Logging → Log monitor forwarding* and tick *Forward to syslog* on
  a log monitor: each new line is sent as RFC 5424 syslog with the monitor's
  name as host name. Spot keeps its own copy for the retention period.
- `GET /api/v1/monitors` now includes each monitor's `kind`, and a log
  monitor's `latest` is its newest line.

### Fixed
- **TCP monitors lost lines when busy.** With all 32 connection slots in use,
  new connections were accepted and closed at once, so senders' lines
  vanished without an error (about half were lost in a load test). Spot now
  waits for a free slot and leaves new connections queued, and logs "busy"
  at most every 30 s instead of once per connection.
- The tail of a TCP line longer than 8 KiB was stored as a line of its own;
  it is now dropped with the rest of that line.
- Lines still buffered on a TCP connection were stored after their monitor
  was disabled, and caused tracebacks after it was deleted.
- A TCP listener stopped for good if the server couldn't start a thread.
- Payloads containing NUL bytes made HTTP ingest answer 500 and TCP/UDP log
  a traceback per line; control characters are now replaced with spaces.
- The home page refresh scanned every reading of the last hour across all
  monitors instead of using the index.
- Syslog lines cut at 8 KiB could end in half a UTF-8 character, which made
  collectors show the whole line garbled.

## 1.15.0 — 2026-11-19

**No action needed to upgrade**: no schema change. `git pull` and restart as
usual.

### Added
- **Event markers on the Reports page, with a switch.** The Reports preview
  now shows the selected monitors' event markers (label-only readings), as
  the monitor pages do. A new **Event markers** checkbox turns them off for
  both the preview and the PDF; the choice is kept in the page link
  (`&events=0`).

### Fixed
- **PDF report charts buried under event lines.** A monitor that tags many
  readings (seen: a wind meter posting its gust direction as a label,
  hundreds of times a night) drew one full-height dashed line per event, on
  top of the data, turning the chart into a grey block. When there are more
  events than the chart has room for, the PDF now draws short ticks along
  the top edge with a count, as the web charts do; a handful of events
  still get labelled dashed lines, now behind the data instead of over it.

## 1.14.1 — 2026-11-19

**No action needed to upgrade**: no schema change. `git pull` and restart as
usual.

### Changed
- **Report charts layer their lines by height.** With several monitors on
  one chart, the one that sits highest is drawn at the back and the lowest
  in front, so a large series no longer covers a small one. This applies to
  the Reports and show charts and to PDF reports. Order is decided by each
  monitor's average over the range, so two lines that cross can still
  overlap where the usually-lower one spikes.

## 1.14.0 — 2026-11-19

**No action needed to upgrade**: no schema change. `git pull` and restart as
usual.

### Added
- **Pick line colours on the Reports page.** The colour square beside each
  monitor in the summary table is now a colour picker. The choice applies to
  that report's chart and its PDF and is kept in the page link
  (`&colors=<id>:<rrggbb>,…`), so a bookmarked or shared report keeps its
  colours. **Reset colours** goes back to each monitor's own colour, which is
  still set on the monitor's edit page and is not changed from Reports.

## 1.13.5 — 2026-11-19

**No action needed to upgrade**: no schema change. `git pull` and restart as
usual.

### Fixed
- **1.13.4's peak fix did not take effect.** The Reports and show charts
  were meant to draw each monitor's min/max band, but `/data/overlay`
  dropped the bucket min/max before sending the points, so the page had
  nothing to draw. It now sends them.
- **PDF report charts hid short peaks too.** The PDF did draw a min/max
  band, but as a faint fill with no outline, and a spike one bucket wide is
  too narrow for that to show: a 30.6 mph gust appeared to stop at about 25.
  The band now has an outline and a stronger fill, and is drawn for every
  monitor in the report rather than only when one is selected.

## 1.13.4 — 2026-11-19

**No action needed to upgrade**: no schema change. `git pull` and restart as
usual.

### Fixed
- **Reports and show charts hid short peaks.** Over a long range the chart
  line is drawn from bucket averages, so a brief spike was flattened: a
  single 30.6 mph gust inside a 20-second bucket drew as about 21 while the
  summary table (computed from every reading) correctly said Max 30.6. Each
  downsampled monitor now also gets its min/max band behind the line, as the
  monitor dashboard and query pages already had, so the chart reaches the
  same peaks as the table. The tooltip shows the bucket's average, min and
  max, and a note under the Reports chart says how wide the buckets are.

## 1.13.3 — 2026-11-03

**No action needed to upgrade**: no schema change. `git pull` and restart as
usual. Optionally clean up duplicates already stored (see below).

### Fixed
- **Repeated readings were stored once per copy.** A sender that posts the
  same reading several times with its own `ts` (seen: every wind reading
  arriving 10 times with the identical timestamp) filled the database with
  copies, inflated sample counts, and made the charts' gap detection see
  long silences between bursts. `/ingest` now treats a reading with the same
  monitor, timestamp, value and label as one already stored as a repeat and
  returns the existing reading's id instead of adding another. Readings
  without a sender timestamp are unaffected (each gets the server's time).

To remove duplicates already stored (keeps the first copy of each):

```sql
DELETE FROM spot.readings a USING spot.readings b
WHERE a.monitor_id = b.monitor_id AND a.ts = b.ts
  AND a.value IS NOT DISTINCT FROM b.value
  AND a.label IS NOT DISTINCT FROM b.label
  AND a.id > b.id;
```

## 1.13.2 — 2026-11-03

**No action needed to upgrade**: front-end only. `git pull` and restart as usual.

### Fixed
- **Charts showed "no data" across the whole window for sensors that send
  in bursts** (several readings at once every few minutes). Gap detection
  used the median spacing between readings, which is near zero for bursty
  data, so every pause between bursts was shaded as an outage and the line
  was broken into invisible single points. It now also allows for the
  95th-percentile spacing, so the burst cadence counts as normal while a
  real outage (a rare, long pause) is still shaded. Only raw, un-averaged
  ranges were affected; averaged long ranges (24 h+) looked mostly fine.

## 1.13.1 — 2026-11-03

Charts stay readable when a monitor has lots of events. **No action needed
to upgrade**: front-end only. `git pull` and restart as usual.

### Fixed
- **Event markers could hide the data line.** A feed that sends a text
  message every few seconds (for example `weather.windDirection = 111.0`
  arriving on a wind-speed monitor) became one event per message, and each
  was drawn as a full-height red line with a label on top of the chart.
  Event markers are now drawn behind the data, labels that would overlap
  are skipped, and when there are more events than the chart has room for
  they collapse to a thin tick strip along the top edge with a count.
- **New "Events" checkbox** on the live monitor page hides event markers
  (remembered per monitor).

## 1.13.0 — 2026-11-03

Security and robustness review. **No action needed to upgrade**: no new
tables or columns, no new required settings, `requirements.txt` and
`spot.service` are unchanged. `git pull` and restart as usual.

### Security
- **Outbound HTTP could read local files.** The sender behind the alert
  webhook, alert actions and show-report callbacks was built with Python's
  default opener, which also handles `file://`, `ftp://` and `data:` URLs —
  a `file:///…` URL was opened and reported as delivered. Outbound requests
  now go through one http(s)-only sender (`notify._send`) that still never
  follows redirects and now also never raises on protocol errors (a bad
  HTTP status line used to escape as an exception).
- **Request bodies are capped at 2 MiB** (HTTP 413 beyond that). Before,
  any client could make the server buffer an arbitrarily large body.
- **Event labels and single messages are capped at 8 KiB on every input
  path** (HTTP ingest/event now match the TCP/UDP listeners' existing cap),
  so a value regex never scans an unbounded string. Value regexes are now
  compiled once per pattern instead of per message.
- **Cross-site request guard** also refuses POSTs that the browser marks
  `Sec-Fetch-Site: cross-site` (in addition to the Origin/Referer check).
- **New optional `SPOT_ALLOWED_HOSTS`** (blank = off, the previous
  behaviour): requests addressed to any other host name get 421, which
  blocks DNS-rebinding pages from driving the login-less UI.
- **Security headers**: `X-Content-Type-Options: nosniff` and
  `Referrer-Policy: same-origin` everywhere, and `X-Frame-Options:
  SAMEORIGIN` on every page except `/wall` and monitor dashboards (which
  stay embeddable in signage players / portals). The flash-message cookie is
  `HttpOnly; SameSite=Lax`.
- **Placeholder secret key**: if `SPOT_SECRET_KEY` is blank, `dev-secret`
  or `please-change-me`, Spot now uses a random key per run and logs a
  warning, instead of signing cookies with a publicly known key. (The key
  only signs flash messages, so nothing else changes.)
- **CSV formula injection**: text columns (monitor, unit, label) starting
  with `=`, `+`, `-`, `@`, tab or CR are written with a leading `'` so
  spreadsheets show them instead of executing them. Labels come from the
  network, e.g. `=HYPERLINK(…)` over UDP. Numeric columns are unchanged.
- `SPOT_DB_SCHEMA` containing a double quote is refused at start-up (it is
  quoted into DDL).

### Fixed
- **NaN / Infinity readings were accepted** (`nan`, `inf`, `{"value":
  "NaN"}`, a float32 Modbus register holding NaN) and stored. One such row
  made every JSON response containing it invalid (browsers reject bare
  `NaN`), breaking that monitor's charts, and poisoned averages and alerts.
  They are now refused as malformed (400 over HTTP, logged for TCP / UDP /
  Modbus). JSON responses also turn any non-finite number into `null`, so
  rows stored by older versions no longer break pages. To remove them:
  `UPDATE spot.readings SET value = NULL WHERE value IN ('NaN', 'Infinity', '-Infinity') AND label IS NOT NULL;`
  `DELETE FROM spot.readings WHERE value IN ('NaN', 'Infinity', '-Infinity');`
  (use your `SPOT_DB_SCHEMA` in place of `spot`)
- **Setup → Logging could fail with a server error** ("deque mutated
  during iteration") when anything logged while the page was being built.
  The recent-lines buffer is now copied under its lock.
- **A dead TCP syslog collector stalled the whole application**: every log
  line, from every thread, retried a 5-second connect while holding the
  handler lock. After a failed connect Spot now waits 30 s before trying
  again (counting lines in between as failed); *Send test message* always
  tries immediately.
- **Unbounded memory in Tempest listeners**: the station page's per-device
  and per-message-type tables were keyed by whatever serial numbers and
  `type` strings arrived over UDP. Unknown message types are now counted as
  *ignored* (not by name) and at most 64 devices are remembered (least
  recently heard dropped). An unexpected `type` could also stop the station
  page's live refresh; it can't now. Dew point is no longer computed from
  impossible humidity / temperature values.
- **Unbounded alert-action queue**: at most 1,000 sends wait at once;
  beyond that the oldest pending retries are dropped first, with an error
  logged.
- **Raw series requests had no size limit**: `/data/…/series`, `/recent`
  and `/overlay` without `max_points` loaded every reading in range (up to a
  year, 50 monitors) into memory. They now bucket past 100,000 readings, as
  if `max_points` had been given. Spot's own pages always pass `max_points`,
  so they are unaffected; `/api/v1` already capped this.
- **Modbus reads**: a response header announcing more than a Modbus frame
  can hold is refused, and the device timeout now bounds the whole read,
  so a device trickling bytes can't hold its poller indefinitely.
- **Saving a monitor, Modbus device or Tempest station with a name already
  in use** gave a server error; it now says so on the form. A failed
  Tempest station save no longer leaves the station's listener stopped.
- `/api/event/<token>` with a JSON body that isn't an object (e.g. `[1]`)
  gave a server error; it now returns 400.
- Storage page with a mixed-case or punctuated `SPOT_DB_SCHEMA` failed to
  look up table sizes (unquoted identifiers).
- Multipart callback headers strip quotes / control characters from field
  and file names (defence in depth; names were already sanitised).

### Changed (internal)
- Form POST handlers in `routes/web.py` share one `@_form_view` decorator
  instead of four copies of a `_save_x` / `_save_x_checked` wrapper pair.
- `queries.fetch_points`, `notify` senders, `util.format_bytes` and
  `shows.deliver_show` rewritten without the accreted special cases;
  results are unchanged.

## 1.12.0 — 2026-11-03

### Added
- **Tempest weather stations** (Setup → *Tempest weather stations*,
  `/tempest`): Spot listens for a WeatherFlow Tempest hub's UDP broadcasts
  (the hub's own port 50222, or any port a router forwards them to) and
  records whichever values you choose. A station is one UDP port plus an
  optional list of device / hub serial numbers to accept; its page shows
  every value the hub is sending live (temperature, humidity, pressure,
  wind, rain, UV, solar, lightning, battery, signal, calculated dew point),
  which devices it has heard from, and an *Add monitor* link beside each
  value. Monitors of the new listener type **Tempest** bind to a station and
  one sensor value and are stored in the unit you pick (°F or °C, mph /
  km/h / knots / m/s, inHg / mb, inches / mm, miles / km); rain-start and
  lightning-strike events become event markers. Readings carry the hub's
  own timestamp when it is plausible (within 5 minutes of the server
  clock). New table `tempest_stations` and columns
  `monitors.tempest_station_id` / `monitors.tempest_field`, created
  automatically on start.

## 1.11.0 — 2026-10-29

### Added
- **Alert actions** (Alerts page → *Actions*, `/alerts/actions/new`): send a
  UDP, TCP or HTTP request when an alert is raised and, optionally, another
  when it clears — e.g. a warning light on/off or a show-control cue. Each
  action can be limited to one monitor and/or one alert type, and its
  messages and URLs take placeholders (`{monitor}`, `{value}`, `{on}`, …);
  TCP/UDP messages understand `\r`, `\n`, `\xHH`. HTTP sends record the
  status code (any 2xx is delivered). Failed sends are retried (default 2
  more times, 10 s apart) on a background thread; a retry still waiting
  when the alert changes state is dropped. *Test raise* / *Test clear*
  buttons send once with sample values and show the result. New table
  `alert_actions`, created automatically on start.

### Changed
- Turning alerting off for a monitor (disabling it or clearing its
  thresholds) now sends the alert actions' *clear* request for its open
  alerts, so nothing is left switched on. The log and webhook stay quiet
  about these closes, as before.

## 1.10.0 — 2026-10-25

### Added
- **Plain-language key to the summary figures** on the show page and
  Reports page (*What these numbers mean*), in two sections: *Measured
  values* (straight from the readings) and *Calculated sound values* (Leq,
  L10, L90), plus a note on what a difference in dB sounds like. The wording
  lives in `app/glossary.py` and is shared with the PDF.
- **Setup → Units** (`/setup/units`): choose which units are sound levels
  (dB, dBA, dBC, or any other) and so get Leq / L10 / L90 and are used for
  show start/end detection. Until a list is saved, every unit starting with
  "dB" counts, as before.

- **Monitor categories**: an optional *Category* on each monitor (e.g. Audio,
  Weather, Room Temps). The Monitors page has a *Group by: Location |
  Category* switch (remembered; `?group=`), the wall display a category menu
  (`/wall?category=Audio`, combinable with `?location=`), and `/api/v1`
  monitor listings and stats include `category`. New column
  `monitors.category`, added automatically on start.

### Changed
- **PDF reports redesigned** as a single portrait page for non-technical
  readers (show reports, Reports, single-monitor exports, `/api/v1/report.pdf`):
  header with the Spot name and tagline beside the logo and the date and
  times large on the right (the show name, if any, below); the chart with horizontal
  `HH:MM` time labels (the date is given once below the axis) instead of
  45° timestamps, event markers as labelled dashed lines (now on multi-monitor
  reports too) and a colour key above it; a *Measured values* table and a
  *Calculated sound values* table, each column with a few words saying what
  it is; and short notes on Max, Leq, L10, L90 and decibels. The chart takes
  whatever space the tables leave; with very many monitors the page scales
  down, so it is always one page. Values show one decimal place.
- Single-monitor PDF exports of sound monitors now include Leq, L10 and L90.
- **Poppins**, Spot's brand font, in the web UI, wall display, charts and PDF
  reports, with SemiBold (600) as the bold weight. Served from
  `app/static/fonts/` (no CDN; SIL Open Font License), so it works offline;
  PDFs fall back to Helvetica if the files are missing.

### Fixed
- **Leq was far too high for any sound monitor with event markers** in range
  (e.g. 279 dB instead of 93 dB): label-only event rows were counted as
  300 dB readings. Affects the show page, Reports, PDFs, show webhooks and
  `/api/v1/stats`.
- A show mixing a dB monitor with a non-dB one (e.g. dBA and °F) no longer
  fails to open with a server error.

## 1.9.0 — 2026-10-24

### Added
- **Setup → Logging & syslog** (`/setup/logging`), applied live without a
  restart and stored in the database (overrides `.env`; *Reset to .env*):
  syslog on/off, destination (local socket or `host:port`), **UDP or TCP**,
  **app name** (syslog tag), facility; one level per log category (Alerts,
  API requests, Security, Data ingest, UI changes, Show reports & webhooks,
  Listeners & Modbus, Exports, System); syslog status (connected, sent,
  failed, last error) and *Send test message*; a filterable view of the last
  500 log lines.
- **API access log**: one line per `/api/v1` request — method, path,
  status, duration, size, API key name, source IP (4xx warning, 5xx error).
- **Source IP** (`[src=…]`) on every line logged while handling a web or API
  request, so UI changes and API calls are attributable.
- `spot.security` logger for rejected API keys, refused cross-site posts and
  ingest from outside `SPOT_INGEST_ALLOW`; export logging for CSV/PDF
  downloads.
- New `.env` settings `SPOT_SYSLOG_PROTOCOL` and `SPOT_SYSLOG_APP_NAME`;
  new `settings` table (created automatically).

### Fixed
- An unusable syslog destination (e.g. `/dev/log` missing) was ignored
  silently; it's now reported at start-up and on the Logging page.
- Syslog over TCP never reconnected after the collector restarted, and lost
  the first line after a disconnect without noticing. Spot's own sender
  frames lines RFC 3164 with timestamp and hostname, reconnects, detects a
  closed connection before writing, and counts undeliverable lines.

## 1.8.0 — 2026-10-24

### Removed
- **All e-mail sending.** SMTP settings (`SPOT_SMTP_*`), alert e-mails
  (`SPOT_ALERT_EMAIL_TO`), show report e-mail (`email_to` in the UI and
  API) and the *Send test e-mail* button are gone. **Scheduled reports**
  (Setup → Scheduled reports), which only ever sent e-mail, are removed too.
  Alerts still go to the log/syslog and the alert webhook; show reports
  still go to their callback URL and can be downloaded at any time.
  Existing databases keep the now-unused `report_schedules` /
  `schedule_monitors` tables and `shows.email_to` column untouched (nothing
  reads them); drop them by hand if you like:
  `DROP TABLE spot.schedule_monitors, spot.report_schedules;
  ALTER TABLE spot.shows DROP COLUMN email_to;`
  Old `SPOT_SMTP_*` lines left in `.env` are simply ignored.

### Added
- **Loading feedback** for slow requests: a spinner overlay with a
  description and elapsed time on Reports, Query, show pages and dashboard
  window changes (buttons disabled meanwhile), and a *Preparing…* notice
  for PDF/CSV downloads that clears when the file starts arriving.

### Changed
- **Faster long ranges.** Statistics are computed in one pass instead of
  six queries (percentiles share one sort; extremes found by an index walk),
  the raw-vs-downsampled check stops counting at `max_points`, and bucketing
  avoids slow NUMERIC arithmetic. For 30 days of 1 Hz data: Reports preview
  4.4 s → 2.3 s, chart data 2.3 s → 0.95 s, PDF 4.2 s → 2.5 s. Results
  unchanged (`min_at` / `max_at` are now always the *first* occurrence).

## 1.7.1 — 2026-10-24

Fixes from a full bug / memory review of 1.2–1.7.

### Fixed
- **A show or schedule name containing a line break could stop all report
  delivery**: building the e-mail raised outside the error handling, the
  attempt was never recorded, and the same show retried (and blocked the
  rest of the queue) every minute. E-mail subjects are now forced onto one
  line, message-building errors are caught, every show / schedule / alert
  notification is isolated so one failure can't stop the others, and names
  are collapsed to one line on input (API and web forms).
- **"Send now" during a show cancelled the real post-show report.** A
  manual send before the report is due is now a *preview* (`"final": false`
  in the callback); the final report still goes out after the show.
- **Callback URLs**: redirects are no longer followed; link-local /
  reserved addresses (e.g. `169.254.169.254`) are refused; URLs are
  re-checked at send time; new optional `SPOT_CALLBACK_ALLOW` host/CIDR
  allow-list.
- **Cross-site request forgery**: web-form POSTs whose Origin/Referer is
  another site are refused (403).
- Open-redirect hole in the `next` parameter (`/\evil.com`).
- API show validation: wrong types now give 400 instead of 500 or being
  accepted (`callback_url`, `email_to`, `name`, `notes`); e-mail addresses
  are checked properly; `POST /shows` upsert now really replaces the show
  (omitted optional fields are cleared); concurrent creates with the same
  `external_id` no longer 500; `external_id` is trimmed the same way on
  store and lookup.
- More than 50 monitor ids is a 400 instead of being silently trimmed.
- Detection: `detect_monitor` may now be any monitor (not only one in the
  request) and an unknown id is a 404; the default reference follows the
  order the monitors were listed in.
- Scheduled reports no longer count a reading at exactly midnight in two
  consecutive reports.
- PDF charts: axis label shows the zone of the plotted range (EDT/EST)
  rather than the zone at generation time; gaps are computed on real
  timestamps so the spring-forward hour isn't hatched as missing.
- Dashboard: changing the window during a fetch now refreshes as soon as
  that fetch ends (it could wait up to a minute). Reports: an older preview
  can no longer overwrite a newer one.
- Shutdown waits for the alert, report and schedule threads to finish their
  current pass before closing the database.
- The web *Send now* route reports an error for a show with no recipients
  instead of marking it delivered.
- docs/API.md corrections (content type, alert `value`, version line).

### Verified
- Memory/threads: ~2,700 mixed requests (API stats with detection, PDFs,
  wall, dashboards) — RSS plateaus ~220–235 MB, threads and file
  descriptors constant. Browser heap, DOM nodes and listeners flat on the
  home page, a 24 h dashboard and the wall display.
- Upgrade from the previous `main` (pre-1.1) with live HTTP / TCP / Modbus
  data via `git pull` + restart under the service's gunicorn settings:
  schema migrated automatically, data kept, all pages and ingest working.

## 1.7.0 — 2026-10-24

### Added
- **Data gaps** are shown instead of hidden: lines break and the gap is
  hatched with "no data" (pauses > 5× the median spacing, ≥ 30 s) on every
  chart and in PDF charts; dashboard window edges with no data are shaded.
- **Light theme** with a ☀/☾ toggle in the menu (per-browser); chart colours
  follow the theme. **Print stylesheet** for clean light printouts.
- Home tiles: **trend arrow** (last 5 min vs previous 15, ignoring changes
  under ~10 % of the hour's range) and a brief **flash** when the value
  changes.

### Changed
- Chart grid/text colours come from CSS variables instead of hard-coded
  hex; the Query chart uses the monitor's colour.

## 1.6.0 — 2026-10-24

### Added
- **Actual show start/end detection** (`app/detect.py`). Within ±N minutes
  (default 15) of a scheduled start/end, finds the biggest sustained rise /
  drop in a dB monitor's levels (2-minute medians over 10-second buckets,
  then snapped to the exact reading); edges with a change below `min_step`
  (default 6 dB) keep the scheduled time. Every result explains itself.
- Available on the Reports page (*Find actual start/end within ±N min*),
  per show (*Actual start and end* settings; stats, PDF, CSV and callback use
  the actual range), and in the API: `detect`, `window_minutes`,
  `min_step`, `detect_monitor` on `/stats`, `/series`, `/report.pdf`;
  `auto_detect` + `detect` on shows; `detection`, `report_start`,
  `report_end` in responses and in the show-report callback.
- Charts dim everything outside the detected range and mark the scheduled
  times; report PDFs list *Scheduled* and *Detected* times.
- Shows with detection wait for the end-search window before sending their
  report.
- New `shows` columns: `auto_detect`, `detect_monitor_id`,
  `detect_window_minutes`, `detect_min_step` (added automatically).

## 1.5.0 — 2026-10-24

### Added
- **Scheduled reports** (Setup → Scheduled reports): daily / weekly /
  monthly e-mailed PDFs covering the previous complete Eastern-time period;
  per-schedule monitors, recipients, send time (24-hour) and weekday; *Send
  now*; last-run status. A scheduler thread checks every 30 s; missed runs
  are caught up once after downtime; DST-correct periods.
- **Wall display** (`/wall`): full-screen kiosk view — large auto-sized
  values, sparklines, alert colours, 24-hour Eastern clock, location filter,
  full-screen toggle (F), idle cursor hiding, screen wake lock where
  available. Linked from the Monitors page.

## 1.4.0 — 2026-10-24

### Added
- **Shows**: named time ranges with a set of monitors (`/shows`, new, edit,
  detail page with levels table + chart, PDF/CSV, delete). Reports gains
  *Load a show…* and *Save as show…*.
- **Automatic show reports**: after a show ends (+5 min grace) Spot e-mails
  the PDF to `email_to` and/or POSTs it with JSON statistics
  (multipart/form-data) to `callback_url`; retries with exponential backoff,
  up to 6 attempts; *Send now* on the show page.
- **External API `/api/v1`** with API keys (Setup → API keys; SHA-256 hashed,
  shown once, disable/delete, last-used): `GET /`, `/monitors`, `/stats`,
  `/series`, `/report.pdf`, and shows CRUD with upsert by `external_id`,
  per-show PDF and `deliver`. JSON errors throughout.
- **Acoustic statistics**: Leq (energy-equivalent level), L10, L50, L90 for
  units starting with "dB", plus p10/p50/p90 for every monitor — in the API,
  show pages, Reports summary and PDF tables.
- **docs/API.md**: the complete integration guide for 321Theater and other
  systems.
- **`SPOT_TIMEZONE`** (default `America/New_York`): one display zone, 24-hour,
  for every time people see. Setup shows it beside the server's own zone.

### Changed
- **All times are US Eastern, 24-hour**, regardless of the viewer's
  computer: chart axes and tooltips (Chart.js now uses the Luxon date
  adapter with a fixed zone; date-fns adapter removed, Luxon vendored),
  date pickers (date + 24-hour time box instead of the browser's 12-hour
  control), quick ranges (Eastern midnights), summaries, PDFs, CSVs,
  e-mails, download file names and API responses (ISO-8601 with offset).
  Previously browser-side times followed each viewer's zone and locale.
- Navigation: Monitors · Shows · Reports · Alerts · Setup.
- Query helpers moved to `app/queries.py`, request parsing to
  `app/routes/params.py` (shared by the web data endpoints and the API).
- Report PDFs accept a title and extra metadata, and add Leq / L10 / L90
  columns when dB monitors are included.
- Alert webhook timestamps use the Eastern offset like everything else.

## 1.3.0 — 2026-10-24

### Added
- **Alerts.** Per-monitor *above* / *below* thresholds judged on a
  configurable rolling average, plus a *no data for N seconds* alert. A
  background engine (`SPOT_ALERT_INTERVAL_SECONDS`, default 15 s) opens one
  alert per crossing, tracks its worst value and closes it on recovery.
  Alerts are shown on tiles (red glow / amber when acknowledged), as a
  dashboard banner with threshold lines on the chart, on a new **Alerts**
  page (active + acknowledge, configured monitors, history) and as a menu
  badge. Every raise/recovery goes to syslog, and optionally to e-mail
  (`SPOT_SMTP_*`, `SPOT_ALERT_EMAIL_TO`) and a JSON webhook
  (`SPOT_ALERT_WEBHOOK_URL`).
- **Location** label on monitors; the Monitors page groups tiles by it.
- **Per-monitor colour**, used for its tile, dashboard line, Reports line
  and PDF charts. Monitors without one get a stable colour from the palette.
- **Setup** page gathering Modbus devices, Storage and Alerts, with the
  current notification settings and *Send test e-mail / webhook* buttons.
- `SPOT_PUBLIC_URL` for links in e-mails and webhooks.
- New tables/columns are added automatically on start (`alerts` table;
  `monitors.location`, `color`, `alert_high`, `alert_low`,
  `alert_window_seconds`, `alert_stale_seconds`).

### Changed
- Navigation is now Monitors · Reports · Alerts · Setup; Modbus and Storage
  moved under Setup (their URLs are unchanged).
- The Modbus fieldset on the monitor form uses shared styles instead of inline
  CSS.

## 1.2.0 — 2026-10-24

### Changed
- **Fully offline / internal-network capable.** Chart.js 4.4.4 and
  chartjs-adapter-date-fns 3.0.0 are vendored in `app/static/vendor/`
  (checksums and upgrade steps in its README) instead of loaded from
  jsDelivr. Previously every chart failed on a network without internet.
- New `scripts/build-wheelhouse.sh` for installing the Python dependencies
  on an offline server.
- The push examples on a monitor's page show this server's real address
  instead of `HOST:WEB_PORT`.

## 1.1.1 — 2026-10-23

Cleanup release: code that had grown by repeated patching was rewritten in
one consistent shape. Behaviour, URLs, form messages and the database
layout are unchanged unless listed under *Fixed*.

### Changed (internal)
- `app/workers.py` — new `WorkerRegistry` holds the start / stop / shutdown /
  status bookkeeping that `ListenerManager` and `ModbusManager` each had a
  copy of.
- `app/db.py` — the stack of hand-written `ALTER TABLE … ADD COLUMN IF NOT
  EXISTS` statements is now a declarative `_ADDED_COLUMNS` table (plus
  `_ALTERED_COLUMNS` for type changes) applied in a loop. New columns are
  one appended line.
- `app/routes/web.py` — monitor and Modbus forms validate through small
  helpers (`_form_str`, `_form_int`, `_check`) raising one `_FormError`,
  replacing 19 copies of "flash + redirect". New/edit pages share one
  renderer each; TCP/UDP port assignment is its own `_assign_port()`, and a
  save now uses one database session instead of three.
- `app/routes/api.py` — JSON and form-encoded ingest share one field parser.
- `app/exports.py` — each PDF colour is defined once; both PDF reports are
  laid out by one `_build_report()`; the overlay summary always uses the SQL
  aggregates (the points-based fallback was unreachable).
- Removed dead code: `janitor.get_default_retention()`,
  `ModbusManager.restart_device()`, `data._fetch_rows()`, unused imports.

### Fixed
- A JSON ingest body that isn't an object (e.g. `[1]`) returned 500 over
  HTTP; it now returns 400 `malformed payload`. The same payload over
  TCP/UDP/plain text is logged as malformed instead of raising.
- Report PDFs with more than three monitors spilled the last summary row onto
  a second page. The table and chart now shrink to keep up to ~6 monitors on
  one page, and the table header repeats if it still overflows.
- PDF charts draw a dot per reading when a series has fewer than 40, so a
  monitor with a single sample is no longer invisible.

## 1.1.0 — 2026-10-23

UI overhaul, longer dashboards, and a bug / memory-safety sweep.

### Added
- **Live readout on the Monitors page.** A tile per monitor with the latest
  value, a one-hour sparkline, the 1 h range, and a freshness dot (green /
  amber / grey). Refreshes every 5 s, pauses in hidden tabs. A filter box
  narrows tiles and the Manage table together.
- **Dashboard windows up to 7 days** (1 m … 24 h, 48 h, 7 d) with current /
  min / max / average / samples cards, event markers on the chart, pause,
  "Start Y at 0", and an *Auto* refresh rate that backs off for long windows.
  Window, refresh rate and Y-axis choice are remembered per monitor; the
  window is also kept in the URL.
- **Server-side downsampling** (`max_points=` on `series`, `recent` and
  `overlay`): long ranges come back as bucket averages with min/max, drawn
  as a shaded band. PDF charts use the same mechanism.
- `GET /data/latest` — latest value + sparkline for every monitor in two
  queries.
- `GET /data/overlay/export.csv` — one combined CSV for several monitors
  (replaces the old "open one CSV per monitor in pop-ups", which browsers
  blocked).
- `recent?stats=1` and `overlay?summary=1` for exact window statistics.
- Quick-range presets on Query and Reports (last hour, 6 h, 24 h, 7 days,
  30 days, today, yesterday, this week).
- Copy button for the auth token; Enable/Disable on the monitor detail page;
  **Report** links from the Manage table, detail page and dashboard.
- Version number shown in the footer, logged at startup, and printed in PDF
  footers. Static assets are cache-busted per version.

### Changed
- **"Overlay" is now "Reports"** (`/reports`). `/overlay` redirects with its
  query string intact. The picker is a checkbox list grouped by unit (no more
  Ctrl-click multi-select), and the page shows a per-monitor summary table.
  Selections and range are kept in the URL so reports can be bookmarked.
- Navigation highlights the current section; **+ New monitor** is a button.
- Manage table merges listener/port/thread columns into *Input* and *Status*.
- Overlay/report PDF filenames start `spot_report_` instead of `spot_overlay_`.
- Overlay PDF summary tables use exact SQL aggregates instead of the plotted
  points.
- CSV exports stream from a server-side cursor in 2,000-row chunks.
- Narrow screens: forms wrap and wide tables scroll inside themselves.

### Fixed
- **Python 3.11 / 3.12 crash:** listener, Modbus poller and janitor threads
  stored their stop flag as `self._stop`, shadowing `Thread._stop()`. On
  Debian 12 (Python 3.11) `is_alive()`/`join()` then raised
  `TypeError: 'Event' object is not callable` once a thread had exited,
  breaking the Monitors page and monitor edit / disable / delete.
- **Unbounded TCP threads:** each TCP connection got a thread with no limit.
  Now capped at 32 per listener; stopping a listener also closes its open
  client connections instead of leaving threads alive for up to 60 s.
- **Memory on long exports:** CSV exports loaded every row into memory;
  PDF exports loaded every row just to draw the chart. Both are now bounded.
- **Script injection via names:** delete/purge confirmations embedded the
  monitor or device name inside inline JavaScript, so a name containing a
  quote broke the button (and could run script). Confirmations now read a
  `data-confirm` attribute. The Query page also escaped the unit before
  writing it into HTML.
- **PDF generation failed for names with `&` or `<`** (ReportLab markup);
  `$` in names no longer triggers matplotlib math mode, and a leading `_`
  no longer hides a legend entry.
- Bad `start`/`end`/`minutes`/`seconds` values returned 500; they now return
  400 with a message. `seconds` and ranges are clamped (max 366 days).
- Dashboard used `setInterval` around `fetch`, so slow responses stacked up
  overlapping requests; polling is now sequential, cancels stale requests
  when the window changes, and stops while the tab is hidden.

## 1.0.0

Baseline before versioning was introduced: HTTP/TCP/UDP/Modbus ingest,
per-monitor dashboards, query & export, overlay, retention, storage report.
