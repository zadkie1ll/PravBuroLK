from __future__ import annotations

import csv
import io
import re
import secrets
import string
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import case, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..bot_links import BOT_BASE_URL, BOT_BLOCK_TITLES, PUBLIC_BOT_BLOCK_KEYS, bot_link_metadata, bot_start_parameter
from ..auth import require_staff
from ..config import settings
from ..conversion import conversion_metrics, coverage
from ..db import get_db
from ..models import BOT_PREVIEW_USER_AGENTS, BotBlock, MarketingClick, MarketingLink, UtmMedium, UtmSource
from ..schemas import (
    AddDictionaryValuePayload,
    CreateMarketingLinkPayload,
    CreateMarketingLinkResponse,
    DictionariesResponse,
    BotBlockItem,
    DictionaryItem,
    KnownValuesResponse,
    MarketingLinkListItem,
    MarketingLinkOut,
    MarketingLinksResponse,
    ConversionMetrics,
    MarketingStatsResponse,
    MarketingStatsRow,
    MutationResponse,
)

router = APIRouter(prefix="/api/marketing", tags=["marketing"], dependencies=[Depends(require_staff)])
redirect_router = APIRouter(tags=["marketing-redirect"])

SOURCE_ALPHABET = string.ascii_lowercase + string.digits
UTM_FREE_TEXT_RE = re.compile(r"^[a-z0-9-]+$")

GROUP_BY_FIELDS = {
    "full_link": None,
    "utm_source": UtmSource.code,
    "utm_medium": UtmMedium.code,
    "utm_campaign": MarketingLink.utm_campaign,
    "utm_content": MarketingLink.utm_content,
    "utm_term": MarketingLink.utm_term,
    "link_type": MarketingLink.link_type,
    "destination": MarketingLink.destination,
    "bot_block": BotBlock.key,
}


def _validate_free_text(value: str, field: str):
    if value and not UTM_FREE_TEXT_RE.match(value):
        raise HTTPException(status_code=400, detail=f"{field}: разрешены только латиница, цифры и дефис.")


def _generate_unique_source(db: Session) -> str:
    while True:
        code = "".join(secrets.choice(SOURCE_ALPHABET) for _ in range(7))
        if not db.query(MarketingLink).filter(MarketingLink.source == code).first():
            return code


def _build_destination_with_utm(link: MarketingLink) -> str:
    if link.link_type == "bot":
        return f"{BOT_BASE_URL}?start={bot_start_parameter(link)}"

    params = {}
    if link.link_type == "site":
        params["utm_source"] = link.utm_source.code
        params["utm_medium"] = link.utm_medium.code
    params["utm_campaign"] = link.utm_campaign
    if link.utm_content:
        params["utm_content"] = link.utm_content
    if link.utm_term:
        params["utm_term"] = link.utm_term

    separator = "&" if "?" in link.destination else "?"
    return f"{link.destination}{separator}{urlencode(params)}"


def _public_link(link: MarketingLink) -> str:
    base = settings.public_redirect_base_url.rstrip("/")
    return f"{base}/go?source={link.source}"


def _link_out(link: MarketingLink) -> MarketingLinkOut:
    return MarketingLinkOut(
        id=link.id,
        source=link.source,
        link_type=link.link_type,
        destination=link.destination,
        redirect_url=_build_destination_with_utm(link),
        utm_source=link.utm_source.code,
        utm_medium=link.utm_medium.code,
        utm_campaign=link.utm_campaign,
        utm_content=link.utm_content,
        utm_term=link.utm_term,
        bot_block=link.bot_block.key if link.bot_block else None,
        public_link=_public_link(link),
    )


@router.get("/dictionaries", response_model=DictionariesResponse)
def get_dictionaries(all_values: bool = False, db: Session = Depends(get_db)):
    src_q = db.query(UtmSource)
    med_q = db.query(UtmMedium)
    if not all_values:
        src_q = src_q.filter(UtmSource.is_active.is_(True))
        med_q = med_q.filter(UtmMedium.is_active.is_(True))

    blocks = db.query(BotBlock).filter(
        BotBlock.key.in_(PUBLIC_BOT_BLOCK_KEYS), BotBlock.is_active.is_(True)
    ).all()
    blocks.sort(key=lambda block: list(BOT_BLOCK_TITLES).index(block.key))
    return DictionariesResponse(
        bot_blocks=[
            BotBlockItem(id=block.id, key=block.key, title=BOT_BLOCK_TITLES[block.key], is_active=block.is_active)
            for block in blocks
        ],
        utm_sources=[DictionaryItem(id=s.id, code=s.code, is_active=s.is_active) for s in src_q.order_by(UtmSource.code)],
        utm_mediums=[DictionaryItem(id=m.id, code=m.code, is_active=m.is_active) for m in med_q.order_by(UtmMedium.code)],
    )


