"""Click-cohort conversion; no inferred attribution from aggregate user sources."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, case, distinct, func

from .config import settings
from .models import BotStartEvent, BotStartTracking, MarketingClick
from .schemas import ConversionMetrics
from .start_events import utc


def coverage(db):
    state = db.get(BotStartTracking, 1)
    configured = bool(settings.marketing_events_token and settings.marketing_bot_id > 0)
    status = "not_configured" if not configured else "waiting"
    if configured and state:
        status = ("stale" if datetime.now(timezone.utc) - utc(state.last_heartbeat_at) > timedelta(minutes=5)
                  else "syncing" if state.pending_events else "ok")
    return {"status": status, "tracking_since": utc(state.tracking_since).isoformat() if state else None,
            "last_sync_at": utc(state.last_heartbeat_at).isoformat() if state else None,
            "pending_events": state.pending_events if state else 0,
            "window_days": settings.marketing_conversion_window_days,
            "timezone": "Europe/Moscow"}


def conversion_metrics(db, q, group_field):
    info = coverage(db)
    since = db.get(BotStartTracking, 1)
    eligible = q.filter(MarketingClick.tracking_token.isnot(None))
    if since:
        eligible = eligible.filter(MarketingClick.clicked_at >= since.tracking_since)
    # The upper bound refers to the click cohort, not the report's end date.
    # A start after the selected period still converts its original click within 7 days.
    event = BotStartEvent
    if db.bind.dialect.name == "sqlite":
        within_window = and_(func.julianday(event.occurred_at) >= func.julianday(MarketingClick.clicked_at) - 5 / 1440,
            func.julianday(event.occurred_at) <= func.julianday(MarketingClick.clicked_at) + settings.marketing_conversion_window_days)
    else:
        within_window = and_(event.occurred_at >= MarketingClick.clicked_at - timedelta(minutes=5),
            event.occurred_at <= MarketingClick.clicked_at + timedelta(days=settings.marketing_conversion_window_days))
    joined = eligible.outerjoin(event, and_(event.click_id == MarketingClick.id,
        event.bot_id == settings.marketing_bot_id, within_window))
    columns = [func.count(distinct(MarketingClick.id)),
        func.count(distinct(case((event.id.isnot(None), MarketingClick.id)))),
        func.count(distinct(event.id)), func.count(distinct(event.visitor_key)),
        func.count(distinct(case((event.is_new_user.is_(True), event.visitor_key))))]

    def metric(values):
        tracked, converted, starts, users, new = values
        if info["status"] != "ok":
            return ConversionMetrics(tracked_clicks=tracked)
        return ConversionMetrics(tracked_clicks=tracked, converted_clicks=converted,
            starts=starts, unique_users=users, new_users=new, returning_users=users-new,
            conversion_percent=round(100 * converted / tracked, 2) if tracked else None)

    grouped = joined.with_entities(group_field, *columns).group_by(group_field).all()
    result = {(row[0] or "—"): metric(row[1:]) for row in grouped}
    # Compute distinct visitors across the entire selection, never sum row uniques.
    total = metric(joined.with_entities(*columns).one())
    info["unlinked_starts_all_sources"] = (db.query(func.count(BotStartEvent.id)).filter(
        BotStartEvent.bot_id == settings.marketing_bot_id, BotStartEvent.click_id.is_(None),
        BotStartEvent.occurred_at >= since.tracking_since).scalar()
        if since and info["status"] == "ok" else None)
    return result, total, info
