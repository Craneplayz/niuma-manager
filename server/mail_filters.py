"""Header filtering, local sensitive-text checks and mail text preparation."""
import re
from email import policy
from email.parser import BytesHeaderParser
from email.headerregistry import Address
from email.errors import HeaderParseError

import idna
from html.parser import HTMLParser


CODE_HOSTS = ("github.com", "gitlab.com", "gitee.com", "bitbucket.org")
SECRET_SUBJECT = re.compile(
    r"验证码|校验码|动态码|一次性密码|重置密码|密码重置|verification[\s-]+code|one[\s-]+time|(?a:\botp\b)|reset[\s-]+password|password[\s-]+reset", re.I)
SECURITY = re.compile(r"登录提醒|安全提醒|异地登录|new sign[ -]in|security alert", re.I)
AUTO_REPLY = re.compile(r"自动回复|\bout of office\b|\bautomatic reply\b", re.I)
CODE_WORD = r"(?:验证码|动态码|校验码|一次性密码|(?a:\botp\b)|(?a:\bcode\b))"
TOKEN = r"(?<![a-zA-Z0-9])[a-zA-Z0-9]{4,8}(?![a-zA-Z0-9])"
BODY_SECRET = re.compile(CODE_WORD + r".{0,32}?" + TOKEN + "|" + TOKEN + r".{0,32}?" + CODE_WORD, re.I | re.S)
QUOTE_START = re.compile(r"^(?:在\s*.+写道[：:]|On\s+.+\bwrote:|-----Original Message-----)", re.I)


def sender_key(address):
    if not isinstance(address, str) or len(address) > 254 or any(not c.isprintable() for c in address):
        return ""
    try:
        parts = Address(addr_spec=address)
        domain = idna.encode(parts.domain, uts46=True, std3_rules=True).decode("ascii").lower()
        return Address(username=parts.username, domain=domain).addr_spec if parts.username else ""
    except (ValueError, HeaderParseError, UnicodeError):
        return ""


def headers(raw):
    msg = BytesHeaderParser(policy=policy.default).parsebytes(raw)
    senders = getattr(msg["From"], "addresses", ())
    sender = senders[0] if senders else None
    address = sender_key(sender.addr_spec) if sender else ""
    return dict(subject=str(msg.get("Subject", "")), sender_name=sender.display_name if sender else "",
                sender_address=address, sender_domain=address.rpartition("@")[2].lower() if "@" in address else "",
                message_id=str(msg.get("Message-ID", "")).strip(), date=str(msg.get("Date", "")),
                references=re.findall(r"<[^<>\s]+>", " ".join(str(msg.get(k, "")) for k in ("In-Reply-To", "References"))),
                auto=str(msg.get("Auto-Submitted", "")).split(";")[0].strip().lower(),
                bulk=str(msg.get("Precedence", "")).strip().lower(),
                unsubscribe=bool(msg.get("List-Unsubscribe")))


def header_filter(mail, categories, ignored):
    subject, domain = mail["subject"], mail["sender_domain"]
    if SECRET_SUBJECT.search(subject):
        return "sensitive", None
    if mail["auto"] == "auto-replied" or AUTO_REPLY.search(subject):
        return "auto_reply", None
    if mail["sender_address"] in ignored:
        return "ignored_sender", None
    category = None
    if any(domain == host or domain.endswith("." + host) for host in CODE_HOSTS):
        category = "code_platform"
    elif SECURITY.search(subject) and re.search(r"(?:^|[._+-])(?:no[._-]?reply|do[._-]?not[._-]?reply)(?:$|[._+-])",
                                              mail["sender_address"].partition("@")[0], re.I):
        category = "security"
    elif domain and mail["unsubscribe"] and mail["bulk"] in ("bulk", "list") and not domain.endswith((".edu", ".edu.cn")):
        category = "promotion"
    return ("category_ignored" if categories.get(category) == "ignore" else None), category


class _HtmlText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script"):
            self.hidden += 1
        elif tag in ("br", "p", "div", "li", "tr"):
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script"):
            self.hidden = max(0, self.hidden - 1)
        elif tag in ("p", "div", "li", "tr"):
            self.text.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)


def html_text(value):
    parser = _HtmlText()
    parser.feed(value)
    parser.close()
    return "".join(parser.text)


def sensitive_body(text):
    return BODY_SECRET.search(text) is not None


def model_text(text):
    lines = []
    for line in text.splitlines():
        if QUOTE_START.match(line.lstrip()) or line == "-- ":
            break
        if not line.lstrip().startswith(">"):
            lines.append(line)
    value = "\n".join(lines).strip()
    return value[:20000], "partial" if len(value) > 20000 else "complete"
