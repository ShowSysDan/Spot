from __future__ import annotations

import secrets
from datetime import date, datetime, timezone

from sqlalchemy import (
    BigInteger,
    Column,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Table,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _make_token() -> str:
    return secrets.token_urlsafe(24)


class ModbusDevice(Base):
    __tablename__ = "modbus_devices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False, default=502)
    slave_id: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    poll_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    word_order: Mapped[str] = mapped_column(String(8), nullable=False, default="CDAB")
    register_start: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    register_count: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    monitors: Mapped[list["Monitor"]] = relationship(
        "Monitor", back_populates="modbus_device",
        cascade="all, delete-orphan", passive_deletes=True,
    )


class TempestStation(Base):
    """A WeatherFlow Tempest hub whose UDP broadcasts Spot listens for on
    `port`. Monitors bind to a station and name one decoded sensor field
    (see tempest.py). `serials` optionally limits which devices / hubs are
    accepted, comma-separated."""
    __tablename__ = "tempest_stations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    port: Mapped[int] = mapped_column(Integer, nullable=False, default=50222, unique=True)
    serials: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    monitors: Mapped[list["Monitor"]] = relationship(
        "Monitor", back_populates="tempest_station",
        cascade="all, delete-orphan", passive_deletes=True,
    )


class DbAmp(Base):
    """A d&b audiotechnik amplifier Spot keeps one AES70/OCA connection to
    (see dbamp.py). Its sub monitors (event log, status, per-channel graphs)
    are created with it and share its location."""
    __tablename__ = "dbamps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    # None = try the ports d&b amplifiers use; `found_port` is what answered.
    port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    found_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    location: Mapped[str | None] = mapped_column(String(120), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Named after its address until the amp has told Spot its own name.
    auto_name: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Channel graphs wanted: comma-separated dbamp.METRICS keys.
    metrics: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Channel values are stored at most this often.
    interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # No longer used (standby is always a warning); kept for older databases.
    warn_standby: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    warn_preset: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    kuma_push_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    # What the amp said about itself, and its last known state.
    model: Mapped[str | None] = mapped_column(String(32), nullable=True)
    device_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    guid: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    status_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    monitors: Mapped[list["Monitor"]] = relationship(
        "Monitor", back_populates="dbamp",
        cascade="all, delete-orphan", passive_deletes=True,
    )


class DbAmpIdentity(Base):
    """Which physical amplifier was seen where, and when. Kept when the
    `DbAmp` is deleted, so an amp that turns up in another rack or venue can
    be recognised by its name, model and channel names."""
    __tablename__ = "dbamp_identities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dbamp_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("dbamps.id", ondelete="SET NULL"), nullable=True, index=True)
    amp_name: Mapped[str] = mapped_column(String(80), nullable=False)
    location: Mapped[str | None] = mapped_column(String(120), nullable=True)
    ip: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str | None] = mapped_column(String(32), nullable=True)
    device_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    channel_names: Mapped[str | None] = mapped_column(Text, nullable=True)   # "A Subs, B Tops"
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class FirePanel(Base):
    """A fire alarm panel, read through the event-history service of the
    company that monitors it (see firepanel.py)."""
    __tablename__ = "fire_panels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    location: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # Service URL without its `arguments` parameter, and that parameter decoded.
    # Spot replaces the two dates in it for each request.
    url: Mapped[str] = mapped_column(Text, nullable=False)
    arguments: Mapped[str] = mapped_column(Text, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    retention_days: Mapped[int] = mapped_column(Integer, nullable=False, default=3650)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    # The hourly poll.
    last_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Past data still to load: the next end date to ask for, and the date to
    # stop at. `walk_next` is None when there is nothing left to load.
    walk_next: Mapped[date | None] = mapped_column(Date, nullable=True)
    walk_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    walk_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    walk_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    monitors: Mapped[list["Monitor"]] = relationship(
        "Monitor", back_populates="fire_panel",
        cascade="all, delete-orphan", passive_deletes=True,
    )


class FireEvent(Base):
    """One entry of a fire panel's event history. `raw` is the entry as the
    service sent it: it can hold names, phone numbers and email addresses, so
    only administrators see it. The log lines made from it leave them out."""
    __tablename__ = "fire_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    panel_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("fire_panels.id", ondelete="CASCADE"), nullable=False)
    # The service has no event IDs; this hash stands in for one.
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)      # firepanel.KINDS key
    zone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    place: Mapped[str | None] = mapped_column(Text, nullable=True)     # e.g. "FIRE TROUBLE"
    # Test placements only.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    placed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        UniqueConstraint("panel_id", "key", name="uq_fire_event_key"),
        Index("ix_fire_events_panel_ts", "panel_id", "ts"),
    )


