import logging
import smtplib

from datetime import timedelta, timezone
from email.message import EmailMessage

from peewee import fn

from app.settings import Config
from app.modules.notification_time import display_zone
from app.services.notifications import personal
from app.modules.db import rotations_repo
from app.modules.db.models import (
    OnCallShiftEmailNotification,
    OnCallShiftMattermostNotification,
    Rotation,
    User,
)
from app.services.calendar_service import build_rotation_calendar
from app.services.rotation_schedule import layer_duration_seconds
from app.modules.common import as_utc_naive, utc_now

logger = logging.getLogger("oncall.shift_notifications")


SHIFT_START = "shift_start"
SHIFT_END = "shift_end"
SHIFT_REMINDER = "shift_reminder"


def _display_name(user):
    return user.display_name or user.username or f"user #{user.id}"


def _team_display_name(event):
    return event.get("team_name") or event.get("team_slug") or "-"


def _format_dt(value, user):
    local = value.replace(tzinfo=timezone.utc).astimezone(display_zone(user))
    return local.strftime("%Y-%m-%d %H:%M:%S %Z")


def _notification_fingerprint(event, event_type):
    """Deduplicate shift notifications by transition point."""
    transition_at = event.get("end") if event_type == SHIFT_END else event.get("start")

    return ":".join(
        [
            event_type,
            str(event.get("rotation_id")),
            str(event.get("user_id")),
            str(transition_at),
        ]
    )


def _mattermost_notification_fingerprint(event, event_type, mattermost_user_id):
    """Deduplicate personal Mattermost shift notifications."""
    return ":".join(
        [
            "mattermost",
            str(mattermost_user_id),
            _notification_fingerprint(event, event_type),
        ]
    )


def _send_plain_email(to_email, subject, body):
    smtp_host = Config.SMTP_HOST
    smtp_port = int(Config.SMTP_PORT)

    if not smtp_host:
        raise RuntimeError("smtp host is missing: set [smtp] host in config")

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = Config.SMTP_FROM
    message["To"] = to_email
    message.set_content(body)

    if getattr(Config, "SMTP_USE_TLS", False):
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as smtp:
            smtp.starttls()
            if Config.SMTP_USER:
                smtp.login(Config.SMTP_USER, Config.SMTP_PASSWORD)
            smtp.send_message(message)
        return

    with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as smtp:
        if Config.SMTP_USER:
            smtp.login(Config.SMTP_USER, Config.SMTP_PASSWORD)
        smtp.send_message(message)


def _build_shift_message(user, event, event_type):
    name = _display_name(user)
    rotation_name = event.get("rotation_name") or f"Rotation #{event.get('rotation_id')}"
    team_name = _team_display_name(event)
    layer_name = event.get("layer_name") or ("Override" if event.get("type") == "override" else "-")
    start_at = as_utc_naive(event["start"])
    end_at = as_utc_naive(event["end"])

    if event_type == SHIFT_START:
        subject = f"[On-call] Your shift has started: {rotation_name}"
        title = "Your on-call shift has started."
    elif event_type == SHIFT_REMINDER:
        subject = f"[On-call] Upcoming shift: {rotation_name}"
        title = "Your on-call shift starts soon."
    else:
        subject = f"[On-call] Your shift has ended: {rotation_name}"
        title = "Your on-call shift has ended."

    lines = [
        f"Hello {name},",
        "",
        title,
        "",
        f"Team: {team_name}",
        f"Rotation: {rotation_name}",
        f"Layer: {layer_name}",
        f"Starts at: {_format_dt(start_at, user)}",
        f"Ends at: {_format_dt(end_at, user)}",
        "",
        "This notification can be disabled in your IncidentRelay profile.",
    ]

    return subject, "\n".join(lines)


def _shift_methods(user, event_type):
    if event_type == SHIFT_END:
        return {"email"} if user.email and user.notify_oncall_shift_end_email else set()
    methods = {
        method for method in personal.MESSENGERS.intersection(user.shift_messengers or ())
        if getattr(user, f"{method}_user_id")
    }
    if not Config.ONCALL_SHIFT_MATTERMOST_ENABLED:
        methods.discard("mattermost")
    if user.email and user.notify_oncall_shift_start_email:
        methods.add("email")
    return methods


