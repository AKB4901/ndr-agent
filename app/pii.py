"""Masks personal data before anything reaches a log line, an event or an LLM prompt."""
import logging
import re

PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PIN = re.compile(r"(?<!\d)[1-9]\d{2}\s?\d{3}(?!\d)")
LONG = re.compile(r"(?<!\d)\d{7,}(?!\d)")
KEY = re.compile(r"(Bearer\s+)\S+", re.I)


def mask(text, known=()):
    text = str(text)
    for value in sorted({str(k) for k in known if k and len(str(k)) > 2}, key=len, reverse=True):
        text = re.sub(re.escape(value), "[NAME]", text, flags=re.I)
        for part in value.split():
            if len(part) > 2:
                text = re.sub(rf"(?<!\w){re.escape(part)}(?!\w)", "[NAME]", text, flags=re.I)
    text = EMAIL.sub("[EMAIL]", text)
    text = PHONE.sub("[PHONE]", text)
    text = PIN.sub("[PINCODE]", text)
    text = LONG.sub("[NUMBER]", text)
    return KEY.sub(r"\1[KEY]", text)


def mask_phone(phone):
    digits = re.sub(r"\D", "", str(phone or ""))
    return "******" + digits[-4:] if len(digits) >= 4 else ""


class MaskFilter(logging.Filter):
    def filter(self, record):
        record.msg, record.args = mask(record.getMessage()), ()
        return True


def setup_logging():
    handler = logging.StreamHandler()
    handler.addFilter(MaskFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
