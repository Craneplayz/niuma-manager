"""Header filtering, local sensitive-text checks and mail text preparation."""
import re
import unicodedata
from email import policy
from email.parser import BytesHeaderParser
from email.headerregistry import Address
from email.errors import HeaderParseError, MessageError

import idna
from html.parser import HTMLParser


CODE_HOSTS = ("github.com", "gitlab.com", "gitee.com", "bitbucket.org")
SECRET_SUBJECT = re.compile(
    r"验证码|校验码|动态码|登[录入]码|一次性密码|重置密码|密码重置|one time|\botp\b|reset password|password reset"
    r"|verification code|\b(?:sign ?in|log ?in|security|authentication|2fa|mfa) (?:pass)?code\b(?! review\b)", re.ASCII)
SECURITY = re.compile(r"登[录入](?:提醒|通知|警报)|异地登[录入]|[账帐][户号]安全(?:提醒|通知|警报)"
                      r"|\b(?:new|unusual|suspicious|unrecogni[sz]ed) (?:sign in|log ?in)\b"
                      r"|\b(?:sign in|log ?in) (?:alert|notification)\b|\bsecurity alert\b", re.ASCII)
_SECURITY_SUBJECT = re.compile(r"安全提醒$|^(?:\[|【)?安全(?:提醒|通知|警报)(?=$|[\s:】\]])")
# Pair a security object with an event in the same sentence. An instructional
# mention of a credential, device or account setting alone is ordinary mail.
_CREDENTIAL = re.compile(r"\b(?:access tokens?|api (?:keys?|tokens?))\b|(?:访问|存取)令牌|(?:api|接口)\s*(?:密钥|秘钥|令牌)", re.ASCII)
_ISSUANCE = re.compile(r"\b(?:created|added|issued|(?:re)?generated|renewed|rotated|expires?|expired|expiring|expiry|expiration)\b"
                       r"|(?:已(?:经)?|刚刚?|重新|成功|被)(?:被|为[您你])?(?:创建|新建|生成|签发|轮换|添加)"
                       r"|(?:创建|新建|生成|签发|轮换|添加)(?:了|成功|通知)|到期|过期|失效", re.ASCII)
_APP = re.compile(r"\b(?:apps?|applications?|oauth|third party)\b|应用")
_GRANT = re.compile(r"\bauthori[sz]ed\b|\bnew (?:(?:oauth|app|application|third party) ){0,2}authori[sz]ation\b"
                    r"|\b(?:granted|given|gave|gained|received|has) (?:\w+ ){0,3}(?:access|permissions?)\b"
                    r"|\b(?:access|permissions?) (?:\w+ ){0,3}granted\b|\b(?:connected|linked|added) to your account\b"
                    r"|(?:已(?:经)?|刚刚?|成功|获(?:得)?|取得|授予|新增|完成)(?:[了对向给您你的此项账户号 ]{0,8})授权"
                    r"|授权(?:了|成功|通知|提醒|访问)|(?:获准|已允许|已获准|获得|取得|授予).{0,24}(?:访问|权限)"
                    r"|(?:已(?:经)?|刚刚?)(?:连接|关联|绑定)(?:到|至)(?:[您你]的|此)[账帐][户号]", re.ASCII)
_ACCOUNT_ACCESS = re.compile(r"\baccess to your account\b|访问[您你]的[账帐][户号]")
_DIRECT_GRANT = re.compile(r"\b(?:granted|given|gave|allowed|authori[sz]ed)\b|已(?:允许|授权)|授予了")
_DEVICE = re.compile(r"\b(?:new|unknown|unfamiliar|different|unrecogni[sz]ed) (?:device|location|browser)\b"
                     r"|(?:新|陌生|未知|不熟悉|未识别|不同)(?:的)?(?:设备|装置|地点|位置|浏览器)|异地")
