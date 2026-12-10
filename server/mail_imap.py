"""Read-only access to a configured provider's inbox."""
import imaplib
import re
import ssl
from contextlib import suppress
from datetime import datetime, timezone

from mail_providers import resolve_address
from mail_mime import decode_part, structure, text_sections


HEADER_FETCH = ("(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID IN-REPLY-TO "
                "REFERENCES LIST-ID LIST-UNSUBSCRIBE PRECEDENCE AUTO-SUBMITTED CONTENT-TYPE)])")


def _checked(response):
    status, data = response
    if status != "OK":
        raise imaplib.IMAP4.error("IMAP command refused")
    return data


class InvalidMime(ValueError):
    """The message body structure cannot be decoded safely."""


class MessageVanished(Exception):
    """A UID disappeared between SEARCH and a read-only FETCH."""


class LoginRefused(imaplib.IMAP4.error):
    code = "auth_failed"


class ImapDisabled(LoginRefused):
    code = "imap_disabled"


# IMAP has no standard response code for a disabled client service. Accept a
# definite server statement. A generic authentication rejection can mean either cause.
_DISABLED = re.compile(
    r"(?:imap(?:4)?(?:[/、][a-z0-9]+)?(?:\s*(?:access|service|服务|功能))?\s*(?:(?:is|has been)\s+)?"
    r"(?:disabled|not enabled|not open|未开启|未开通|已关闭|已禁用)"
    r"|(?:your |this )?account is not enabled for imap(?: use)?"
    r"|(?:您(?:的邮箱)?|邮箱)?(?:尚未|未)开启\s*imap(?:[/、][a-z0-9]+)?(?:\s*服务)?)"
    r"(?:\s+(?:for|by|on) (?:this |your |the )?(?:account|domain|administrator|user|mailbox))?"
    r"(?:[.。!！，,]\s*(?:please\b.*|请.*|\(failure\))?)?", re.I)


def _failure_text(detail):
    if isinstance(detail, bytes):
        detail = detail.decode("utf-8", errors="replace")
    return str(detail).strip()


def _imap_disabled(detail):
    text = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", _failure_text(detail))
    return _DISABLED.fullmatch(text.strip()) is not None