@router.post("/dictionaries/utm-sources", response_model=DictionaryItem)
def add_utm_source(payload: AddDictionaryValuePayload, db: Session = Depends(get_db)):
    code = payload.code.strip().lower()
    _validate_free_text(code, "code")
    if not code:
        raise HTTPException(status_code=400, detail="Пустое значение.")
    existing = db.query(UtmSource).filter(UtmSource.code == code).first()
    if existing:
        return DictionaryItem(id=existing.id, code=existing.code, is_active=existing.is_active)
    obj = UtmSource(code=code)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return DictionaryItem(id=obj.id, code=obj.code, is_active=obj.is_active)


@router.patch("/dictionaries/utm-sources/{item_id}/toggle", response_model=DictionaryItem)
def toggle_utm_source(item_id: int, db: Session = Depends(get_db)):
    obj = db.query(UtmSource).filter(UtmSource.id == item_id).first()
    if not obj:
        raise HTTPException(status_code=404, detail="Не найдено.")
    obj.is_active = not obj.is_active
    db.commit()
    return DictionaryItem(id=obj.id, code=obj.code, is_active=obj.is_active)


@router.post("/dictionaries/utm-mediums", response_model=DictionaryItem)
def add_utm_medium(payload: AddDictionaryValuePayload, db: Session = Depends(get_db)):
    code = payload.code.strip().lower()
    _validate_free_text(code, "code")
    if not code:
        raise HTTPException(status_code=400, detail="Пустое значение.")
    existing = db.query(UtmMedium).filter(UtmMedium.code == code).first()
    if existing:
        return DictionaryItem(id=existing.id, code=existing.code, is_active=existing.is_active)
    obj = UtmMedium(code=code)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return DictionaryItem(id=obj.id, code=obj.code, is_active=obj.is_active)


@router.patch("/dictionaries/utm-mediums/{item_id}/toggle", response_model=DictionaryItem)
def toggle_utm_medium(item_id: int, db: Session = Depends(get_db)):
    obj = db.query(UtmMedium).filter(UtmMedium.id == item_id).first()
    if not obj:
        raise HTTPException(status_code=404, detail="Не найдено.")
    obj.is_active = not obj.is_active
    db.commit()
    return DictionaryItem(id=obj.id, code=obj.code, is_active=obj.is_active)


@router.get("/known-values", response_model=KnownValuesResponse)
def known_values(db: Session = Depends(get_db)):
    def distinct(col):
        return [row[0] for row in db.query(col).filter(col != "").distinct().all()]

    return KnownValuesResponse(
        campaigns=distinct(MarketingLink.utm_campaign),
        contents=distinct(MarketingLink.utm_content),
        terms=distinct(MarketingLink.utm_term),
    )


LINKS_SORT_FIELDS = {
    "created_at": MarketingLink.created_at,
    "clicks": "clicks",
    "utm_campaign": MarketingLink.utm_campaign,
}