_LOGIN = re.compile(r"\b(?:sign(?:ed|ing)? in|log(?:ged|ging)? in|login|signin)\b|登[录入陆]")
_PROTECTION = re.compile(r"\b(?:password|passphrase|2fa|2sv|mfa|(?:two|2|multi) (?:step|factor) (?:authentication|verification))\b"
                         r"|密码|(?:双重|双因素|两步|二步|两因素|二次|多因素)(?:身份)?(?:认证|验证)", re.ASCII)
_CHANGE = re.compile(r"\b(?:changed|updated|modified|reset|enabled|disabled|activated|deactivated|removed|(?:turned|switched) (?:on|off))\b"
                     r"|\bchange (?:(?:was|is) )?(?:confirmed|confirmation|successful|notice|notification|alert)\b"
                     r"|(?:已(?:经)?|刚刚?|成功|发生了?)(?:被|经)?(?:修改|更改|变更|重设|重置|更新|开启|启用|停用|禁用|关闭)"
                     r"|(?:修改|更改|变更|重设|重置|更新|开启|启用|停用|禁用|关闭)(?:了|成功|通知|提醒)")
_SECURITY_EVENTS = ((_CREDENTIAL, _ISSUANCE), (_APP, _GRANT), (_ACCOUNT_ACCESS, _DIRECT_GRANT),
                    (_DEVICE, _LOGIN), (_PROTECTION, _CHANGE))
_SEPARATOR = re.compile(r"[\s_\-‐‑‒–—−]+")
_SENTENCE = re.compile(r"[。！？!?；;]|\.(?=\s|$)|\n\s*\n")
_SAME_OBJECT = re.compile(r"^(?:it\b|this (?:token|key|app|application|setting)\b|该(?:令牌|密钥|应用|设置)|它"
                          r"|(?:has been|has just|was|will)\b|已|即将|将于|现已)")
AUTO_REPLY = re.compile(r"自动回复|\bout of office\b|\bautomatic reply\b", re.I)
CODE_WORD = r"(?:验证码|动态码|校验码|一次性密码|(?a:\botp\b)|(?a:\bcode\b))"
TOKEN = r"(?<![a-zA-Z0-9])[a-zA-Z0-9]{4,8}(?![a-zA-Z0-9])"
BODY_SECRET = re.compile(CODE_WORD + r".{0,32}?" + TOKEN + "|" + TOKEN + r".{0,32}?" + CODE_WORD, re.I | re.S)
# In "submit your code by Friday", even "your" and "Friday" pass the
# letter-only token test. Ignore just the programming use of the word code.
# Do not exempt the sentence, another code, or a direct value such as "code: ...".
_CODE_FOLLOWUP = r"(?:by|before|after|at|via|for|to|in|on|with|and|from|together\s+with)\b"
_PROGRAMMING_CODE = re.compile(
    r"\bcode(?=\s+(?:reviews?|submissions?)\b)"
    # Bare "submit code" needs a following phrase, never a value or just punctuation.
    rf"|\b(?:submit|upload)\s+code(?=\s+{_CODE_FOLLOWUP})"
    r"|\b(?:source|(?:submit|upload|review|write|compile|debug|test|commit|push)\s+(?:your|the|our))"
    rf"\s+code\b(?=\s*(?:$|[.,;!?。；，！？]|\b{_CODE_FOLLOWUP}))",
    re.I | re.ASCII)
_BODY_TOKEN = re.compile(TOKEN)
QUOTE_START = re.compile(r"^(?:在\s*.+写道[：:]|On\s+.+\bwrote:|-----Original Message-----)", re.I)


def sender_key(address):
    if not isinstance(address, str) or len(address) > 254 or not address.strip() or any(not c.isprintable() for c in address):
        return ""
    try:
        parts = Address(addr_spec=address)
        domain = idna.encode(parts.domain, uts46=True, std3_rules=True).decode("ascii").lower()
        return Address(username=parts.username, domain=domain).addr_spec if parts.username else ""
    except (ValueError, HeaderParseError, UnicodeError):
        return ""


