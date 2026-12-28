# Spot

**Data acquisition, down to the last spot.**

Current version: **1.20.0** — refer to [CHANGELOG.md](CHANGELOG.md). Spot shows
its version in the footer of the web UI and on all PDF reports. It also writes
the version to the log at startup.

Spot is a small Flask + PostgreSQL application. It receives numeric readings and
event markers from monitors. A monitor can be an audio processor, a temperature
sensor, or other equipment that can use HTTP, TCP, or UDP. Spot stores the data
in an isolated Postgres schema. You can then examine, query, graph, and export
the data.

---

## Features

- **Monitor management** — add, edit, enable/disable, and delete monitors
  in the web UI. Each monitor has a name, a free-form unit (`dB`, `°F`,
  `°C`, `%`, custom…), a listener type, and an authentication token that Spot
  makes automatically. An optional **value-extraction regex** gets the number
  from sources that send text with a format (for example, `47.5dB` or
  `7:47:32 AM — 47.5dB`). An optional **decimal-places** setting rounds each
  numeric reading at ingest time. For example, use it for float32 sources with
  noise, from Modbus devices.
- **Ingest protocols for each monitor:**
  - **HTTP** — `POST /api/ingest/<token>` on the shared web port
    (JSON, form-encoded, or `text/plain`).
  - **TCP** — lines with a newline at the end, on a port for each monitor.
  - **UDP** — datagrams on a port for each monitor.
  - **Modbus** — Spot polls a Modbus TCP device (Function Code 3, Read
    Holding Registers) at an interval that you can set. It decodes one or more
    values in each cycle. Refer to [Modbus devices](#modbus-devices) below.
  - **Tempest** — Spot listens for the UDP broadcasts of a WeatherFlow Tempest
    weather station. It records the sensor values that you select, in the units
    that you select. Refer to [Tempest weather
    stations](#tempest-weather-stations).
  - **QLab** — Spot subscribes to the show control broadcast of a QLab 5
    workspace (OSC through UDP). It records each GO, cue start/stop, panic…
    as a log line. Refer to [QLab and log monitors](#qlab-and-log-monitors).

  Spot **automatically assigns** the TCP/UDP ports from the **6101–6199**
  range. Before Spot assigns a port, it makes sure that it can bind the port.
  The user cannot select a port.
- **d&b amplifiers** — add d&b audiotechnik amplifiers by IP address (or by a
  full list or range of addresses). Spot keeps one read-only connection to each
  amplifier. It records status, mutes, clips and errors, and makes a graph for
  each channel. It also keeps a record of the locations of each amplifier, and
  supplies health checks to Uptime Kuma. Refer to [d&b amplifiers](#db-amplifiers).
- **Fire panels** — Spot reads the event history of a Siemens fire panel from
  its monitoring company. It loads the last 12 months, then polls one time each
  hour. It records all events, and has a separate log for fire alarms, troubles,
  test mode and normal mode. Refer to [Fire panels](#fire-panels).
- **Log monitors** — a monitor can record text lines, not numbers.
  Logs have their own live view with a search function and an activity histogram
  (not a line graph). As with all monitors, Spot keeps the logs for a specified
  number of days. Spot can also send each line to a syslog server such as FetchLog.
- **Event markers** — send a label string (`"Show Start"`, `"Fire Alarm"`)
  with or without a numeric value. Spot stores the events with the readings and
  shows them as vertical markers on the graph.
- **Live readout home page** — each monitor has a tile with its last
  value, a one-hour sparkline, the 1-hour range, and a freshness dot
  (green = reporting, amber = stale, gray = nothing recent). When the browser
  tab is in view, the tiles update at intervals of 5 s. Click a tile to open
  its dashboard.
- **Alerts** — each monitor can have *above* / *below* thresholds and
  a *no data for N seconds* alert. Spot compares a threshold with the average
  for a time window that you select. Thus, one loud clap does not send an alert
  to a person. The tiles of monitors with an active alert are red, dashboards show the
  threshold lines, and the menu shows a count. Spot sends each raise / recovery
  to syslog. It can also send them to a JSON webhook.
- **Shows** — time ranges with a name (a performance, rehearsal, event) and
  their monitors. Each show has min / max / average, and **Leq, L10 and L90**
  for dB monitors. Each show also has a PDF report. After the show ends, Spot
  can automatically POST the report to a different system (such as 321Theater).
- **Actual show start/end detection** — give Spot the scheduled times. Spot
  then finds the actual curtain-up / curtain-down in the sound levels (±15 min
  by default). It uses the actual times in the report and shows what it found.
  If there is no clear change, Spot uses the schedule and gives the cause.
- **Wall display** (`/wall`) — a full-screen kiosk view for a control-room or
  backstage screen. It has very large numbers, sparklines, alert colors and a
  24-hour clock. You can filter by location or category. Make one bookmark for
  each screen.
- **External API** (`/api/v1`, an API key is necessary) for systems such as
  321Theater. These systems can get a list of monitors, and can create/update
  shows. They can also get statistics, series and PDF reports for the time range
  that they select. Full guide: **[docs/API.md](docs/API.md)**.
- **US Eastern, 24-hour everywhere** — Spot shows all times in `SPOT_TIMEZONE`
  (default America/New_York, with automatic EST/EDT changes). This applies to
  the screen, graphs, PDFs, CSVs and API responses. The time zone of the
  viewer's computer has no effect. Spot stores data in UTC.
- **Honest charts** — if a sensor sends no data for a time, the graph line has a
  gap. The graph shows a hatched area ("no data") for that time, and not a
  straight line across it. This is the same on screen and in PDFs.
- **Light theme & printing** — a ☀/☾ toggle in the menu bar changes the UI to
  a light theme. Each browser keeps its own selection. When you print a page,
  the layout is clean and light, without menus and buttons.
- **Locations, categories & colors** — a monitor can have an optional location
  (for example, a theater) and an optional category (for example, Audio,
  Weather, Room Temps). The Monitors page uses these to put the tiles in groups.
  Use *Group by* to change the groups. Each monitor can have its own color for
  its tile, graph line and PDF reports.
- **Live dashboard** — windows from 1 minute to 7 days, with current / min /
  max / average / sample-count cards. The graph shows event markers. There is a
  pause button, and an automatic refresh rate that is slower for long windows.
  For long windows, the server decreases the number of points. Thus, a day at
  1 Hz loads ~1,500 points, not 86,400. The graph shows the min/max band as a
  shaded area behind the line.
- **Query & export** — select a range or a preset (last hour, 24 h,
  7 days, today, yesterday, this week…). Spot shows the min/max/avg/count and
  the event count. You can export the range to **CSV** or to a one-page **PDF**
  report.
- **Reports** (the name was *Overlay* before) — select one or more monitors and
  a range. Spot shows a preview on one graph, with a summary table for each
  monitor. You can then download a branded **PDF report** or one combined
  **CSV**. Monitors that have the same unit use the same Y axis. Each different
  unit has its own axis (left, then right, then left again).
- **Per-monitor retention** with **global default** — each monitor can have its
  own `retention_days`. If this value is empty, `SPOT_DEFAULT_RETENTION_DAYS`
  (env) applies. A janitor thread deletes expired readings in bulk (each hour by
  default). "Purge now" is also available for each monitor.
- **Delete all data** — a button on each monitor that deletes all its readings
  (Spot keeps the monitor).
- **Storage report** — `/storage` shows the total schema bytes and the size of
  the readings table. It also shows a row count and an approximate size for each
  monitor.
- **Syslog integration** — Spot sends application errors, listener start/stop,
  retention purges, and malformed payloads to syslog. You can set the facility.
- **Isolated schema** — Spot uses one Postgres schema (default `spot`)
  in a shared database. Spot puts no data into `public`.

> If `SPOT_AUTH_DB_SCHEMA` is empty, sign-in is off and the web UI is open to each
> person who can connect to Spot. To set sign-in to on, refer to
> [Sign-in](#sign-in). That section also shows the pages that are always public.

---

## Quick install (Debian, user-folder install, runs as a systemd service)

The instructions below are for these conditions:

- The system is Debian 12+ (equivalent steps work on Ubuntu).
- The app is in `/home/<user>/Spot` (clone or copy this directory there).
- This host can connect to a Postgres instance.
- In the text below, `<user>` is the Linux user that operates Spot.

### 1. System packages

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip \
                    libpq-dev build-essential rsyslog
```

`libpq-dev` is necessary to build `psycopg2`. `rsyslog` is the default on
Debian. You can also use `syslog-ng`. If you use it, set `SPOT_SYSLOG_*` to its
socket.

### 2. Get the code

```bash
cd ~
git clone <your-fork-or-tarball-url> Spot
cd Spot
```

(or copy the project directory into `~/Spot`)

### 3. Python virtualenv & dependencies

```bash
cd ~/Spot
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

**No internet on the server?** Spot operates fully offline. All browser
libraries (Chart.js and its date adapter) are in `app/static/vendor/`, and the
Poppins brand font is in `app/static/fonts/`. Spot supplies these files, thus the
UI does not use a CDN.

For the Python packages, build a wheelhouse on a different machine. That machine
must have an internet connection and the same OS / architecture / Python version.
Then copy the wheelhouse to the server:

```bash
# on the connected machine, inside the Spot directory
./scripts/build-wheelhouse.sh            # creates ./wheelhouse/

# on the offline server, after copying the Spot directory over
python3 -m venv .venv
.venv/bin/pip install --no-index --find-links wheelhouse -r requirements.txt
```

### 4. Postgres database

Spot uses a **shared database with an isolated schema** (default schema name:
`spot`). Only a database and a role are necessary. Spot makes the schema and
the tables when it starts for the first time.

```sql
-- run as a superuser, e.g. `sudo -u postgres psql`
CREATE ROLE spot_user WITH LOGIN PASSWORD 'choose-a-strong-password';
CREATE DATABASE shared OWNER spot_user;   -- or use an existing shared DB
GRANT CREATE, USAGE ON DATABASE shared TO spot_user;
```

If the database is already there and has a different owner, let the role
make the schema:

```sql
GRANT CREATE ON DATABASE shared TO spot_user;
```

### 5. Configure

```bash
cp .env.example .env
chmod 600 .env
$EDITOR .env
```

Set these variables as a minimum:

| Variable              | What to put                                  |
|-----------------------|----------------------------------------------|
| `SPOT_DB_HOST`        | DB host / IP                                 |
| `SPOT_DB_PORT`        | DB port (default `5432`)                     |
| `SPOT_DB_NAME`        | Shared DB name                               |
| `SPOT_DB_USER`        | Role that Spot uses                          |
| `SPOT_DB_PASSWORD`    | Password of the Spot role                    |
| `SPOT_DB_SCHEMA`      | `spot` (or a different name). Spot makes the schema |
| `SPOT_WEB_HOST`       | `0.0.0.0` (all addresses) or a specified IP |
| `SPOT_WEB_PORT`       | For example, `6100`                          |
| `SPOT_SYSLOG_ADDRESS` | `/dev/log` for local rsyslog, or `host:port` for a remote collector. Empty = syslog off |
| `SPOT_SYSLOG_PROTOCOL`| `udp` (default) or `tcp` — remote syslog only |
| `SPOT_SYSLOG_APP_NAME`| Program name on each syslog line (default `spot`) |
| `SPOT_SYSLOG_FACILITY`| For example, `local0`                        |
| `SPOT_LOG_LEVEL`      | Default level for all log categories: `INFO` / `DEBUG` / `WARNING` / `ERROR` |
| `SPOT_SECRET_KEY`     | A random string                              |
| `SPOT_INGEST_ALLOW`   | Optional CSV of permitted source IPs         |
| `SPOT_JANITOR_INTERVAL_SECONDS` | Retention-cleanup interval (default `3600`) |
| `SPOT_DEFAULT_RETENTION_DAYS` | Global default retention. Empty = keep all data permanently |
| `SPOT_TIMEZONE`       | Display zone for all times, 24-hour (default `America/New_York`) |
| `SPOT_PUBLIC_URL`     | Optional. Base URL for links in webhooks, callbacks and API responses, for example `http://spot.internal:6100`. 321Theater also shows it in its list of apps |
| `SPOT_ALERT_WEBHOOK_URL` | Optional URL that receives alert JSON |
| `SPOT_ALERT_INTERVAL_SECONDS` | Interval between alert evaluations (default `15`, min `5`) |
| `SPOT_CALLBACK_ALLOW` | Optional. Hosts / CIDR ranges to which Spot can send show-report callbacks, for example `321theater.internal,10.20.0.0/16`. Empty = all, but not link-local / reserved |
| `SPOT_ALLOWED_HOSTS` | Optional. Host names / IPs that the web UI and APIs answer to (as you type them in the address bar, without the port), for example `spot.internal,10.20.1.5`. Empty = all. Refer to [Security notes](#security-notes) |
| `SPOT_AUTH_DB_SCHEMA` | Family sign-in: schema of the shared `users` / `app_sessions` tables in the same database, usually `shared`. Empty = no sign-in. Version 1.17.0 automatically adds it to an `.env` from a previous version. Refer to [Sign-in](#sign-in) |
| `SPOT_APP_ACCESS_ENFORCE` | `0` (default) = the old access rule of Spot decides. `1` = 321Theater decides who can open Spot. Version 1.20.0 automatically adds it to an `.env` from a previous version. Refer to [Access from 321Theater](#access-from-321theater) |
| `SESSION_COOKIE_SECURE` | Optional (family-wide name). `1` = sign-in cookie only through HTTPS |
| `SESSION_COOKIE_DOMAIN` | Optional (family-wide name). Cookie domain, only to share sign-in across sub-domains |

You can also change the syslog settings and the level of each category on
**Setup → Logging**. A restart is not necessary. Spot uses the settings that you
save there, not the settings in `.env`, until you press *Reset to .env*.

### 6. Smoke-test (foreground)

```bash
.venv/bin/python run.py
# Open http://<host>:6100/
```

Make sure that you see the Spot home page. To stop Spot, press `Ctrl-C`.

### 7. Install as a systemd service

Spot includes a standard `spot.service` (not a template unit). The installer
script writes the user and the install path into the unit. It then puts the unit
at `/etc/systemd/system/spot.service` and enables it:

```bash
cd ~/Spot
sudo ./scripts/install-service.sh
```

By default, the script uses the Spot directory that contains it and the user that
started `sudo`. For example, if you use `sudo ./scripts/install-service.sh` as
`cuelight`, the service operates as `cuelight`. You can give a different user or
directory:

```bash
sudo ./scripts/install-service.sh dan /home/dan/Spot
# or
SPOT_USER=dan SPOT_HOME=/home/dan/Spot sudo -E ./scripts/install-service.sh
```

After the installation, use these commands:

```bash
sudo systemctl status spot
sudo systemctl restart spot
sudo journalctl -u spot -f
```

The unit operates `gunicorn` with **a single worker and a thread pool**. This is
important. The TCP/UDP listeners must be in one process. If they are not, two
processes try to bind the same ports. The threads let Spot process more than one
HTTP request at the same time.

To uninstall Spot:

```bash
sudo systemctl disable --now spot
sudo rm /etc/systemd/system/spot.service
sudo systemctl daemon-reload
```

### 8. Open firewall ports

Open `SPOT_WEB_PORT` and the TCP/UDP monitor port range (6101–6199):

```bash
sudo ufw allow 6100/tcp           # web UI / HTTP ingest
sudo ufw allow 6101:6199/tcp      # TCP monitors (auto-assigned in this range)
sudo ufw allow 6101:6199/udp      # UDP monitors (auto-assigned in this range)
sudo ufw allow 50222/udp          # Tempest weather station broadcasts (if used)
```

### 9. Syslog

Spot always writes its log to the service log (`journalctl -u spot`). It can
also send each line to syslog. Configure syslog in `.env` or, more easily, on
**Setup → Logging** (refer to *Logging & syslog* below).

With `SPOT_SYSLOG_ADDRESS=/dev/log`, the lines go to the syslog daemon of this
server. To send them to a dedicated file, make a file at
`/etc/rsyslog.d/30-spot.conf`:

```
if $programname == 'spot' then /var/log/spot.log
& stop
```

Then use the command `sudo systemctl restart rsyslog`. If you change the
**app name** on the Logging page, use that name in the rule, not `spot`.

For a remote collector, set `SPOT_SYSLOG_ADDRESS=loghost.example.com:514`.
You can also set `SPOT_SYSLOG_PROTOCOL=tcp`.

### 10. Upgrades

```bash
cd ~/Spot
git pull
sudo systemctl restart spot
```

No other steps are usually necessary for an upgrade. When Spot starts, it makes
all new tables and adds all new columns. It does not change the data that is
in the database. All new settings have defaults.

A version can make a setting necessary in an installation that you upgrade. At
startup, **Spot adds this setting to the end of `.env`**, with a comment that
tells you about it. Spot does not change the lines that are already in the file.

If a key is in the file or in the service environment, Spot does not change it.
This also applies if the key is empty. The file keeps its owner and permissions.
The log (Security category, thus also syslog) shows what Spot added.

Version 1.17.0 adds `SPOT_AUTH_DB_SCHEMA=shared`, which sets sign-in to on.
Version 1.20.0 adds `SPOT_APP_ACCESS_ENFORCE=0`, which does not change sign-in.

Use `.venv/bin/pip install -r requirements.txt` again only if the pull changed
`requirements.txt` (`git diff HEAD@{1} -- requirements.txt` shows this). Use
`sudo ./scripts/install-service.sh` again only if `spot.service` changed. The
CHANGELOG shows what each version adds.

To make sure that the new version is in operation, look at the footer (or use
`journalctl -u spot | grep started`).

`Base.metadata.create_all` migrates the schema. It only adds new tables/columns
that it does not find in the database. For destructive changes, a manual
migration is necessary.

---

## Using Spot

### Page map

| URL | Menu | What it's for |
|-----|------|---------------|
| `/` | Monitors | Live tiles for each monitor (in groups by location or category, `?group=`) + Manage table |
| `/wall` | Monitors → *Wall display* | Full-screen kiosk view (`?location=…`, `?category=…`, `?ids=…`) |
| `/monitors/new`, `/monitors/<id>/edit` | *+ New monitor*, Edit | Monitor settings: input, unit, location, category, color, alerts, retention, rounding |
| `/monitors/<id>` | (click a monitor) | Details, push examples with the auth token, purge / delete data |
| `/monitors/<id>/dashboard` | Dashboard | Live graph, 1 min – 7 days |
| `/monitors/<id>/query` | Query | The range that you select: statistics, graph, CSV / PDF |
| `/shows`, `/shows/new`, `/shows/<id>` | Shows | Performances: levels, detection, PDF, automatic report delivery |
| `/reports` | Reports | More than one monitor on one graph. PDF / CSV. Load / save shows (`/overlay` redirects here) |
| `/alerts` | Alerts | Active alerts (acknowledge), thresholds in use, actions, history |
| `/alerts/actions/new`, `/alerts/actions/<id>/edit` | Alerts → + New action, Edit | UDP / TCP / HTTP request on alert raise and clear |
| `/setup` | Setup | Hub: links below, time zone check, webhook settings and test button (`/setup/test-webhook`) |
| `/setup/api-keys` | Setup → API keys | Keys for `/api/v1` (321Theater and other systems) |
| `/setup/units` | Setup → Units | Units that are sound levels (these get Leq / L10 / L90, and show start/end detection uses them) |
| `/setup/logging` | Setup → Logging & syslog | Syslog destination / transport / app name / facility, what to log, recent log |
| `/modbus`, `/modbus/new`, `/modbus/<id>` | Setup → Modbus devices | Modbus TCP sensors that Spot polls |
| `/tempest`, `/tempest/new`, `/tempest/<id>` | Setup → Tempest weather stations | Tempest hubs that Spot receives through UDP. Live view of the data that each hub sends |
| `/amps`, `/amps/new`, `/amps/import`, `/amps/kuma`, `/amps/<id>` | Amps | d&b amplifiers by venue: status, channels, events, graphs, all locations of each unit |
| `/fire`, `/fire/new`, `/fire/<id>` | Fire | Fire panels: state at the last poll, fire alarms, tests, all events |
| `/health`, `/health/amps`, `/health/amps/<id>` | — | Health checks for Uptime Kuma and equivalent tools (no sign-in) |
| `/storage` | Setup → Storage | Database size and rows for each monitor |
| `/login`, `/logout` | your name, *Sign out* | Family sign-in (only while `SPOT_AUTH_DB_SCHEMA` is set) |
| `/api/v1/…` | — | External API, refer to [docs/API.md](docs/API.md) |
| `/api/ingest/<token>`, `/api/event/<token>` | — | Send readings / events to Spot (refer to *Push data* below) |
| `/data/…` | — | Internal JSON that the pages use (refer to the list in *Query & export*). Not a stable contract |

### Add a monitor

Go to **New Monitor**. Select a name, the unit, and the listener type. For
TCP/UDP, Spot selects an available port in 6101–6199 when you save. Spot binds
the port to make sure that it is available. If the port is not available, Spot
tries the next port. The detail page of the monitor shows its auth token, its
assigned port, and push examples that you can copy and paste.

Open firewall rules for the ports that Spot assigns, for example:

```bash
sudo ufw allow 6100/tcp           # web UI / HTTP ingest
sudo ufw allow 6101:6199/tcp      # TCP monitors
sudo ufw allow 6101:6199/udp      # UDP monitors
```

### Value-extraction regex

Some sources send numbers with other text (for example, `7:47:32 AM — 47.5dB`).
On the edit form of the monitor, set **Value extraction regex** to get the
number. Spot applies the regex to each line/payload with `re.search`. Then:

1. If a named group `(?P<value>…)` matches, that group is the numeric value.
2. If not, Spot uses the first capturing group.
3. If there is no such group, Spot uses the full match.
4. An optional named group `(?P<label>…)` becomes the annotation.

Useful patterns:

| Incoming                   | Pattern                                    |
|----------------------------|--------------------------------------------|
| `47.5dB`                   | `(\d+(?:\.\d+)?)\s*dB`                     |
| `7:47:32 AM — 47.5dB`      | `(?P<value>-?\d+(?:\.\d+)?)\s*dB`          |
| `temp=72.4F`               | `temp=(?P<value>-?\d+(?:\.\d+)?)`          |
| Only the first number      | `(?P<value>-?\d+(?:\.\d+)?)`               |

To use the default free-form parser, keep the field empty (`92.3`, `92.3,Show
Start`, `Fire Alarm`, JSON, and other formats). If the regex does not match, Spot
sends this line to syslog: `malformed data … err=regex did not match …`.

### Push data

#### HTTP

```bash
# Numeric reading
curl -X POST -H "Content-Type: application/json" \
  -d '{"value": 92.3}' \
  http://HOST:6100/api/ingest/<TOKEN>

# Reading + label (annotation on a single sample)
curl -X POST -H "Content-Type: application/json" \
  -d '{"value": 92.3, "label": "Show Start"}' \
  http://HOST:6100/api/ingest/<TOKEN>

# Plain text body works too
curl -X POST -H "Content-Type: text/plain" --data '92.3' \
  http://HOST:6100/api/ingest/<TOKEN>

# Event marker only (no numeric value)
curl -X POST -H "Content-Type: text/plain" --data 'Fire Alarm' \
  http://HOST:6100/api/event/<TOKEN>
```

JSON payload shape:

```json
{ "value": 92.3, "label": "Show Start", "ts": "2026-04-28T01:00:00Z" }
```

`ts` is optional. Use it to give a reading a previous date and time. If you do not send
`ts`, Spot uses the server time.

#### TCP

Send lines with a newline at the end:

```
92.3
92.5,Show Start
Fire Alarm
```

Each line is one reading or event. Spot accepts `value`, `value,label`, or only
`label`. A comma, a space, or a tab must be between the value and the label.

```bash
printf '92.3\n92.5,Show Start\n' | nc HOST <PORT>
```

#### UDP

Send one reading in each datagram (or more than one line in each datagram, with a
newline between the lines):

```bash
printf '92.3' | nc -u -w1 HOST <PORT>
```

### Monitors (home page)

`/` shows one live tile for each monitor. The tiles are in groups below
headings, by **Location** or **Category**. To change the groups, use the
*Group by* switch next to the filter box. The page also has a **Manage** table,
which you can open or close. For each browser, Spot keeps your *Group by*
selection, the open or closed condition of the table, and the text in the
filter box.

- The large number is the newest value. If the monitor has a *decimal places*
  setting, Spot rounds the value to that setting.
- The sparkline shows the last hour (60 one-minute averages). The numbers at the
  bottom right are the lowest and the highest of those averages.
- A small arrow next to the value shows the direction of the change. Spot
  compares the last 5 minutes with the 15 minutes before them. The arrow is
  ↑ or ↓ with the quantity of the change, or → when the value is stable.
- When the value changes, it flashes for a short time in the color of the
  monitor.
- The dot is green while the monitor sends readings. It is amber when the newest
  reading is older than the stale threshold. It is gray when the reading is
  very late or when the monitor has no data.
- The stale threshold is 5 minutes. For Modbus monitors, it is 3× the poll
  interval (minimum 30 s).
- When the browser tab is hidden, the page does not poll.

### Long ranges and loading

Large requests take some seconds. An example is 30 days of a 1-second meter, which
is approximately 2.6 million readings for each monitor. During such a request, the
graph shows a spinner, the time since the start, and a message about the work
("Wait. Spot loads 30 days of readings for 3 monitors…"). The buttons that start
other requests are disabled.

During a PDF or CSV download, a *Preparing…* notice stays in the corner until
the browser starts to receive the file. Fast requests do not show these
messages. The server always downsamples graphs. Thus the browser does not show
more than approximately two thousand points.

### Gaps, themes and printing

- **Gaps:** A gap is an interval without readings that is longer than 5× the usual
  interval of the sensor. A gap is also a minimum of 30 s long. Graph lines have a
  break there, and the gap has a hatched area with a "no data" label. This is the
  same on dashboards, Query, Reports, show pages and PDFs. On a dashboard, the
  start and the end of the window are also shaded if they have no data.
- **Theme:** The ☀/☾ button at the right of the menu changes between the dark
  theme and the light theme. The browser stores the selection. The wall display
  is always dark. PDF reports keep the dark Spot style.
- **Printing:** When you print from the browser, the page uses a light layout
  without menus, filters or buttons. Each graph and each table stays together.

### Time & timezone

Spot stores all timestamps in UTC. Spot shows all times in **one display
zone, 24-hour**: `SPOT_TIMEZONE`. The default is `America/New_York`, which
changes between EST and EDT automatically. This applies to pages, graphs, date
pickers, PDFs, CSV files and API responses.

The display zone does not change with the computer of the user or with the
timezone setting of the server. Thus, if you install the server again with a
UTC clock, the times in reports do not move. Setup → *Time* shows the display
zone next to the zone of the server, and gives a warning if they are different. This
difference does not cause a problem, but logs from other tools use the zone of the
server.

Date/time fields have a date picker and a 24-hour `HH:MM:SS` box. Preset ranges
such as *Today* and *This week* start at midnight Eastern time. CSV timestamps
include their offset (`2026-10-24T19:30:00-04:00`). The names of downloaded files
use Eastern time.

### Shows

`/shows` gives a list of future, live and past shows. A show has a name, a start,
an end, and the monitors that are important for it. An example is *Hamilton — Sat
7:30 PM* with the sound meters of the Walt Disney Theater.

- **Create** a show with *+ New show*. You can also create one from Reports:
  *Save as show…* uses the selected monitors and range. Other systems can create
  shows through the API.
- **Show page:** This page shows the time of the show, the delivery status, a
  levels table and a graph. A key explains each number in easy language. The
  page also has *Download PDF* / *CSV* / *Open in Reports*.
- **Levels table:** The table gives samples, minimum, maximum and average. For
  dB monitors, it also gives **Leq**, **L10** (loud parts) and **L90**
  (background). Leq is the energy-average level, which is the standard "average
  loudness".
- **Sound units:** Set the units that are sound levels on **Setup → Units**. The
  default is all units that start with "dB".
- **Automatic report:** Give a show a callback URL, for example a 321Theater
  endpoint. Spot then sends the PDF and the statistics to that URL with a POST
  request. Spot sends them approximately 5 minutes after the show ends, to
  include late readings.
- **Failed delivery:** If a delivery fails, Spot tries again after intervals that
  increase (1, 2, 4, 8, 16 min, with a maximum of 6 attempts).
- *Send now* / *Send again* on the show page sends the report immediately. If you
  edit a show, Spot prepares the automatic delivery again.
- Reports has a **Load a show…** menu. This menu fills in the monitors and the
  range of a show.

### Detecting the actual start and end

Published times are approximate. For example, a show with a 21:00 start can
start at 20:54 or 21:04. To find the actual times, select **Find actual
start/end** on the Reports page. For a show, select *Actual start and end*. In
the API, send `detect=1` / `"auto_detect": true`.

Spot then examines the levels of one dB monitor near each scheduled time. The
range is ±15 minutes, and you can adjust it.

- **start** = the largest continuous **increase** near the scheduled start,
- **end** = the largest continuous **decrease** near the scheduled end.

Spot compares the 2-minute medians before and after each point. Thus one clap or
one shout cannot cause a detection. Spot then changes the result to the time of
the related reading. If a change is smaller than 6 dB (adjustable), Spot does not
use it and keeps the scheduled time for that start or end.

The statistics, the PDF and the CSV then include only the actual range. The graph
is dim outside that range and shows marks at the scheduled times. A line of text
explains the result. For example: *Scheduled 21:00–23:30 · actual 21:04–23:40:
start +4 min (rise of 22.1 dB); end +11 min (drop of 28.4 dB)*.

One reference monitor sets the times for all monitors in the report. This is the
first dB monitor or the one that you select. If detection is on for a show, Spot
waits 17 more minutes before it sends the report. Thus Spot can find a late end.
For all details, refer to [docs/API.md
§5.1](docs/API.md#51-finding-the-actual-start-and-end-detect).

### Wall display

`/wall` (or *Wall display* on the Monitors page) is a full-screen view for a
TV or a computer screen:

- Each enabled monitor has one large tile. The tile shows the name, the value,
  the unit, a 30-minute sparkline, "N ago", and the color of the monitor. The size
  of the value fills the tile.
- Tiles with an alert become red and show a `HIGH` / `LOW` / `STALE` tag. After a
  user acknowledges the alert, the tile is amber. A reading becomes gray after 5
  minutes.
- The page has a large 24-hour clock with Eastern time. The page updates the
  values at intervals of 3 seconds. When a value changes, it flashes in the color
  of the monitor.
- `?location=Walt%20Disney%20Theater` shows only one location, and
  `?category=Audio` shows only one category. The menus in the header do the same.
  You can use the two together. `?ids=1,2` selects monitors. Make a bookmark of the
  URL for each screen.
- Push **F** or click the ⛶ button to start or stop full screen. The mouse cursor
  goes out of view after 3 seconds without movement.
- The page tells the browser to keep the screen on. This operates only through
  HTTPS. If you use plain HTTP, set the sleep timer of the display to off.

### External API (321Theater and other systems)

Other applications connect to Spot through HTTP at `/api/v1`. They must use an API
key. Create the keys on **Setup → API keys**. Spot shows each key one time and
stores only a hash of it.

These applications can do these tasks:

- Get a list of monitors with their newest values.
- Get statistics (which include Leq / L10 / L90), downsampled series and PDF
  reports for all monitors and time ranges.
- Create, update, delete and get shows by their own `external_id`.

Spot can also send the report of each show to a callback URL when the show ends.

**[docs/API.md](docs/API.md) contains all the information for integrators:
endpoints, payloads, errors, the callback format, the retry rules and code
samples.**

### Alerts & notifications

Set thresholds on the **Edit** page of a monitor, in the *Alerts* box:

| Field | Meaning |
|-------|---------|
| Alert above / Alert below | Spot raises a `HIGH` / `LOW` alert when the value goes above or below this number. Empty = off. |
| Averaged over (seconds) | Spot compares the average of the last N seconds with the threshold. 0 or empty = the newest reading. For sound levels, 30–60 s is a good value. |
| Alert when no data for (seconds) | Spot raises a `STALE` alert when it does not receive a reading for this time (min 10). |

The alert engine operates at intervals of `SPOT_ALERT_INTERVAL_SECONDS` (default 15).
After Spot starts, the engine waits approximately 30 s. Thus a restart does not
cause `STALE` alerts for all monitors.

Each time a value goes across a threshold, Spot opens **one** alert. The alert
records the worst value, and closes when the monitor is back in range. Only an
actual reading can close a `HIGH`/`LOW` alert. If there is no data, the `STALE`
alert applies. If you disable a monitor or remove its thresholds, Spot closes
its open alerts.

Spot shows or sends alerts in these locations:

- **Monitors page:** The tile becomes red with a `HIGH` / `LOW` / `STALE` tag. It
  is amber after a user acknowledges the alert.
- **Dashboard:** The page shows a banner above the graph, and dashed threshold
  lines on the graph.
- **Alerts page** (`/alerts`): The page shows the active alerts with
  **Acknowledge**, all monitors that have thresholds, and the last 200 closed
  alerts. The number on the menu badge is the quantity of active alerts that no
  user acknowledged.
- **syslog:** `spot.alerts` records a log line each time an alert is raised
  (WARNING) and each time it clears (INFO).
- **Alert actions:** Spot sends UDP, TCP or HTTP requests when an alert is raised
  and when it clears. Refer to the section below.
- **Webhook:** If `SPOT_ALERT_WEBHOOK_URL` is set, Spot sends this POST request:

```json
{
  "event": "alert.raised",            // or "alert.cleared"
  "alert_id": 12,
  "kind": "high",                     // high | low | stale
  "message": "101.8 dB (10s average) is above the 95 dB limit",
  "monitor": {"id": 1, "name": "Stage Left dB", "unit": "dB", "location": "Walt Disney Theater"},
  "value": 101.79,
  "threshold": 95.0,
  "started_at": "2026-10-24T17:39:24-04:00",
  "cleared_at": null,
  "url": "http://spot.internal:6100/monitors/1/dashboard"
}
```

**Setup → Notifications** shows the webhook setting and has a *Send
test webhook* button.

#### Alert actions (UDP / TCP / HTTP)

To make an alert action, click **Actions → + New action** on the Alerts page. The
action sends a request when an alert is *raised* (its condition becomes true). It
can also send a different request when the alert *clears* (the condition is false
again). Use actions for warning lights, show control, or all devices that listen on
the network.

| Field | Meaning |
|-------|---------|
| Monitor / Alert type | The alerts that start the action. Empty = all monitors / all types (high, low, no data). |
| Protocol | **UDP** (one datagram, and you can use broadcast addresses), **TCP** (connect, send, close) or **HTTP** (`POST`, `PUT` or `GET`). |
| Host / Port | The TCP/UDP destination. |
| URL when raised / cleared | HTTP only. If the clear URL is empty, Spot sends nothing when the alert clears. Spot does not follow redirects. |
| Message when raised / cleared | The TCP/UDP payload, or the HTTP body (not for `GET`). The body is JSON if it starts with `{` or `[`. If not, it is plain text. If the clear message is empty, Spot sends nothing when the alert clears (TCP/UDP). |
| Retries / Seconds between tries | If a send fails, Spot tries again this number of times. A send fails if the HTTP status is not 2xx, the connection is refused or times out, or the host is unknown. Default 2 × 10 s. |

You can use these placeholders in messages and URLs: `{state}` (`raised`/`cleared`),
`{on}` (`1`/`0`), `{monitor}`, `{monitor_id}`, `{location}`, `{unit}`, `{kind}`,
`{alert_id}`, `{value}`, `{threshold}`, `{message}`, `{time}`. In URLs, Spot
percent-encodes them. In TCP/UDP messages, you can also use `\r`, `\n`, `\t`, `\0`,
`\\` and `\xHH`, for example `GO {monitor}\r`.

Spot sends the requests on their own thread. Thus a slow device does not
make alerts slower. The *Last result* column shows the result of the last send:
`HTTP 200`, `sent 12 bytes`, or the failure and the attempt number. Spot records
each send in the log with the logger name `spot.alerts`.

If an alert clears while Spot tries again to send its raise request, Spot stops
those tries. It then sends the clear request. If you set alerts to off
for a monitor, Spot also sends the clear request. **Test raise** / **Test clear**
immediately sends one request with sample values (value 99, limit 95) and shows the
result.

### Live dashboard

`/monitors/<id>/dashboard` shows a graph of the last N seconds. The graph
refreshes automatically.

- **Windows:** 1 m, 5 m, 15 m, 1 h, 3 h, 6 h, 12 h, 24 h, 48 h, 7 d. Spot keeps the
  selection for each monitor and puts it in the URL (`?window=86400`). Thus a link
  opens the same view.
- **Refresh:** *Auto* refreshes at intervals of 1 s for short windows. For windows of
  more than one day, the interval increases to one minute. You can also select a
  constant rate. **Pause** stops the updates of the graph.
- **Stats cards:** The cards show the newest value. For the full window, they
  show min / max (with their times), the average and the sample count. SQL
  calculates these from all readings, also when the graph is downsampled.
- **Downsampling:** If a window contains more than 1,500 readings, the graph shows the
  averages of buckets of equal width. The band between min and max is shaded. A note
  below the sample count gives the width of the buckets.
- **Events** are dashed red markers on the graph. They are also in the list below it.
- **Report this window** opens Reports. This monitor and the range on the screen are
  filled in.

### Query & export

On `/monitors/<id>/query`, you can select a range, see summary statistics, and
export CSV or PDF.

You can also use these URLs directly, for example from cron or scripts:

- `GET /data/monitor/<id>/series?start=...&end=...` — JSON points + events
- `GET /data/monitor/<id>/summary?start=...&end=...` — min/max/avg/count
- `GET /data/monitor/<id>/recent?seconds=30`         — points of the last N seconds (add `&stats=1` for window min/max/avg/count)
- `GET /data/monitor/<id>/latest`                    — only the newest reading (`{ts, value, label}`)
- `GET /data/latest`                                 — newest reading + 1 h sparkline for each monitor (`?ids=1,2` to select monitors, `?spark_minutes=N` to a maximum of 1440)
- `GET /data/monitor/<id>/export.csv?start=...&end=...`
- `GET /data/monitor/<id>/export.pdf?start=...&end=...`
- `GET /data/overlay?ids=1,2,3&start=...&end=...`    — series for many monitors (add `&summary=1` for accurate statistics of each monitor)
- `GET /data/overlay/export.pdf?ids=1,2,3&start=...&end=...` — one PDF report for all the monitors
- `GET /data/overlay/export.csv?ids=1,2,3&start=...&end=...` — one CSV for all the monitors (`timestamp,monitor,unit,value,label`)

Common parameters:

| Parameter | Applies to | Meaning |
|-----------|-----------|---------|
| `start`, `end` | range endpoints | ISO-8601 timestamps (refer to the text below). The default of `end` is the time of the request. |
| `minutes` | range endpoints | Spot uses this if there is no `start`. The range is the last N minutes (default 60). |
| `max_points` | `series`, `recent`, `overlay` | If the range contains more readings than this number (10–10,000), the response contains the averages of buckets of equal width. These points also include `min`/`max`. In the response, `bucket_seconds` gives the width of each bucket (`null` = raw readings). |

These limits apply:

- One request can include a maximum of **366 days**.
- `overlay` accepts a maximum of 50 ids.
- Series responses include a maximum of 500 event markers (the newest ones).
- If a series request without `max_points` is for more than 100,000 raw readings, Spot
  also uses buckets. Thus one request cannot load a year of 1 Hz data into memory.

In CSV files, text columns that start with `=`, `+`, `-`, `@`, tab or carriage return
get a `'` at the start. Thus spreadsheets show them as text and do not use them as
formulas. If a timestamp or an integer has an incorrect format, Spot returns **400**
with a message. Previously, it returned 500.

Spot streams CSV exports directly from the database. Thus a long export uses the same
quantity of memory as a short one. PDF graphs use a maximum of 4,000 bucket averages,
but their statistics always use all readings.

Timestamps in URLs can be ISO-8601 with an offset (`2026-04-28T15:00:00-04:00`) or
with `Z` for UTC (`2026-04-28T19:00:00Z`). The date pickers in the web UI and all
output (storage page, PDF axes, CSV files) use the timezone in `SPOT_TIMEZONE`.
Refer to [Time & timezone](#time--timezone). Spot stores all times as UTC and
changes them only when it shows them.

### Modbus devices

Modbus TCP sensors (for example, temperature and humidity probes, or PLCs) are
passive. They send data only when a system polls them. For this, Spot has a small
**Modbus device** entity, which holds the connection and poll settings. You can link
each monitor to a device with a register address and a data type. In each cycle, one
TCP poll reads the configured register block. Spot then decodes one value for each
linked monitor.

Most Modbus sensors supply more than one value from one device. For example, a
Monigear sensor gives temperature and humidity together. Each value must have its own
unit, retention, dashboard and overlay settings. Thus each value is its own monitor.
The device record is the "connection" that these monitors share.

#### Add a device

Go to the **Modbus** tab, click **New Modbus device**, and fill in these fields:

| Field              | Default | Notes |
|--------------------|---------|-------|
| Host               | —       | The IP or DNS name of the device (port 502 by default). |
| Slave / unit ID    | `0`     | Most basic devices use 0. |
| Poll interval      | `10`    | Seconds between cycles. Minimum 1. |
| Read timeout       | `5`     | Seconds before Spot stops one read operation that gets no response. |
| Word order         | `CDAB`  | The endianness of values in more than one register. Monigear is `CDAB`. Other devices can be `ABCD` / `BADC` / `DCBA`. If the decoded values are incorrect, try a different word order. |
| Register start     | `0`     | The first holding register that Spot reads in each cycle. |
| Register count     | `4`     | The number of 16-bit registers that Spot reads in each cycle (maximum in the Modbus specification: 125). |
| Auto-create temp/humidity | on  | Also creates two monitors: `<name> Temperature` (°F, register `start`, `float32`) and `<name> Humidity` (%, register `start+2`, `float32`). |

For a typical Monigear temperature and humidity sensor, save the form with
**Auto-create** selected. Then no other form is necessary. The two automatic monitors
round to **1 decimal place** by default. Thus the dashboard shows `48.9 %` and not
`48.941001892089844 %`. To add monitors manually, clear the auto-create checkbox. Then add
them from the detail page of the device.

#### Add a Monitor that reads a Modbus value

On the monitor form, set **Listener type** to `MODBUS`. The form then shows these new
fields:

- **Modbus device:** Select a device from the menu. Add and edit devices on the
  Modbus page.
- **Register address:** Type the absolute holding-register address. It must be in the
  `start … start+count-1` window of the device.
- **Data type:** Select `float32` (default), `uint16`, `int16`, `uint32` or `int32`.
  The 32-bit types use two registers, and the word order applies to them. The 16-bit
  types use one register.

The poll interval of the Modbus device controls how frequently Spot gets readings. The
regex, port and token fields of the monitor do not apply. The monitor has its own
unit, retention and dashboard, the same as all other monitors.

#### Cycle behavior

For each enabled device, one daemon thread does this loop:

1. Open a TCP connection to `host:port`.
2. Send one Read Holding Registers (FC3) request for `register_count`
   registers. The first register is `register_start`.
3. Read the response and parse the registers.
4. For each enabled monitor that is linked to this device:
   - calculate the register slice from `address - register_start`,
   - decode it with the `data_type` and the `word_order` of the device,
   - store one reading on that monitor.
5. Disconnect, wait for `poll_interval_seconds`, and start again.

If there is a failure, Spot records it in syslog with the logger name
`spot.modbus`. Failures are a timeout, a refused connection, a Modbus exception,
or data that Spot cannot decode. The cycle continues to the next poll and does not
write readings. The dashboards of the related monitors show a gap.

#### Quick example: a Monigear sensor at `10.201.3.202`

1. Go to Modbus → New Modbus device and set these fields:
   - Name: `MDF Sensor`, Host: `10.201.3.202`,
   - Defaults for all other fields (port 502, slave 0, CDAB, registers 0–3),
   - **Auto-create temp/humidity** selected.
2. Click Save. Spot adds two monitors, `MDF Sensor Temperature` (°F) and
   `MDF Sensor Humidity` (%). Each one has its own dashboard.
3. If the device is enabled, the poller starts immediately. To make sure that the
   wiring is correct, click **Poll now** on the device page. This does one read.

### Tempest weather stations

A [WeatherFlow Tempest](https://tempestwx.com) hub gets readings from its sensors.
It broadcasts each one as JSON through UDP on the local network (port **50222**).
The message formats are in the [Tempest UDP
reference](https://apidocs.tempestwx.com/reference/tempest-udp-broadcast). In
Spot, a **Tempest station** entity is one UDP port that Spot listens on. Monitors
of listener type `TEMPEST` each record one value from those messages.

#### Add a station

Go to **Setup → Tempest weather stations → New Tempest station**:

| Field | Default | Notes |
|-------|---------|-------|
| UDP port | `50222` | The port that the hub broadcasts on. If the hub is on a different VLAN, your router must forward its packets to the Spot server. In that case, type the destination port that the router uses. Each station must have its own port. Spot does not accept the 6101–6199 range or its own web port. |
| Accept only these serial numbers | empty | The serial numbers of devices (`ST-…`, `AR-…`, `SK-…`), hubs (`HB-…`), or the two types, with commas between them. Spot accepts a message if the serial number of its device or its hub is in the list. If the field is empty, Spot accepts all messages on the port. |

Save the station. The station page then shows this information:

- the number of messages,
- the time and the source address of the last message,
- the devices that sent messages,
- a table of **all values that the hub can send, with the newest reading**, in the
  metric units of the hub. The page updates the table at intervals of 5 seconds.

Spot does not store data until you bind a monitor. Thus, use this page to make sure
that the packets get to the server before you continue.

#### Choose what to record

On the station page, click **Add monitor** adjacent to a value. The monitor form opens
with the fields filled in. You can also create a monitor manually:

1. Set the listener type to `TEMPEST`.
2. Select the station and the **sensor value**.
3. Select **Store as**. This is the unit of the stored readings, and it becomes the
   unit of the monitor.

The hub sends metric units. Spot converts the values when it receives them:

| Hub sends | Can be stored as |
|-----------|------------------|
| °C (air temperature, dew point) | °C, °F |
| m/s (wind lull / average / gust, rapid wind) | m/s, mph, km/h, kn |
| mb (station pressure) | mb, hPa, inHg |
| mm (rain in the last minute) | mm, in |
| km (lightning strike distance) | km, mi |

These are the available values for each message:

- **Tempest observation** (`obs_st`, each minute):
  - wind lull / average / gust / direction,
  - station pressure, air temperature, relative humidity,
  - illuminance, UV index, solar radiation,
  - rain in the last minute, precipitation type (0 none, 1 rain, 2 hail, 3 rain and
    hail),
  - lightning strike count and average distance,
  - battery, and a **calculated dew point**.
- **Rapid wind** (`rapid_wind`, at intervals of 3 seconds): wind speed and direction.
- **Lightning strike event** (`evt_strike`): strike distance and energy. Spot stores
  them with the label *Lightning strike*. Thus each one is also an event marker on graphs.
- **Rain start event** (`evt_precip`): an event marker (*Rain started*) without a
  number.
- **AIR** and **SKY observations** (`obs_air`, `obs_sky`): the same types of values
  for the previous two-piece Smart Weather Station.
- **Device status** (each minute): sensor battery voltage, sensor and hub
  radio signal (RSSI), sensor uptime, sensor status flags.
- **Hub status** (at intervals of 10 seconds): hub Wi-Fi signal (RSSI) and uptime.

In all other ways, each of these is a standard monitor. It has its own color, location,
category, rounding, retention, alerts, dashboard, reports and API access. The filled-in
form gives *Weather* as the category. Converted values round to 1 decimal place by
default.

A reading uses the timestamp of the hub if that time is less than 5 minutes
different from the server clock. If not, it uses the time when Spot received the
message. If the hub sends late data, one message can contain more than one
observation. Spot then stores each observation at its own time.

Monitors become stale after 3× their message interval (3 minutes for observations, 30
seconds for hub status). Event monitors do not become stale, because there can be weeks
between strikes or rain.

#### Forwarding from another VLAN

The hub broadcasts only on its own subnet. If the Spot server is on a different subnet,
configure the router to forward the broadcasts to the server as unicast. This is an
example for a MikroTik (hub VLAN interface `vlan-iot`, Spot at `10.201.3.50`):

```
/ip firewall nat add chain=dstnat in-interface=vlan-iot protocol=udp dst-port=50222 \
    action=dst-nat to-addresses=10.201.3.50 to-ports=50222
```

The source address of the forwarded packets is the address of the hub. The station page
shows it below *Last message*. If you have hubs on different VLANs, use a different
`to-ports` for each one to send them to different stations. If more than one device uses
the same port, the serial number identifies the messages of each device.

#### Listener behavior

For each enabled station, one daemon thread binds `0.0.0.0:<port>`. For each datagram,
the thread does these steps:

1. Parse the JSON.
2. Compare the serial number with the serial filter.
3. Decode all values in the message.
4. Update the live table.
5. Store a reading on each bound monitor that has a value in the message.

Spot reads the list of bound monitors from the database at intervals of 10 seconds. It
also reads the list immediately after a change in the UI.

The form does not accept a port that is in use. If a listener cannot bind when Spot
starts, it logs the error (category *Listeners, Modbus, Tempest, QLab, amplifiers & fire panels*).
The station page then shows the listener as *stopped*. Spot logs datagrams that are not
JSON as warnings. Spot counts messages from devices that are not in the list, and
messages of unknown types, as *ignored*. It then discards them.

### QLab and log monitors

**Log monitors.** On the monitor form, select *Records → Log* for an HTTP, TCP or UDP
monitor. The monitor then stores each message as a line of text. It does not find numbers
in the text, and it has no unit. It has no above/below alerts, only *no data for N
seconds*.

If a JSON body has a `message` or `label` field, Spot stores that field. Spot
stores all other messages as sent. If a monitor has data, you cannot change it between
numbers and a log.

A log monitor has a *Log* page in the position of the dashboard of a numeric monitor. The
page shows the newest lines first and adds new lines live. It has these functions:

- a time window (15 min – 30 days) and a search box. The search ignores uppercase and
  lowercase differences, and the page highlights the results.
- for QLab, a button with a count for each event type (GO, Start, Stop, Panic All…).
- a bar graph of the number of lines in each interval. Thus you can easily see the
  difference between a show with many events and a night without a show.
- *Load older lines*, to go back in time, and *Export CSV*, for the window.

On the Monitors page, a log tile shows the newest line and the number of lines in the
last hour. The wall display does not show log monitors.

**QLab.** To record QLab events, do these steps:

1. Add a monitor with listener type **QLab**.
2. Type the address of the QLab Mac and its OSC port (53000).
3. Select the events to record.
4. In QLab, set OSC access to on in *Workspace Settings → Network*.
5. If the workspace has a passcode, type it in Spot.

At intervals of 20 seconds, Spot then does these steps from one UDP socket:

- It sends `/udpReplyPort <port>` first. By default, QLab sends UDP replies and events to
  port 53001 on the computer of the client, not to the port that the client used. This
  message tells QLab to use the port that Spot listens on.
- It sends `/udpKeepAlive true`, because QLab removes UDP clients after 61 s without
  messages.
- It sends `/listen` (or `/listen/<event>` for each selected event). This also subscribes
  again after a person opens QLab or the workspace again.
- If there is a passcode, it sends `/connect <passcode>` after `/udpReplyPort` and before
  the other messages.
- On the first contact, and after a period without messages from QLab, it sends
  `/eventFormat ""`. Thus QLab uses the default message format.

Spot stores each event as one line, for example `GO 24 · intro music (Audio)`,
`Stop 24 · intro music (Audio)` or `Panic All`. QLab also sends each event a second time
as four messages with one argument each. Spot ignores those messages. *Playhead* is off by
default because it sends an event each time a person pushes an arrow key.

The *Workspace ID* field is necessary only when more than one workspace is open. If it is
empty, Spot uses the front workspace. The monitor page shows if QLab answers, the packet
and event counts, the last reply status and the newest events. For example, the status
`denied` tells you that the passcode is incorrect.

Spot receives data on an ephemeral UDP port, as a reply to its own packets (after
`/udpReplyPort`). Thus an inbound firewall rule on the Spot server is not necessary. The
exception is a firewall that blocks replies to the UDP packets that the server sent.

**OSC traffic view.** Below *OSC traffic*, the QLab monitor page shows a live list of all
OSC messages that Spot sends (→) and receives (←). The list gives the time, the peer
address and the arguments, but it does not show the passcode. *Ping QLab* sends `/version`
and `/workspaces`, and QLab always answers these. Packets from an address that is not the
configured QLab host are red and have the word *ignored*. If you do not get answers, look
at the list:

- **Only → rows:** QLab does not answer, or it sends its answers to a different location.
  Do these checks:
  - Make sure that the list has the `/udpReplyPort` row.
  - Make sure that OSC is on in the workspace.
  - Make sure that the port is correct (53000).
  - Make sure that no firewall on the Mac blocks UDP from Spot.

  A good `ping` result shows only that the host is on. It does not show that UDP gets to
  QLab.
- **← `/reply/...` with `"status":"denied"`:** OSC access is on, but the passcode (or the
  permissions without a passcode) does not let Spot connect.
- **Red *ignored* rows:** QLab answers from a different IP address (a second network
  interface). Set the host of the monitor to that address.

**Forwarding to syslog (FetchLog).** Set the destination one time on *Setup →
Logging → Log monitor forwarding* (`host:port`, UDP or TCP, facility). Then select
*Forward to syslog* on each log monitor. Spot sends each new line as RFC 5424
syslog:

```
<142>1 2026-11-29T21:03:04.123456Z WDT_QLab qlab - - - GO 24 · intro music (Audio)
```

The host name is the name of the monitor. You set the app name for each monitor.
The default is `qlab` for QLab monitors and `spot-log` for other monitors. Spot
keeps its own copy for the retention of the monitor (for example, 30 days). The
syslog server keeps the long-term record.

Forwarding does not make the storage of new lines slower. The lines wait in a
queue that has a maximum size. If the syslog server is too slow, Spot discards
lines and shows their number on the Logging page.

### d&b amplifiers

**Amps** shows d&b audiotechnik amplifiers in groups by venue. Spot is
compatible with these models: D90, D80, D40, D25, D20, 40D, 30D, 25D, 10D, 5D
and 5DM. Spot uses their network control interface (AES70/OCA).

#### Add amplifiers

*New amplifier* accepts one IP address. *Bulk import* accepts a list with one
entry on each line:

```
10.20.30.41
10.20.30.42, FOH Left, Walt Disney Theater
10.20.30.50-65
10.20.31.0/24
```

By default, Spot adds only the addresses where a d&b amp replies. If you do not
give a name for an amp, Spot uses the device name that is set on the amp. Spot
must have access to TCP port 50014 on each amp (30013 for D80, D20, 30D and
10D). Spot automatically finds which port is applicable.

#### What Spot records

Each amp has its own monitors. The location of these monitors is the venue of
the amp:

| Monitor | Records |
|---------|---------|
| *amp* `events` | Log: status changes, mute / unmute, clips, channel and device errors, standby, AmpPreset changes, active input of each channel, input fallback / override, name changes, connection lost / connected again, a different unit at the same address |
| *amp* `status` | 0 OK, 1 warning, 2 compromised, 3 fault, 4 offline |
| *amp* `Ch A level` | Highest level (headroom) in each interval |
| *amp* `Ch A clips` | Number of times that the OVL indicator came on in each interval |
| *amp* `Ch A limiting` | 1 while the GR indicator is on |
| *amp* `Ch A mute` | 1 while the channel is muted |
| *amp* `Ch A signal`, `gain` | 1 while the input signal (ISP) indicator is on, and the gain setting (optional) |

The page of the amp also shows the *active input* of each channel. These are the
inputs that are set to on for the channel: `A1`–`A4` analog and `D1`–`D4`
digital (`DT` Dante on the 5D, `M` Milan on the 5DM). An amp can go to a fallback
input or to an override by itself. The amp then reports this for the full amp,
not for each channel. Spot also records this in the log.

The amp interface that Spot uses does not give a voltage reading. Thus, Spot
does not show a voltage. Spot records a clip in the log immediately. If there are
more clips on the same channel, Spot records their total one time each minute.

These monitors operate the same as all other monitors (graphs, reports, alerts).
To get an alert for amps that are offline or have an error, set an alert on the
`status` monitor for values above 1.5. Then standby and other warnings do not
cause an alert.

To keep the home page and the wall display easy to read, Spot shows these
monitors only on the Amps pages. But `/wall?ids=…` can show them. You can open
the reports from the page of the amp.

When sign-in is on, the event log of an amp is as public as the live dashboard
of each monitor (refer to [Sign-in](#sign-in)). The lines in this log contain
addresses.

#### Which amp is where

Spot keeps the IP address, model, amp name and channel names, with the times when
it first and last saw them. Spot also keeps this data after you delete the amp
from Spot.

If Spot finds an amp at a different address or entry, it looks for an amp with the
same name and model. The event log then tells you where Spot last saw that amp. If
an amp with that name is still in use at a different location, the event log does
not tell you this. Thus, give each amp a different name. (The control interface
that Spot uses does not include serial numbers.)

#### Load on the amplifier

Spot uses one TCP connection for each amp, and does not change settings on the
amp. After Spot connects, it subscribes to approximately 80 values and reads each
value one time. It sends one request at a time. After that, the amp pushes
changes, and Spot sends only a heartbeat at intervals of 5 seconds.

If the connection stops, Spot tries to connect again after 5 seconds. The interval
then increases to a maximum of 30 seconds. *Store values every* has an effect only
on the database of Spot, not on the amp.

#### Syslog

Select *Send events to the syslog server* on the amp or in the import. Spot sends
the lines to the server that is set in Setup → Logging & syslog (log forwarding).
The host name is the name of the amp, and the app name is `dbamp`.

#### Uptime Kuma

Kuma shows "down" when an amp is offline, has an error, or has a channel error.
Standby and a modified AmpPreset are only warnings. Kuma continues to show "up"
for them.

| Status of the amp | Kuma |
|-------------------|------|
| OK | up |
| Warning (standby, or a modified AmpPreset if you select its checkbox) | up |
| Compromised (channel error) | down |
| Fault (device error) | down |
| Offline | down |

**One monitor for each venue.** Go to **Amps → Uptime Kuma** (administrators
only). This page shows each venue with its status, its health address and a field
for a push URL. A venue is down when one of its amps is down. The status message
gives the names of the amps, for example `1 of 6 down (FOH Left: offline), 4 of 6 OK, 1 warning (Sub 3:
Amplifier in standby)`.

There are two methods:

- **Kuma polls Spot** (HTTP(s) monitor). Use one of these URLs:
  - `/health/amps?location=Walt%20Disney%20Theater` for a venue
  - `/health/amps` for all amps
  - `http://<spot>:6100/health/amps/<id>` for one amp
  - `/health` for Spot itself.

  200 means "up", and 503 means "down". A venue without enabled amps, or an
  incorrect venue name, gives 404, which is also "down". The URL for one amp gives
  503 if the amp is disabled or if Spot does not have its status.

  Kuma shows only the HTTP code for this type of monitor. The status message is in
  the JSON.

  The JSON contains `"up": true` or
  `"up": false`. Do not use a keyword monitor that looks for `"status": "OK"`.
  The status is `WARNING` when an amp is in standby. Sign-in is not
  necessary, and the responses do not contain addresses. The lists do not include
  disabled amps.
- **Spot pushes to Kuma** (Push monitor). For a venue, paste the push URL on the
  **Amps → Uptime Kuma** page. For one amp, paste it into the *Advanced* settings
  of the amp. Spot sends a request to this URL at intervals of 30 seconds and at
  each status change. Kuma then also shows the status message. Keep the heartbeat
  interval of Kuma at 60 seconds or more.

Kuma sends a notification when a monitor changes between "up" and "down". If a
venue is down and a second amp in that venue goes offline, Kuma does not send
another notification by default. If you must have a notification for each amp, make
one monitor for each amp. Then put these monitors in a Kuma monitor of type
*Group*.

### Fire panels

**Fire** shows Siemens fire panels. Spot does not connect to the panel. It reads the
event history that the monitoring company gives as JSON at a URL.

Spot is a record, not an alarm. It polls one time each hour, so an event can be up
to an hour old before you see it.

#### Add a fire panel

*New fire panel* accepts the full request URL, with its `arguments`. You can also
type the URL and the arguments in the two fields. Spot keeps all the arguments as
they are, but replaces the start date (position 3) and the end date (position 4) in
each request. The URL must operate without a sign-in.

After you save the panel, Spot loads the events of the last 12 months. The service
gives approximately 80 events in each response. Thus, Spot goes back one response
at a time, with 5 seconds between the requests. The page of the panel shows the
progress. If the service does not answer, Spot tries again after 1, 5, 15 and then
60 minutes. If you restart Spot, it continues from the same date.

If the service refuses the same date 5 times, Spot stops there. The page of the panel
then shows the date.

Then Spot polls one time each hour. A restart does not cause an additional poll. If
Spot was off for some time, it also loads the events that it did not receive. *Poll
now* polls immediately.

If one day has more events than the service gives in one response, Spot cannot get
the first events of that day. The page of the panel then shows the date.

#### What Spot records

| Monitor | Records |
|---------|---------|
| *panel* `log` | One line for each event in the event history |
| *panel* `events` | Fire alarm and its restore, dispatch, supervisory, trouble, `TEST MODE` and `NORMAL MODE` |

The two monitors are logs. You can search and export them, and send them to the
syslog server. Spot does not send past data to the syslog server.

The page of the panel also shows each fire alarm (its duration, if the panel was on
test, and if a person set test mode before the restore), each test, and all events.

- Test mode starts with *Placed on test*. It stops at the time that this event gives,
  or when a person clears the test. Tests that overlap are one test.
- If a fire alarm arrives before the restore of the last one (after 2 minutes or more),
  Spot records a new alarm.
- Trouble re-sends and status reports are only in the `log`, if the trouble is known.
- The service gives times without a timezone. Spot reads them as US Eastern time
  (`EVENT_TZ` in `app/firepanel.py`).

#### Names and phone numbers

The event history contains names, phone numbers and email addresses. Spot keeps
them in its database, and shows them only on the page of the panel. When sign-in is
on, only administrators see them there. When sign-in is off, all persons who have
access to Spot see them.

The lines of the two logs do not contain them, because the live dashboard of a log
is public (refer to [Sign-in](#sign-in)).

### Reports

`/reports` contains the graphs for more than one monitor and the PDF / CSV
reports. The old `/overlay` URL redirects to this page.

1. Select monitors in the left panel. The panel shows them in groups by unit. The
   filter box, **All** and **None** help you with long lists.
2. Select a range. Type the range, or click a preset (last hour, 6 h, 24 h, 7 days,
   30 days, today, yesterday, this week). Times are in the local time of the
   browser.
3. Click **Preview**. Spot shows all selected monitors on one graph, with one Y
   axis for each unit. A summary table gives the samples, minimum, maximum,
   average and events.
4. Download the report:
   - **Download PDF** gives a one-page portrait report for persons who are not
     technical. The report contains:
     - One graph panel for each unit on a shared time axis. Dashed lines show the
       event markers.
     - A *Measured values* table (samples, min, max, average, events).
     - A *Calculated sound values* table (Leq, L10, L90), if the report includes
       sound monitors.
     - Short notes. Each column also has a short description.

     The report is always one page. If there are many monitors, the graph becomes
     smaller. If this is not sufficient, the full page becomes smaller.
   - **Download CSV** gives one file for all selected monitors, with a `monitor`
     and a `unit` column.

The URL of the page changes when you use the preview
(`/reports?ids=1,2&start=…&end=…`). Thus, you can bookmark or share a report. The
dashboard, the detail page and the Manage row of each monitor have a **Report**
link. This link opens the page with the data of that monitor.

### Retention & storage

Each monitor has a `Retention (days)` field on its edit form. If this field is
empty, Spot uses the global default `SPOT_DEFAULT_RETENTION_DAYS`. If the global
default is also empty, Spot keeps the readings permanently. The janitor thread
operates at intervals of `SPOT_JANITOR_INTERVAL_SECONDS` (default 3600) and
deletes expired readings. Each time, it writes `purged N rows monitor=…
retention=…d` to syslog.

The monitor detail page also has a **Delete all data** button. This button deletes
all readings of that monitor, but it does not delete the monitor. Spot writes a
warning to syslog with the number of rows that it deleted.

`/storage` shows:

- the total bytes that the `spot` schema uses (all tables + indexes + toast)
- the bytes that the `readings` table uses
- for each monitor, the number of rows, the oldest and newest sample, and an
  *estimated* size.

Spot divides the size of the readings table in proportion to the number of rows to
calculate the estimated size. The error of this estimate is only a small
percentage, unless the labels of a monitor are unusually long.

The "Purge now" button on the detail page of each monitor deletes expired readings
immediately. It is not necessary to wait for the janitor.

---

## Logging & syslog

Each log line goes to **stderr** (the service log, `journalctl -u spot`). If
syslog is enabled, each log line also goes to **syslog**. **Setup → Logging**
(`/setup/logging`) controls the two outputs. Changes have an effect
immediately.

**Status** shows:

- if syslog is connected
- the number of lines sent, the failures and the last error
- if the settings come from `.env` or from the page
- a *Send test message* button.

Spot always shows a failure here and as a banner.

**Syslog settings**

| Setting | Notes |
|---------|-------|
| Send to syslog | On / off. |
| Destination | `/dev/log` (rsyslog / journald on this server) or `host:port`. |
| Transport | UDP or TCP for a remote collector. With TCP, a newline ends each line (rsyslog / syslog-ng use this format). Spot connects again automatically after the collector restarts. If Spot cannot send a line, it always counts that line as failed. |
| App name | The program name on each line, `spot[pid]:` by default. 1–32 letters, digits, `.`, `_`, `-`. The rsyslog `$programname` rules use this name. |
| Facility | `local0`–`local7`, `user`, `daemon`, … |

Lines use the RFC 3164 format: `<PRI>Oct 24 18:54:40 host spot[1234]:
spot.api.access INFO: GET /api/v1/stats?monitors=1 200 18ms 444B key="321Theater"
[src=10.0.0.5]`. The timestamp is in the display timezone of Spot (Eastern). The
severity in `PRI` agrees with the level of the line. If Spot writes a line while
it processes a web or API request, the line ends with `[src=<client IP>]`. Thus,
you can identify the source of UI changes and API calls.

**What to log** sets one level for each category (*Off*, *Error*, *Warning*,
*Info*, *Debug*). Each level includes the levels that are more important. The
defaults come from `SPOT_LOG_LEVEL`.

| Category | Default | Logs |
|----------|---------|------|
| Alerts | info | alert raised (warning) / recovered (info), webhook failures |
| API requests | info | One line for each `/api/v1` call: method, path, status, time, size, API key name, source IP (4xx as warning, 5xx as error). Also each show that the API created / changed / deleted. |
| Security | info | Sign-ins, sign-outs, failed / refused / rate-limited sign-ins, and sign-in not available (refer to [Sign-in](#sign-in)). Pages refused to read-only users or to users who are not administrators. Rejected or disabled API keys, and refused cross-site form posts. Ingest from sources that are not in `SPOT_INGEST_ALLOW`. Settings added to the end of `.env` at startup |
| Data ingest | warning | Payloads with an incorrect format. At *Debug*, also each accepted reading (this gives a very large number of lines). |
| Changes in the web UI | info | monitors, shows, Modbus devices, Tempest stations, amplifiers, fire panels, API keys, acknowledgements and settings that users created / changed / deleted |
| Show reports & webhooks | info | show reports sent to callback URLs, and each time that Spot tries again |
| Listeners, Modbus, Tempest, QLab, amplifiers & fire panels | info | TCP/UDP and Tempest listeners that start / stop / cannot bind. Modbus read and decode errors. Tempest datagrams that are not JSON. Status changes of amplifiers. Fire panel polls with new events or errors |
| Exports | info | CSV and PDF downloads (which monitors, which range) |
| System | info | startup, database schema, retention purges |

*Off* stops all log lines of a category, also in the service log.

**Recent log** shows the last 500 lines at the bottom of the page. Spot keeps these
lines in memory. They come from all categories, and do not change with the syslog
settings. You can filter them by level and category. Use this log to make sure
that Spot records an event. It is not necessary to sign in to the server.

The recent log is empty after a restart.

The categories use the Python loggers `spot.*` (`spot.alerts`,
`spot.api.access`, `spot.api.v1`, `spot.security`, `spot.ingest`,
`spot.api`, `spot.web`, `spot.shows`, `spot.notify`, `spot.listeners`,
`spot.modbus`, `spot.tempest`, `spot.dbamp`, `spot.firepanel`, `spot.data`, `spot.db`, `spot.janitor`).
The category map is in `app/logging_config.py`.

---

## Architecture notes

```
Browser ──► Flask (web UI, /api/ingest, /api/event, /data/...)
                │
                ├── ListenerManager
                │     ├── TCPListener thread (per enabled TCP monitor)
                │     └── UDPListener thread (per enabled UDP monitor)
                │
                ├── ModbusManager
                │     └── ModbusPoller thread (per enabled Modbus device)
                │           ↳ Reads FC3, dispatches to bound Monitors
                │
                ├── TempestManager
                │     └── TempestListener thread (per enabled Tempest station)
                │           ↳ Decodes hub UDP messages, dispatches to bound Monitors
                │
                ├── AmpManager
                │     ├── AmpClient thread (per enabled d&b amplifier)
                │     │     ↳ Subscribes over TCP, stores what the amp pushes
                │     └── KumaPusher thread (optional push URLs)
                │
                ├── FireManager
                │     └── FireClient thread (per enabled fire panel)
                │           ↳ Polls the monitoring company hourly, loads past data
                │
                ├── JanitorThread (single, periodic retention enforcement)
                │
                └── SQLAlchemy (search_path = spot, public)
                              │
                              ▼
                       Postgres (shared DB, isolated schema)
```

- Spot has one process, HTTP with threads, and daemon listener threads. Listener
  buffers have a limit (8 KiB for each line / datagram). If a message is larger,
  Spot records this in the log and discards the message. Each TCP listener accepts
  a maximum of 32 connections at the same time. It closes all connections above
  this limit and records them in the log. When a TCP listener stops, it closes its
  open connections.
- The DB engine uses a small connection pool with `pool_pre_ping`. At shutdown,
  Spot disposes of the engine.
- The server makes the graphs with the matplotlib OO API (no `pyplot` global
  state). Thus, PDF export is safe with gunicorn workers that use threads.
- Operate Spot with **a single gunicorn worker**. This prevents conflicts between
  the listener ports.

---

## Sign-in

`SPOT_AUTH_DB_SCHEMA` sets sign-in to on. The usual value is `shared`, which is
also the default after the 1.17.0 update. The web UI then uses the **same account
as 321Theater and the other family apps** (QSYSRadio, Leash, ...). You control the
accounts in 321Theater. Spot does not change them.

- **Shared sessions.** The `session` cookie contains only a random ID. The session
  is a row in `shared.app_sessions`. It continues for 12 hours, and use of Spot
  extends it.

  If you sign in to a family app on the same host, you are also signed in to Spot.
  A second sign-in is not necessary. **Sign out** deletes the row and signs you
  out of all of these apps. Each sign-in gives a new ID, and Spot does not accept
  an ID that it does not know.
- **Spot makes its own decision.** Spot reads the account again (not more than one
  time in 5 minutes). It does not use permission flags that a different app put in the
  session. With `SPOT_APP_ACCESS_ENFORCE=1`, 321Theater decides (refer to
  [Access from 321Theater](#access-from-321theater)). An account without Spot access gets
  "Your account does not have access to Spot" and stays signed in to the other apps.
- **Location of the tables.** The tables are in the database that Spot uses
  (`SPOT_DB_*`), in the schema `SPOT_AUTH_DB_SCHEMA`. 321Theater makes these
  tables. Spot does not use DDL there. The role of Spot must have these
  permissions:

  ```sql
  GRANT USAGE ON SCHEMA shared TO spot_user;
  GRANT SELECT ON shared.users TO spot_user;
  GRANT SELECT, INSERT, UPDATE, DELETE ON shared.app_sessions TO spot_user;
  ```

  If something is missing, the log gives the GRANT statement that is necessary,
  and sign-in replies with 503. Spot **fails closed**: while the shared tables or
  the database are not available, no person can open the protected pages.
- **How to set sign-in to off.** Set `SPOT_AUTH_DB_SCHEMA=` (empty) in `.env` and
  restart. The UI then operates without a login, the same as before 1.17.0.

| Who | Can |
|-----|-----|
| All persons, no sign-in | Use ingest (`/api/ingest/<token>`, `/api/event/<token>`, TCP / UDP / Modbus / Tempest / QLab listeners), the external API `/api/v1` (API keys), the health checks `/health…` (names and states only) and static files. Open the **signage pages**: wall display `/wall` and monitor live dashboards `/monitors/<id>/dashboard`, and the read-only JSON that they poll (`/data/latest`, `/data/monitor/<id>/recent`, `/latest`, `/log`). Signage players cannot sign in, and thus these pages stay public. All persons who have access to Spot on the network can see live values there. |
| Read-only account (`is_readonly`) | Look at all other pages, graphs, reports and exports. This account cannot make changes (each form post gets 403). |
| User (`is_app_user`) | Also operate Spot. Enable / disable monitors, Modbus devices, Tempest stations, amplifiers and fire panels. Poll now. Acknowledge alerts. Enable / disable / test alert actions. Create / edit / deliver / delete shows. |
| Administrator (`is_app_admin` or role `admin`) | Also use Setup: API keys, Logging & syslog, Units, Storage, webhook test. Create / edit / delete monitors, Modbus devices, Tempest stations, amplifiers, fire panels and alert actions. Load past fire panel data again. See the names in fire panel events. Purge or delete the data of a monitor. Only administrators see *Setup* and *+ New monitor* in the menu. |

The last two rows show the old rule. With `SPOT_APP_ACCESS_ENFORCE=1`, the answer
from 321Theater replaces the text in parentheses.

If an account must change its password, Spot sends the user to 321Theater first.
The limit for sign-in is 15 attempts each minute for each IP. Pages reply with 302
to `/login?next=…`. The JSON for these pages replies with 401 `{"error": "sign in
required"}`. The access list is `app/routes/auth.py` (`PUBLIC_ENDPOINTS`,
`ADMIN_ENDPOINTS`).

**Sign-in events** go to the **Security** log category (`spot.security`). Thus,
they go to syslog with all other lines:

| Line | Level | When |
|------|-------|------|
| `login ok user=<name> ip=<ip>` | info | a user signed in |
| `login failed user=<name> ip=<ip>` | warning | incorrect password or unknown user (the line does not contain the password) |
| `login refused user=<name> ip=<ip> reason=<text>` | warning | correct password, but the account does not have Spot access or must change its password |
| `login rate-limited ip=<ip>` | warning | more than 15 attempts in a minute |
| `logout user=<name> ip=<ip>` | info | a user signed out |
| `access refused user=<name> ip=<ip> <METHOD> <path> reason=<no access / administrators only / read-only account>` | warning | a signed-in user tried to do something without permission |
| `refused cross-site login POST ip=<ip>`, `refused cross-site logout ip=<ip>` | warning | a different site tried to sign a person in or out |
| `sign-in will not work: <GRANT …>` / `sign-in unavailable: <error>` | error | the shared tables are missing / do not have the GRANT, or the database is not available |
| `sign-in on: users and sessions in schema "shared"` | info | startup |
| `added SPOT_AUTH_DB_SCHEMA=shared to <path>/.env …` | warning | startup, Spot added a new setting to the end of `.env` |
| `access_mode mode=<observe / enforce>` | info | startup: who decides on access |
| `access_would_refuse user=<name> uid=<id> reason=<reason>` | warning | `0` only: 321Theater would refuse this user |
| `access_would_lose_admin user=<name> uid=<id> reason=not_app_admin` | warning | `0` only: this user would not be an administrator |
| `access_refused user=<name> uid=<id> reason=<reason>` | warning | `1` only: 321Theater refused this user |
| `access_unavailable …`, `access_not_registered …` | warning (`0`), error (`1`) | 321Theater gave no answer, or Spot could not write to its list of apps. The line shows the GRANT statements that are necessary |

### Access from 321Theater

321Theater 3.110.0 and later has a list of apps. An administrator selects there who
can open each app. Spot puts its name in this list when it starts.
`SPOT_APP_ACCESS_ENFORCE` tells Spot who decides:

| Value | Who decides |
|-------|-------------|
| `0` (default) | The old rule: `is_app_user`, `is_app_admin` or role `admin`. Nothing changes for the users. The log shows who 321Theater would refuse |
| `1` | 321Theater, at sign-in and on each request |

With `1`, a user can open Spot only when all of these conditions are true:

- The account is not locked and does not wait for approval.
- The account has **App User** or **App Admin**.
- The account has access to Spot in 321Theater.

An **App Admin** with access to Spot is an administrator in Spot. **Role `admin` alone
no longer gives access or administrator rights.** These persons must have App Admin
(or App User) and access to Spot. Read-only accounts stay read-only.

Spot keeps an answer for 30 seconds. Thus, a user whose access you remove is out
after 30 seconds or less. The user gets a 403 page and stays signed in to the other
apps. If the database gives no answer, Spot replies with 503.

The role of Spot must also have these permissions:

```sql
GRANT SELECT ON shared.app_access_check TO spot_user;
GRANT SELECT, INSERT, UPDATE ON shared.app_registry TO spot_user;
```

Do these steps in this sequence:

1. Update 321Theater to 3.110.0 or later, and run the two GRANT statements.
2. Update Spot and restart it. Leave `SPOT_APP_ACCESS_ENFORCE=0`.
3. In 321Theater, go to **Settings → Connected Apps**, find Spot and select its users.
4. Look at the log for `access_would_refuse` and `access_would_lose_admin`. Continue
   when these lines show only the correct persons.
5. Set `SPOT_APP_ACCESS_ENFORCE=1` in `.env` and restart Spot.

To go back to the old rule, set the value to `0` and restart.

## Security notes

When sign-in is off (`SPOT_AUTH_DB_SCHEMA` is empty), the web UI of Spot has **no
login**. All persons who have access to the web port can change monitors, alert
actions, Modbus devices and settings. When sign-in is on, refer to
[Sign-in](#sign-in). The signage pages stay public with sign-in on or off.

Operate Spot on a trusted network. Use a firewall to let only the necessary hosts
connect to the web port and the listener ports. With this configuration, Spot gives
protection against these risks from a *browser* or a *network sender*:

- **Cross-site requests** — Spot refuses (403) form posts if `Origin` / `Referer`
  gives the name of a different site. It also refuses form posts that the browser
  marks `Sec-Fetch-Site: cross-site`. Thus, a web page on a different site cannot
  control the browser of an operator.
- **DNS rebinding** — Set `SPOT_ALLOWED_HOSTS` to the names and IPs that persons
  and sensors use for Spot. Requests to all other names get 421. If this setting is
  empty (the default), Spot accepts all names, the same as before.
- **Clickjacking** — The wall display and the monitor dashboards do not send
  `X-Frame-Options: SAMEORIGIN`. All other pages send it. All responses send
  `X-Content-Type-Options: nosniff` and `Referrer-Policy: same-origin`.
- **Outbound requests** (alert webhook, alert actions, show-report callbacks) use
  only `http://` / `https://` and do not follow redirects. Callback URLs must not
  point to link-local / cloud-metadata addresses. `SPOT_CALLBACK_ALLOW` can
  decrease the permitted addresses more.
- **Untrusted input** — Spot applies these limits:
  - The limit for a request body is 2 MiB. The limit for a reading or event label
    is 8 KiB on all input paths.
  - Spot refuses NaN / Infinity values.
  - Tempest and TCP listeners have a limit for the data that they keep for each
    sender.
  - CSV exports prevent the operation of spreadsheet formulas.
  - Spot does a check of the size and the time of Modbus responses.
- **Secrets** — Spot stores API keys as SHA-256 hashes. If `SPOT_SECRET_KEY` is
  empty or a placeholder, Spot makes a new random key each time that it starts, and
  writes a warning to the log. This key only signs flash messages, and only while
  sign-in is off.

Remember these two conditions:

- Spot applies the *value regex* of a monitor to each message that it receives.
  Thus, use only simple patterns. The input limit is 8 KiB for each message.
- All persons with UI access can point alert actions and Modbus devices to all
  hosts. This is intentional.

---

## Development

```bash
.venv/bin/python run.py
```

Spot makes the schema at the first start. To delete all data and start again, use
these commands:

```sql
DROP SCHEMA spot CASCADE;
CREATE SCHEMA spot AUTHORIZATION spot_user;
```

### Front-end layout

- `app/static/spot.js` — shared helpers, available as `window.Spot`:
  - value formats, "N ago" text and quick-range presets
  - a poller that does not overlap and that stops temporarily in hidden tabs
  - the sparkline renderer and the Chart.js event-marker plugin
  - `data-confirm` form confirmation and `data-copy` copy buttons.
- `app/static/style.css` — one dark theme. Colors are CSS variables on `:root`.
  `app/exports.py` contains the same colors for PDFs.
- Static URLs contain `?v=<version>`. Thus, browsers download new CSS/JS after an
  upgrade.

### Code layout notes

- `app/workers.py` — `WorkerRegistry` keeps one thread for each ID. The TCP/UDP
  `ListenerManager`, the `ModbusManager` and the `TempestManager` use it.
- `app/tempest.py` — the Tempest message catalog (`FIELDS`), the decoder and the
  listener. The catalog tells which index of which message is which value, its
  unit and its conversions. To add a new hub message, add a `MessageType` and its
  `Field`s there. The forms and the station page then use them automatically.
- `app/ocp1.py` — the AES70/OCA wire protocol (OCP.1): framing, decoding, and a
  client link that sends one request at a time. It does not have "set" commands.
- `app/dbamp.py` — d&b amplifiers:
  - the model and object number tables, the status rules and the sub monitors
    (`METRICS`)
  - the client thread for each amp
  - the bulk import parser and the Uptime Kuma push.

  To record a different channel value, add an `Obj` and a `Metric`.
- `app/firepanel.py` — fire panels: the event codes (`_BY_ID`), the request and the
  response of the service, `derive()` (what the events mean: alarms, tests, state)
  and the client thread. `sync_lines()` makes the two logs from the stored events.
- `app/db.py` — To add a column to a table, add a line to the end of
  `_ADDED_COLUMNS`. Spot applies it idempotently at each start.
- `app/routes/web.py` — form handlers have the decorator `@_form_view`. They
  validate with `_form_str` / `_form_int` / `_check`, which raise `_FormError`. The
  decorator then shows the message (or a clear message for a duplicate name) and
  sends the user back to the form.
- `app/notify.py` — all outbound HTTP requests go through `_send()`. This function
  uses only http(s), does not follow redirects and does not raise exceptions.
- `app/exports.py` — `_build_report()` makes the layout of the two PDF reports.

### Versioning

The version is in `app/version.py` and increases with each change. `CHANGELOG.md`
records the changes in each version.

---

## License

TBD.

The amplifier object tables and status rules in `app/dbamp.py` are derived
from the d&b audiotechnik Q-SYS plug-in, Copyright (C) 2026 d&b audiotechnik
GmbH & Co. KG. That file contains a copy of its license text. Spot is not a
d&b audiotechnik product and is not endorsed by them.