@router.get("/links", response_model=MarketingLinksResponse)
def list_links(
    db: Session = Depends(get_db),
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=200),
    sort_by: str = Query("created_at"),
    sort_dir: str = Query("desc"),
    created_from: date | None = None,
    created_to: date | None = None,
    clicks_min: int | None = Query(None, ge=0),
    clicks_max: int | None = Query(None, ge=0),
    utm_campaign: str | None = None,
):
    if sort_by not in LINKS_SORT_FIELDS:
        raise HTTPException(status_code=400, detail="Некорректное поле сортировки.")
    if sort_dir not in ("asc", "desc"):
        raise HTTPException(status_code=400, detail="Некорректное направление сортировки.")

    clicks_count = func.count(MarketingClick.id).filter(MarketingClick.is_bot_preview.is_(False))
    sort_column = clicks_count if sort_by == "clicks" else LINKS_SORT_FIELDS[sort_by]
    order = sort_column.asc() if sort_dir == "asc" else sort_column.desc()

    q = db.query(MarketingLink, clicks_count.label("clicks")).outerjoin(
        MarketingClick, MarketingClick.link_id == MarketingLink.id
    )
    if utm_campaign is not None:
        q = q.filter(MarketingLink.utm_campaign == utm_campaign)
    if created_from:
        q = q.filter(func.date(MarketingLink.created_at) >= created_from)
    if created_to:
        q = q.filter(func.date(MarketingLink.created_at) <= created_to)
    q = q.group_by(MarketingLink.id)
    if clicks_min is not None:
        q = q.having(clicks_count >= clicks_min)
    if clicks_max is not None:
        q = q.having(clicks_count <= clicks_max)
    q = q.order_by(order, MarketingLink.id.desc())

    total_items = q.count()
    total_pages = max(1, (total_items + page_size - 1) // page_size)
    page = min(page, total_pages)
    rows = q.offset((page - 1) * page_size).limit(page_size).all()

    items = [
        MarketingLinkListItem(**_link_out(link).model_dump(), clicks=clicks, created_at=link.created_at)
        for link, clicks in rows
    ]
    return MarketingLinksResponse(items=items, page=page, total_pages=total_pages, total_items=total_items)


@router.delete("/links/{link_id}", response_model=MutationResponse)
def delete_link(link_id: int, db: Session = Depends(get_db)):
    link = db.query(MarketingLink).filter(MarketingLink.id == link_id).first()
    if not link:
        raise HTTPException(status_code=404, detail="Ссылка не найдена.")
    db.delete(link)
    db.commit()
    return MutationResponse(success=True, message="Ссылка удалена.")


@router.post("/links", response_model=CreateMarketingLinkResponse)
def create_link(payload: CreateMarketingLinkPayload, db: Session = Depends(get_db)):
    if payload.link_type not in ("site", "bot", "other"):
        raise HTTPException(status_code=400, detail="Некорректный тип назначения.")

    utm_source = db.query(UtmSource).filter(UtmSource.id == payload.utm_source_id, UtmSource.is_active.is_(True)).first()
    utm_medium = db.query(UtmMedium).filter(UtmMedium.id == payload.utm_medium_id, UtmMedium.is_active.is_(True)).first()
    if not utm_source:
        raise HTTPException(status_code=400, detail="Выберите источник (utm_source).")
    if not utm_medium:
        raise HTTPException(status_code=400, detail="Выберите тип трафика (utm_medium).")

    utm_campaign = payload.utm_campaign.strip().lower()
    utm_content = payload.utm_content.strip().lower()
    utm_term = payload.utm_term.strip().lower()
    if not utm_campaign:
        raise HTTPException(status_code=400, detail="Заполните utm_campaign.")
    for field, value in (("utm_campaign", utm_campaign), ("utm_content", utm_content), ("utm_term", utm_term)):
        _validate_free_text(value, field)

    bot_block = None
    if payload.bot_block_id is not None:
        if payload.link_type != "bot":
            raise HTTPException(status_code=400, detail="Блок можно выбрать только для Telegram-бота.")
        bot_block = db.query(BotBlock).filter(
            BotBlock.id == payload.bot_block_id,
            BotBlock.key.in_(BOT_BLOCK_TITLES),
            BotBlock.is_active.is_(True),
        ).first()
        if bot_block is None:
            raise HTTPException(status_code=400, detail="Выберите действующий блок нового бота.")
    bot_block_id = bot_block.id if bot_block else None

    destination = (payload.destination or "").strip()
    if payload.link_type == "bot":
        destination = f"{BOT_BASE_URL}?start={bot_block.key}" if bot_block else BOT_BASE_URL
    elif not destination:
        raise HTTPException(status_code=400, detail="Укажите целевую ссылку.")

    existing = (
        db.query(MarketingLink)
        .filter(
            MarketingLink.link_type == payload.link_type,
            MarketingLink.destination == destination,
            MarketingLink.utm_source_id == utm_source.id,
            MarketingLink.utm_medium_id == utm_medium.id,
            MarketingLink.utm_campaign == utm_campaign,
            MarketingLink.utm_content == utm_content,
            MarketingLink.utm_term == utm_term,
            MarketingLink.bot_block_id == bot_block_id,
        )
        .first()
    )
    if existing:
        return CreateMarketingLinkResponse(link=_link_out(existing), is_existing=True)

    link = MarketingLink(
        source=_generate_unique_source(db),
        link_type=payload.link_type,
        destination=destination,
        bot_block=bot_block,
        utm_source=utm_source,
        utm_medium=utm_medium,
        utm_campaign=utm_campaign,
        utm_content=utm_content,
        utm_term=utm_term,
    )
    if bot_block:
        try:
            bot_start_parameter(link, require_readable=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.add(link)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = (
            db.query(MarketingLink)
            .filter(
                MarketingLink.link_type == payload.link_type,
                MarketingLink.destination == destination,
                MarketingLink.utm_source_id == utm_source.id,
                MarketingLink.utm_medium_id == utm_medium.id,
                MarketingLink.utm_campaign == utm_campaign,
                MarketingLink.utm_content == utm_content,
                MarketingLink.utm_term == utm_term,
                MarketingLink.bot_block_id == bot_block_id,
            )
            .first()
        )
        if existing:
            return CreateMarketingLinkResponse(link=_link_out(existing), is_existing=True)
        raise
    db.refresh(link)
    return CreateMarketingLinkResponse(link=_link_out(link), is_existing=False)


def _build_stats_query(
    db: Session,
    click_from: date | None,
    click_to: date | None,
    created_from: date | None,
    created_to: date | None,
    utm_source: str | None,
    utm_medium: str | None,
    utm_campaign: str | None,
    utm_content: str | None,
    utm_term: str | None,
    link_type: str | None,
    destination: str | None,
):
    q = (
        db.query(MarketingClick)
        .join(MarketingLink, MarketingClick.link_id == MarketingLink.id)
        .join(UtmSource, MarketingLink.utm_source_id == UtmSource.id)
        .join(UtmMedium, MarketingLink.utm_medium_id == UtmMedium.id)
        .outerjoin(BotBlock, MarketingLink.bot_block_id == BotBlock.id)
        .filter(MarketingClick.is_bot_preview.is_(False))
    )
    for lower, upper in ((click_from, click_to), (created_from, created_to)):
        if lower and upper and lower > upper:
            raise HTTPException(400, "Дата начала позже даты окончания")
    moscow = ZoneInfo("Europe/Moscow")
    for column, lower, upper in ((MarketingClick.clicked_at, click_from, click_to),
                                 (MarketingLink.created_at, created_from, created_to)):
        if lower:
            q = q.filter(column >= datetime.combine(lower, time.min, moscow).astimezone(timezone.utc))
        if upper:
            q = q.filter(column < datetime.combine(upper + timedelta(days=1), time.min, moscow).astimezone(timezone.utc))
    if utm_source:
        q = q.filter(UtmSource.code == utm_source)
    if utm_medium:
        q = q.filter(UtmMedium.code == utm_medium)
    if utm_campaign:
        q = q.filter(MarketingLink.utm_campaign == utm_campaign)
    if utm_content:
        q = q.filter(MarketingLink.utm_content == utm_content)
    if utm_term:
        q = q.filter(MarketingLink.utm_term == utm_term)
    if link_type:
        q = q.filter(MarketingLink.link_type == link_type)
    if destination:
        q = q.filter(MarketingLink.destination.ilike(f"%{destination}%"))
    return q


def _grouped_rows(db: Session, q, group_by: str):
    if group_by == "full_link":
        ids = q.with_entities(MarketingClick.link_id).distinct().all()
        links = db.query(MarketingLink).filter(MarketingLink.id.in_([r[0] for r in ids])).all() if ids else []
        mapping = {link.id: _build_destination_with_utm(link) for link in links}
        field = case(mapping, value=MarketingClick.link_id, else_="—") if mapping else MarketingLink.destination
    else:
        field = GROUP_BY_FIELDS[group_by]
    counts = q.with_entities(field, func.count(MarketingClick.id)).group_by(field).all()
    metrics, totals, info = conversion_metrics(db, q, field)
    rows = [MarketingStatsRow(group_value=value or "—", clicks=count,
                **metrics.get(value or "—", ConversionMetrics()).model_dump()) for value, count in counts]
    rows.sort(key=lambda row: (-row.clicks, row.group_value))
    return rows, totals, info


@router.get("/stats", response_model=MarketingStatsResponse)
def marketing_stats(
    db: Session = Depends(get_db),
    group_by: str = "full_link",
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=200),
    click_from: date | None = None,
    click_to: date | None = None,
    created_from: date | None = None,
    created_to: date | None = None,
    utm_source: str | None = None,
    utm_medium: str | None = None,
    utm_campaign: str | None = None,
    utm_content: str | None = None,
    utm_term: str | None = None,
    link_type: str | None = None,
    destination: str | None = None,
):
    if group_by not in GROUP_BY_FIELDS:
        raise HTTPException(status_code=400, detail="Некорректная группировка.")

    q = _build_stats_query(
        db, click_from, click_to, created_from, created_to,
        utm_source, utm_medium, utm_campaign, utm_content, utm_term, link_type, destination,
    )
    rows, totals, info = _grouped_rows(db, q, group_by)
    total_clicks = sum(r.clicks for r in rows)
    total_rows = len(rows)
    total_pages = max(1, (total_rows + page_size - 1) // page_size)
    page = min(page, total_pages)
    start = (page - 1) * page_size
    page_rows = rows[start : start + page_size]

    return MarketingStatsResponse(
        rows=page_rows, total_clicks=total_clicks, page=page, total_pages=total_pages, total_rows=total_rows,
        totals=totals, conversion=info
    )


@router.get("/stats/export.csv")
def export_stats_csv(
    db: Session = Depends(get_db),
    group_by: str = "full_link",
    click_from: date | None = None,
    click_to: date | None = None,
    created_from: date | None = None,
    created_to: date | None = None,
    utm_source: str | None = None,
    utm_medium: str | None = None,
    utm_campaign: str | None = None,
    utm_content: str | None = None,
    utm_term: str | None = None,
    link_type: str | None = None,
    destination: str | None = None,
):
    if group_by not in GROUP_BY_FIELDS:
        raise HTTPException(status_code=400, detail="Некорректная группировка.")

    q = _build_stats_query(
        db, click_from, click_to, created_from, created_to,
        utm_source, utm_medium, utm_campaign, utm_content, utm_term, link_type, destination,
    )
    rows, totals, info = _grouped_rows(db, q, group_by)

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([group_by, "clicks", "tracked_clicks", "converted_clicks", "starts", "unique_users", "new_users", "returning_users", "conversion_percent", "tracking_status"])
    for row in rows:
        writer.writerow([row.group_value, row.clicks, row.tracked_clicks, row.converted_clicks, row.starts, row.unique_users, row.new_users, row.returning_users, row.conversion_percent, info["status"]])
    buffer.seek(0)

    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=marketing_stats.csv"},
    )


CLICK_DEDUP_WINDOW = timedelta(seconds=3)


@redirect_router.get("/go/bot-metadata/{link_id}")
def get_bot_link_metadata(link_id: int, db: Session = Depends(get_db)):
    link = db.query(MarketingLink).filter(MarketingLink.id == link_id, MarketingLink.link_type == "bot").first()
    if not link:
        raise HTTPException(status_code=404, detail="Ссылка на бота не найдена")
    return bot_link_metadata(link)


@redirect_router.get("/go")
def marketing_link_redirect(request: Request, source: str | None = None, db: Session = Depends(get_db)):
    if not source:
        raise HTTPException(status_code=400, detail="source is required")

    link = db.query(MarketingLink).filter(MarketingLink.source == source).with_for_update().first()
    if not link:
        raise HTTPException(status_code=404, detail="Ссылка не найдена")

    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent", "") or ""
    is_bot_preview = any(bot_ua.lower() in user_agent.lower() for bot_ua in BOT_PREVIEW_USER_AGENTS)

    previous_click = (
        db.query(MarketingClick)
        .filter(
            MarketingClick.link_id == link.id,
            MarketingClick.ip_address == ip_address,
            MarketingClick.user_agent == user_agent,
            MarketingClick.clicked_at >= datetime.now(timezone.utc) - CLICK_DEDUP_WINDOW,
        )
        .first()
    )
    click = previous_click
    if click is None:
        click = MarketingClick(
            link_id=link.id,
            ip_address=ip_address,
            user_agent=user_agent,
            is_bot_preview=is_bot_preview,
            tracking_token=(secrets.token_hex(16) if link.link_type == "bot"
                            and coverage(db)["status"] in ("ok", "syncing") else None),
        )
        db.add(click)
        db.commit()

    block_suffix = f"_{link.bot_block.key}" if link.bot_block and link.bot_block.key in BOT_BLOCK_TITLES else ""
    destination = (f"{BOT_BASE_URL}?start=click_{click.tracking_token}{block_suffix}" if click.tracking_token
                   else _build_destination_with_utm(link))
    response = RedirectResponse(destination, status_code=302)
    response.headers["Cache-Control"] = "no-store"
    return response