def decode_sender_name(value):
    if not isinstance(value, str):
        return ""
    # Only DC80–DCFF can represent raw From bytes from BytesHeaderParser.
    # Replace other lone surrogates in old snapshots without losing recoverable bytes.
    value = re.sub(r"[\ud800-\udc7f\udd00-\udfff]", "\ufffd", value)
    return value.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def headers(raw):
    msg = BytesHeaderParser(policy=policy.default).parsebytes(raw)
    senders = getattr(msg["From"], "addresses", ())
    sender = senders[0] if senders else None
    address = sender_key(sender.addr_spec) if sender else ""
    # A broken optional ID (e.g. <>) can raise during lazy parsing on Python 3.11.
    # Never use the same malformed ID to link unrelated messages.
    try:
        identity = msg.get("Message-ID")
    except (MessageError, ValueError, IndexError):
        identity = None
    return dict(subject=str(msg.get("Subject", "")), sender_name=decode_sender_name(sender.display_name) if sender else "",
                sender_address=address, sender_domain=address.rpartition("@")[2].lower() if "@" in address else "",
                message_id=str(identity).strip() if identity and not identity.defects and identity.strip() != "<>" else "",
                date=str(msg.get("Date", "")),
                references=re.findall(r"<[^<>\s]+>", " ".join(str(msg.get(k, "")) for k in ("In-Reply-To", "References"))),
                auto=str(msg.get("Auto-Submitted", "")).split(";")[0].strip().lower(),
                bulk=str(msg.get("Precedence", "")).strip().lower(),
                to_count=sum(len(getattr(msg[k], "addresses", ())) for k in ("To", "Cc")),
                unsubscribe=bool(msg.get("List-Unsubscribe")))


def _security_notice(subject, body=""):
    title = unicodedata.normalize("NFKC", subject).casefold().strip()
    if SECRET_SUBJECT.search(_SEPARATOR.sub(" ", title)) or _SECURITY_SUBJECT.search(title):
        return True
    # Link adjacent clauses only when the second refers back to the same object.
    text = title + "\n\n" + unicodedata.normalize("NFKC", body).casefold()
    previous = ""
    for sentence in _SENTENCE.split(text):
        sentence = _SEPARATOR.sub(" ", sentence).strip()
        context = previous + " " + sentence if _SAME_OBJECT.match(sentence) else sentence
        if SECURITY.search(sentence) or any(obj.search(context) and event.search(sentence) for obj, event in _SECURITY_EVENTS):
            return True
        if sentence:
            previous = sentence
    return False


def _screen_programming_word(match):
    # Keep plausible identifiers on either side even in a programming phrase.
    # Use the same 32-character gap and 8-character maximum as BODY_SECRET.
    end = match.end()
    start = end - len("code")
    for token in _BODY_TOKEN.finditer(match.string, max(0, start - 40), end + 40):
        word = token[0]
        if token.start() == start or word.isalpha() and (word.islower() or word.istitle()):
            continue
        return match[0]
    return match[0][:-4] + "    "


def sensitive_mail(mail, body=""):
    if _security_notice(mail["subject"], body):
        return True
    if not BODY_SECRET.search(body):
        return False
    screened = _PROGRAMMING_CODE.sub(_screen_programming_word, body)
    return bool(BODY_SECRET.search(screened))


def header_filter(mail, types, ignored):
    subject, domain = mail["subject"], mail["sender_domain"]
    if sensitive_mail(mail):
        return "sensitive", None
    if mail["auto"] == "auto-replied" or AUTO_REPLY.search(subject):
        return "auto_reply", None
    if mail["sender_address"] in ignored:
        return "ignored_sender", None
    category = "code_platform" if any(domain == host or domain.endswith("." + host) for host in CODE_HOSTS) else None
    return ("category_ignored" if category and not types.get(category, False) else None), category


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


def model_text(text):
    lines = []
    for line in text.splitlines():
        if QUOTE_START.match(line.lstrip()) or line == "-- ":
            break
        if not line.lstrip().startswith(">"):
            lines.append(line)
    value = "\n".join(lines).strip()
    return value[:20000], "partial" if len(value) > 20000 else "complete"
