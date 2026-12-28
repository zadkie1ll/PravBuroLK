import re

BOT_BASE_URL = "https://t.me/pravburohelpBot"
BOT_BLOCK_TITLES = {
    "srok": "Instagram ПБ: СРОК",
    "stassrok": "Станислав: СРОК",
    "stas127": "Станислав: 127",
    "stasplus": "Станислав: плюс",
    "stasarest": "Станислав: АРЕСТ",
    "stasvki": "Станислав: ВКИ",
    "flow127": "Instagram: 127",
    "plus": "Instagram: плюс",
    "arest": "Instagram: АРЕСТ",
    "vki": "Instagram: ВКИ",
    "childrenpack": "Защита детских пособий",
    "paymentguide": "4 способа снизить платёж",
    "consultation": "Консультация",
    "referral": "Реферальная программа",
    "bailiffspack": "Набор против приставов",
    "collectorspack": "Набор против коллекторов",
    "mfcpack": "МФЦ",
    "lawyerchecklist": "Вопросы юристу",
    "microloans": "Защита от микрозаймов",
}


# Legacy destinations remain valid for existing links, but are not new content sections.
LEGACY_ACCOUNT_BLOCKS = {"flow127", "plus", "arest", "vki", "stas127", "stasplus", "stasarest", "stasvki", "stassrok"}
for _key in LEGACY_ACCOUNT_BLOCKS:
    BOT_BLOCK_TITLES[_key] = "Срок исковой давности" if _key == "stassrok" else "10 вопросов юристу"
BOT_BLOCK_TITLES["srok"] = "Срок исковой давности"
BOT_BLOCK_TITLES["lawyerchecklist"] = "10 вопросов юристу"
PUBLIC_BOT_BLOCK_KEYS = [key for key in BOT_BLOCK_TITLES if key not in LEGACY_ACCOUNT_BLOCKS]


def selected_bot_block(link) -> str | None:
    block = link.bot_block
    if block and block.key in BOT_BLOCK_TITLES and link.destination == f"{BOT_BASE_URL}?start={block.key}":
        return block.key
    return None


def bot_start_parameter(link, *, require_readable: bool = False) -> str:
    block = selected_bot_block(link)
    values = [
        link.utm_source.code,
        link.utm_medium.code,
        link.utm_campaign,
        link.utm_content or "",
        link.utm_term or "",
    ]
    payload = "_".join([block or "start", *values]).rstrip("_")
    # Telegram accepts at most 64 base64url characters in a start parameter.
    if len(payload) <= 64 and all(re.fullmatch(r"[A-Za-z0-9-]*", value) for value in values):
        return payload
    if require_readable:
        raise ValueError("Метка Telegram должна содержать не более 64 символов: сократите UTM-метки. Допустимы латиница, цифры и дефис.")
    # Keep historical links usable even when their full tags cannot fit Telegram.
    return f"{'blockref' if block else 'startref'}_{link.id}"


def bot_link_metadata(link) -> dict[str, str]:
    metadata = {
        "utm_source": link.utm_source.code,
        "utm_medium": link.utm_medium.code,
        "utm_campaign": link.utm_campaign,
        "utm_content": link.utm_content or "",
        "utm_term": link.utm_term or "",
    }
    if block := selected_bot_block(link):
        metadata["bot_block"] = block
    return metadata
