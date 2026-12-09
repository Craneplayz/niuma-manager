"""Read-only access to a configured provider's inbox."""
import imaplib
import ssl
from contextlib import suppress

from mail_providers import resolve_address


HEADER_FETCH = ("(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID IN-REPLY-TO "
                "REFERENCES LIST-ID LIST-UNSUBSCRIBE PRECEDENCE AUTO-SUBMITTED CONTENT-TYPE)])")


def _checked(response):
    status, data = response
    if status != "OK":
        raise imaplib.IMAP4.error("IMAP command refused")
    return data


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
        self._client.login(f'"{user}"'.encode("utf-8"), password)

    def identify(self):
        capabilities = _checked(self._client.capability())
        if b"ID" not in b" ".join(capabilities).upper().split():
            return False
        _checked(self._client.xatom("ID", '("name" "niuma-manager" "version" "1")'))
        return True

    def examine_inbox(self):
        # imaplib sends EXAMINE for readonly=True and returns the EXISTS count.
        data = _checked(self._client.select("INBOX", readonly=True))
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
