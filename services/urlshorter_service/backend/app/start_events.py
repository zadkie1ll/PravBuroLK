"""Authenticated, idempotent ingestion of bot starts. Public metadata has no identities."""
import hmac
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from .bot_links import bot_link_metadata
from .config import settings
from .db import get_db
from .models import BotStartEvent, BotStartTracking, MarketingClick, MarketingLink

router = APIRouter(tags=["bot-start-analytics"])


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def authorize_events(authorization: str = Header(default="")):
    secret = settings.marketing_events_token
    if not secret or settings.marketing_bot_id <= 0:
        raise HTTPException(503, "Учёт запусков бота не настроен")
    if not hmac.compare_digest(authorization.encode(), ("Bearer " + secret).encode()):
        raise HTTPException(401, "Недоступно")


class StartEventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    bot_id: int = Field(gt=0)
    visitor_key: UUID
    occurred_at: datetime
    raw_payload: str = Field(max_length=4096)
    attribution: dict[str, str | None] = Field(default_factory=dict, max_length=10)
    is_new_user: bool

    @field_validator("occurred_at")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("Timezone required")
        return value.astimezone(timezone.utc)


class StartBatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bot_id: int = Field(gt=0)
    tracking_since: datetime
    sent_at: datetime
    pending_events: int = Field(default=0, ge=0)
    events: list[StartEventInput] = Field(max_length=100)

    @field_validator("tracking_since", "sent_at")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("Timezone required")
        return value.astimezone(timezone.utc)


@router.post("/go/bot-events", dependencies=[Depends(authorize_events)])
def receive_starts(body: StartBatchInput, db: Session = Depends(get_db)):
    try:
        return _receive_starts(body, db)
    except Exception:
        db.rollback()
        raise


def _receive_starts(body, db):
    now = datetime.now(timezone.utc)
    if body.bot_id != settings.marketing_bot_id:
        raise HTTPException(422, "Неверный бот")
    if body.sent_at > now + timedelta(minutes=5) or body.tracking_since > body.sent_at:
        raise HTTPException(422, "Некорректное время событий")
    state = db.query(BotStartTracking).filter_by(id=1).with_for_update().first()
    if state is None:
        state = BotStartTracking(id=1, tracking_since=body.tracking_since, last_heartbeat_at=now, pending_events=0)
        db.add(state)
    elif utc(state.tracking_since) != body.tracking_since:
        # Replacing/restoring the bot DB must not silently rewrite the analytics coverage.
        raise HTTPException(409, "Изменилась дата начала учёта. Нужна проверка базы бота.")
    acknowledged = []
    for event in body.events:
        if event.bot_id != settings.marketing_bot_id or event.occurred_at > now + timedelta(minutes=5):
            raise HTTPException(422, "Неверный бот или время события")
        existing = db.get(BotStartEvent, str(event.id))
        if existing:
            if (existing.bot_id != event.bot_id or existing.visitor_key != str(event.visitor_key)
                    or utc(existing.occurred_at) != event.occurred_at or existing.raw_payload != event.raw_payload
                    or existing.is_new_user != event.is_new_user or existing.attribution != event.attribution):
                raise HTTPException(409, "Событие с таким ID уже содержит другие данные")
            acknowledged.append(str(event.id))
            continue
        click = None
        if re.fullmatch(r"click_[a-f0-9]{32}(?:_[a-z]+)?", event.raw_payload):
            click = db.query(MarketingClick).filter_by(tracking_token=event.raw_payload[6:38]).first()
        if click and utc(click.clicked_at) > event.occurred_at + timedelta(minutes=5):
            raise HTTPException(422, "Запуск раньше перехода")
        db.add(BotStartEvent(id=str(event.id), bot_id=event.bot_id, visitor_key=str(event.visitor_key),
            occurred_at=event.occurred_at, received_at=now, raw_payload=event.raw_payload,
            attribution=event.attribution, is_new_user=event.is_new_user, click_id=click.id if click else None))
        db.flush()
        acknowledged.append(str(event.id))
    state.last_heartbeat_at = now
    state.pending_events = max(0, body.pending_events - len(body.events))
    db.commit()
    return {"accepted_ids": acknowledged}


@router.get("/go/bot-metadata/click/{token}")
def click_metadata(token: str, db: Session = Depends(get_db)):
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise HTTPException(404, "Ссылка не найдена")
    click = db.query(MarketingClick).filter_by(tracking_token=token).first()
    if click is None:
        raise HTTPException(404, "Ссылка не найдена")
    link = db.get(MarketingLink, click.link_id)
    if link is None or link.link_type != "bot":
        raise HTTPException(404, "Ссылка не найдена")
    return {**bot_link_metadata(link), "click_token": token}