class Monitor(Base):
    __tablename__ = "monitors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit: Mapped[str] = mapped_column(String(32), nullable=False, default="value")
    listener_type: Mapped[str] = mapped_column(String(16), nullable=False, default="http")
    port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    auth_token: Mapped[str] = mapped_column(String(64), nullable=False, default=_make_token, unique=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    value_regex: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    modbus_device_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("modbus_devices.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    modbus_register_address: Mapped[int | None] = mapped_column(Integer, nullable=True)
    modbus_data_type: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # Tempest weather station binding: which station's broadcasts and which
    # decoded field (e.g. "obs_st.air_temperature") this monitor records.
    tempest_station_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("tempest_stations.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    tempest_field: Mapped[str | None] = mapped_column(String(48), nullable=True)

    # d&b amplifier binding: "events" (the amp's log), "status", or a channel
    # value such as "level.A" (see dbamp.py).
    dbamp_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("dbamps.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    dbamp_field: Mapped[str | None] = mapped_column(String(48), nullable=True)

    # Fire panel binding: "log" (every entry) or "events" (fire, trouble,
    # supervisory, test mode and normal mode only).
    fire_panel_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("fire_panels.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    fire_panel_field: Mapped[str | None] = mapped_column(String(16), nullable=True)

    decimal_places: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # "numeric" (a value to chart) or "log" (text lines: every message is
    # stored as a label-only reading and shown as a log, never as a line).
    kind: Mapped[str] = mapped_column(String(8), nullable=False, default="numeric")

    # QLab binding (listener_type "qlab"): Spot asks this QLab for its show
    # control broadcast (OSC /listen over UDP) and records each event.
    qlab_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    qlab_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    qlab_passcode: Mapped[str | None] = mapped_column(String(64), nullable=True)
    qlab_workspace: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Comma-separated event keys (see qlab.EVENTS); None = the defaults.
    qlab_events: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Log monitors only: also send each new line to the log forwarding
    # destination (Setup → Logging), as syslog with this app name.
    syslog_forward: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    syslog_app_name: Mapped[str | None] = mapped_column(String(48), nullable=True)

    # Free-text grouping label (e.g. "Walt Disney Theater"); only used to
    # group tiles in the UI. External systems address monitors by id.
    location: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # Free-text kind of sensor (e.g. "Audio", "Weather", "Room Temps"); an
    # alternative way to group tiles on the Monitors page and wall display.
    category: Mapped[str | None] = mapped_column(String(60), nullable=True)
    # Display colour (#rrggbb) for tiles, charts and reports; None = automatic.
    color: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # Alert thresholds; a None threshold is off. The value compared is the
    # average over the last `alert_window_seconds` (None/0 = latest reading).
    alert_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    alert_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    alert_window_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Raise a "stale" alert when no reading has arrived for this long.
    alert_stale_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)

    readings: Mapped[list["Reading"]] = relationship(
        "Reading", back_populates="monitor", cascade="all, delete-orphan", passive_deletes=True
    )
    modbus_device: Mapped["ModbusDevice | None"] = relationship(
        "ModbusDevice", back_populates="monitors"
    )
    tempest_station: Mapped["TempestStation | None"] = relationship(
        "TempestStation", back_populates="monitors"
    )
    dbamp: Mapped["DbAmp | None"] = relationship("DbAmp", back_populates="monitors")
    fire_panel: Mapped["FirePanel | None"] = relationship("FirePanel", back_populates="monitors")

    __table_args__ = (
        UniqueConstraint("listener_type", "port", name="uq_monitor_listener_port"),
    )


class Reading(Base):
    __tablename__ = "readings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    monitor_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("monitors.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    label: Mapped[str | None] = mapped_column(Text, nullable=True)

    monitor: Mapped["Monitor"] = relationship("Monitor", back_populates="readings")

    __table_args__ = (
        Index("ix_readings_monitor_ts", "monitor_id", "ts"),
    )


class Alert(Base):
    """One alert episode: opened when a monitor crosses a threshold (or goes
    quiet) and closed (`cleared_at`) when it recovers."""
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    monitor_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("monitors.id", ondelete="CASCADE"), nullable=False, index=True,
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # high | low | stale
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    trigger_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Most extreme value seen while open (max for high, min for low).
    peak_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)

    monitor: Mapped["Monitor"] = relationship("Monitor")

    __table_args__ = (
        Index("ix_alerts_open", "monitor_id", "cleared_at"),
    )


class AlertAction(Base):
    """A request Spot sends when an alert is raised (the condition becomes
    true) and, optionally, another when it clears (false again). Sent over
    UDP, TCP or HTTP — e.g. to flip a light or a show-control cue.

    `monitor_id` / `kind` narrow which alerts fire it; None = any.
    Payloads and URLs may contain {placeholders} (see alert_actions.py).
    """
    __tablename__ = "alert_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    monitor_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("monitors.id", ondelete="CASCADE"), nullable=True, index=True)
    kind: Mapped[str | None] = mapped_column(String(16), nullable=True)  # high | low | stale
    protocol: Mapped[str] = mapped_column(String(8), nullable=False, default="http")  # http | tcp | udp
    # TCP/UDP destination.
    host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # HTTP: method plus a URL per state; the payload is the request body.
    http_method: Mapped[str] = mapped_column(String(8), nullable=False, default="POST")
    raise_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    clear_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    raise_payload: Mapped[str | None] = mapped_column(Text, nullable=True)
    clear_payload: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A failed send is tried again this many more times, this far apart.
    retries: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    retry_delay_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    # Outcome of the most recent send (e.g. "raised: HTTP 200").
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    monitor: Mapped["Monitor | None"] = relationship("Monitor")


show_monitors = Table(
    "show_monitors",
    Base.metadata,
    Column("show_id", Integer, ForeignKey("shows.id", ondelete="CASCADE"), primary_key=True),
    Column("monitor_id", Integer, ForeignKey("monitors.id", ondelete="CASCADE"), primary_key=True),
)


class Show(Base):
    """A named time range (a performance, rehearsal, event) and the monitors
    that matter for it. Created in the UI or by an external system such as
    321Theater, which identifies its shows with `external_id`.

    After `ends_at` (plus a short grace period) Spot can POST the show's
    report to `callback_url`.
    """
    __tablename__ = "shows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="ui")  # ui | api
    callback_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Report on the actual start/end found in the sound levels (see detect.py)
    # instead of the scheduled times.
    auto_detect: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    detect_monitor_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("monitors.id", ondelete="SET NULL"), nullable=True)
    detect_window_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    detect_min_step: Mapped[float] = mapped_column(Float, nullable=False, default=6.0)
    # Report delivery bookkeeping (callback after the show ends).
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivery_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    delivery_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow,
                                                 onupdate=_utcnow, nullable=False)

    monitors: Mapped[list["Monitor"]] = relationship(
        "Monitor", secondary=show_monitors, order_by="Monitor.name")


class ApiKey(Base):
    """Credential for the external /api/v1 endpoints. Only a SHA-256 hash of
    the key is stored; the key itself is shown once, when it is created."""
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)



class Setting(Base):
    """Small key/value store for settings changed in the UI (e.g. logging),
    which take precedence over .env. `value` is JSON."""
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow,
                                                 onupdate=_utcnow, nullable=False)
