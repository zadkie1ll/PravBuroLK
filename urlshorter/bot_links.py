import re


def bot_start_parameter(link) -> str:
    values = [
        link.utm_source.code,
        link.utm_medium.code,
        link.utm_campaign,
        link.utm_content or "",
        link.utm_term or "",
    ]
    payload = "_".join(["start", *values]).rstrip("_")
    # Telegram accepts at most 64 base64url characters in a start parameter.
    if len(payload) <= 64 and all(re.fullmatch(r"[A-Za-z0-9-]*", value) for value in values):
        return payload
    return f"startref_{link.id}"


def bot_link_metadata(link) -> dict[str, str]:
    return {
        "utm_source": link.utm_source.code,
        "utm_medium": link.utm_medium.code,
        "utm_campaign": link.utm_campaign,
        "utm_content": link.utm_content or "",
        "utm_term": link.utm_term or "",
    }