def _send_shift(event, user, rotation, event_type, method):
    fingerprint = _notification_fingerprint(event, event_type)
    if method == "mattermost" and event_type == SHIFT_START:
        legacy = _mattermost_notification_fingerprint(event, event_type, user.mattermost_user_id)
        if OnCallShiftMattermostNotification.select().where(
            OnCallShiftMattermostNotification.fingerprint == legacy,
            OnCallShiftMattermostNotification.status == "sent",
        ).exists():
            return False
    if method != "email":
        fingerprint = f"{method}:{fingerprint}"
    model = OnCallShiftEmailNotification
    log, _ = model.get_or_create(
        fingerprint=fingerprint, defaults={
            "user": user, "rotation": rotation, "method": method, "event_type": event_type,
            "slot_start_at": as_utc_naive(event["start"]), "slot_end_at": as_utc_naive(event["end"]),
            "layer_id": event.get("layer_id"), "override_id": event.get("override_id"),
        },
    )
    now = utc_now()
    claimed = model.update(status="processing", updated_at=now).where(
        model.id == log.id, model.status.in_(("pending", "failed"))
        | ((model.status == "processing") & (model.updated_at < now - timedelta(minutes=5))),
    ).execute()
    if not claimed:
        return False
    try:
        subject, body = _build_shift_message(user, event, event_type)
        if method == "email":
            _send_plain_email(user.email, subject, body)
        else:
            personal.send_message(method, user, body)
    except personal.PersonalUnavailable as error:
        status, reason = "skipped", str(error)
    except Exception as error:
        status, reason = "failed", type(error).__name__
        logger.warning("Shift delivery failed: method=%s rotation=%s user=%s error=%s",
                       method, rotation.id, user.id, reason)
    else:
        status, reason = "sent", None
    model.update(status=status, last_error=reason, updated_at=utc_now(),
                 sent_at=utc_now() if status == "sent" else None).where(
        model.id == log.id, model.status == "processing", model.updated_at == now,
    ).execute()
    return status == "sent"


def _shift_calendar_context(rotation, transition_start, transition_end):
    """Build an unclipped context around due shift transitions.

    Calendar events are clipped to their query boundaries. Querying only the
    scheduler lookback corrupts the *opposite* end of a shift (including
    persisted notification log fields). Extend by at least a whole slot on
    either side. Keep the narrow transition window for deciding what is due.

    Long overrides may be wider than the rotation's normal slot, so their
    actual endpoints must also fit in the context.
    """
    layers = rotations_repo.list_rotation_layers(rotation.id, enabled_only=True)
    slot_seconds = max(
        [86400, int(rotation.duration_seconds or 86400)]
        + [layer_duration_seconds(layer) for layer in layers]
    )
    margin = timedelta(seconds=slot_seconds * 2 + 86400)
    start_at = transition_start - margin
    end_at = transition_end + margin

    # An override may span multiple regular shifts. Include its true edges
    # rather than reporting the artificial context boundary as its end.
    for override in rotations_repo.list_rotation_overrides(
        rotation.id, transition_start, transition_end
    ):
        start_at = min(start_at, as_utc_naive(override.starts_at) - timedelta(seconds=1))
        end_at = max(end_at, as_utc_naive(override.ends_at) + timedelta(seconds=1))

    return start_at, end_at


def _shift_transition_events(rotation, window_start, window_end):
    """Return calendar slices with genuine boundaries around the due window."""
    start_at, end_at = _shift_calendar_context(rotation, window_start, window_end)
    return build_rotation_calendar(rotation, start_at, end_at)


def send_due_oncall_shift_notifications(now=None, lookback_seconds=None, *, methods=None):
    """Discover real shift transitions once and dispatch each selected delivery."""
    now = now or utc_now()
    default_window = lookback_seconds if lookback_seconds is not None else Config.ONCALL_SHIFT_EMAIL_LOOKBACK_SECONDS
    mm_window = lookback_seconds if lookback_seconds is not None else Config.ONCALL_SHIFT_MATTERMOST_LOOKBACK_SECONDS
    window_start = now - timedelta(seconds=max(default_window, mm_window))
    max_lead = User.select(fn.MAX(User.shift_reminder_minutes)).where(User.active, ~User.deleted).scalar() or 0
    horizon = now + timedelta(minutes=max_lead)
    rotations = Rotation.select().where(Rotation.enabled, ~Rotation.deleted)
    sent = 0
    for rotation in rotations:
        events = _shift_transition_events(rotation, window_start, horizon + timedelta(seconds=1))
        for event in events:
            start, end = as_utc_naive(event["start"]), as_utc_naive(event["end"])
            if not (window_start < start <= horizon or window_start < end <= now):
                continue
            user = User.get_or_none(User.id == event.get("user_id"), User.active, ~User.deleted)
            if not user:
                continue
            transitions = [(SHIFT_START, start), (SHIFT_END, end)]
            if user.shift_reminder_minutes and start > now:
                transitions.append((SHIFT_REMINDER, start - timedelta(minutes=user.shift_reminder_minutes)))
            for event_type, due in transitions:
                if window_start < due <= now:
                    destinations = _shift_methods(user, event_type)
                    if methods is not None:
                        destinations &= methods
                    for method in sorted(destinations):
                        seconds = mm_window if method == "mattermost" else default_window
                        if due > now - timedelta(seconds=seconds):
                            sent += _send_shift(event, user, rotation, event_type, method)
    return sent


def send_due_oncall_shift_email_notifications(now=None, lookback_seconds=None):
    return send_due_oncall_shift_notifications(now, lookback_seconds, methods={"email"})


def send_due_oncall_shift_mattermost_notifications(now=None, lookback_seconds=None):
    return send_due_oncall_shift_notifications(now, lookback_seconds, methods={"mattermost"})