class ReadOnlyInbox:
    def __init__(self, address):
        self.address, self.provider = resolve_address(address)
        self._client = None

    def login(self, password):
        if any(c in password for c in "\r\n\0"):
            raise ValueError("invalid_request")
        self._client = imaplib.IMAP4_SSL(self.provider.host, self.provider.port, timeout=20,
                                         ssl_context=ssl.create_default_context())
        self._client.debug = 0
        # imaplib buffers raw commands, including credentials, even with debugging off.
        self._client._log = lambda *args: None
        # Older imaplib versions quote only the password.
        user = self.address.replace("\\", "\\\\").replace('"', '\\"')
        try:
            self._client.login(f'"{user}"'.encode("utf-8"), password)
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error as error:
            detail = _failure_text(error.args[0]) if error.args else ""
            if detail.upper().startswith("[UNAVAILABLE]"):
                raise imaplib.IMAP4.error("Mailbox service unavailable") from None
            if _imap_disabled(detail):
                raise ImapDisabled("IMAP access disabled") from None
            raise LoginRefused("Mailbox login refused") from None

    def identify(self):
        capabilities = _checked(self._client.capability())
        if b"ID" not in b" ".join(capabilities).upper().split():
            return False
        _checked(self._client.xatom("ID", '("name" "niuma-manager" "version" "1")'))
        return True

    def examine_inbox(self):
        # imaplib sends EXAMINE for readonly=True and returns the EXISTS count.
        response = self._client.select("INBOX", readonly=True)
        if response[0] == "NO" and any(_imap_disabled(detail) for detail in response[1]):
            raise ImapDisabled("IMAP access disabled")
        data = _checked(response)
        if not data or not isinstance(data[0], bytes) or not data[0].isdigit():
            raise imaplib.IMAP4.error("Missing EXISTS count")
        return int(data[0])

    def peek_recent_headers(self, count):
        if not count:
            return False
        first = max(1, count - 4)
        replies = _checked(self._client.fetch(f"{first}:{count}", HEADER_FETCH))
        received = set()
        for part in replies:
            if isinstance(part, tuple) and isinstance(part[1], bytes):
                number, _, fields = part[0].partition(b" ")
                if b"BODY[HEADER.FIELDS " in fields.upper():
                    received.add(int(number))
        if received != set(range(first, count + 1)):
            raise imaplib.IMAP4.error("Incomplete header response")
        return True

    def logout(self):
        if self._client is not None:
            try:
                self._client.logout()
            except (OSError, imaplib.IMAP4.error):
                with suppress(OSError):
                    self._client.shutdown()

    def watermark(self):
        self.examine_inbox()
        def number(name):
            data = self._client.response(name)[1]
            if not data or not isinstance(data[0], bytes) or not data[0].isdigit() or int(data[0]) < 1:
                raise imaplib.IMAP4.error("Missing mailbox watermark")
            return int(data[0])
        return number("UIDVALIDITY"), number("UIDNEXT")

    def uids(self, first=1, last=None, since=None):
        if last is not None and last < first:
            return []
        criteria = ["UID", f"{first}:{last if last is not None else '*'}"]
        if since is not None:
            # SINCE compares calendar dates only; the caller checks the exact INTERNALDATE.
            date = datetime.fromtimestamp(since - 86400, timezone.utc)
            criteria.extend(("SINCE", date.strftime("%d-%b-%Y")))
        data = _checked(self._client.uid("SEARCH", None, *criteria))
        return sorted(n for n in map(int, data[0].split()) if n >= first and (last is None or n <= last))

    def _fetch_headers(self, uids):
        query = "(UID INTERNALDATE " + HEADER_FETCH[1:].replace("FROM SUBJECT", "FROM TO CC SUBJECT")
        data = _checked(self._client.uid("FETCH", ",".join(map(str, uids)), query))
        found = {}
        for index, part in enumerate(data):
            if isinstance(part, bytes) and b"BODY[HEADER.FIELDS " in part.upper():
                raise imaplib.IMAP4.error("Missing header literal")
            if not isinstance(part, tuple) or b"BODY[HEADER.FIELDS " not in part[0].upper():
                continue
            # UID and INTERNALDATE may follow the literal in this FETCH response.
            # Never parse the literal itself or borrow attributes from the next response.
            tail = data[index + 1] if index + 1 < len(data) else None
            meta = part[0]
            if isinstance(tail, bytes) and not re.match(rb"\s*\d+\s+\(", tail):
                meta += b" " + tail
            identity = re.search(rb"\bUID (\d+)\b", meta, re.I)
            stamp = re.search(rb'\bINTERNALDATE "([^"]+)"', meta, re.I)
            if not stamp or (not identity and len(uids) != 1):
                raise imaplib.IMAP4.error("Incomplete header attributes")
            uid = int(identity[1]) if identity else uids[0]
            if uid in uids:
                if uid in found:
                    raise imaplib.IMAP4.error("Duplicate header response")
                try:
                    received = datetime.strptime(stamp[1].decode().strip(), "%d-%b-%Y %H:%M:%S %z")
                except ValueError:
                    raise imaplib.IMAP4.error("Invalid message date") from None
                found[uid] = received.timestamp(), part[1]
        if not found and any(data):
            raise imaplib.IMAP4.error("Missing message header")
        return found

    def header(self, uid):
        result = self._fetch_headers([uid])
        if uid not in result:
            raise MessageVanished()
        return result[uid]

    def read_headers(self, uids, check_binding):
        """Yield one (UID, header or None) per requested UID, in caller order."""
        for start in range(0, len(uids), 30):
            group = uids[start:start + 30]
            check_binding()
            try:
                found = self._fetch_headers(group)
            except imaplib.IMAP4.abort:
                raise
            except imaplib.IMAP4.error:
                if len(group) == 1:
                    raise
                # Some providers reject UID sets or omit identifying attributes.
                for uid in group:
                    check_binding()
                    yield uid, self._fetch_headers([uid]).get(uid)
            else:
                for uid in group:
                    yield uid, found.get(uid)

    def text(self, uid):
        data = _checked(self._client.uid("FETCH", str(uid), "(BODYSTRUCTURE)"))
        if not any(data):
            raise MessageVanished()
        try:
            parts, count = text_sections(structure(data))
        except (ValueError, TypeError, IndexError, StopIteration):
            raise InvalidMime() from None
        def read(part):
            number, kind, charset, encoding = part
            data = _checked(self._client.uid("FETCH", str(uid), f"(BODY.PEEK[{number}])"))
            for item in data:
                if isinstance(item, tuple) and f"BODY[{number}]".encode() in item[0].upper():
                    return decode_part(item[1], kind, charset, encoding)
            if not any(data):
                raise MessageVanished()
            raise imaplib.IMAP4.error("Missing text section")
        return "\n".join(map(read, parts)), count
