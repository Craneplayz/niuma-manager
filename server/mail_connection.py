"""Bounded, short-lived read-only sessions for binding and scheduled checks."""
import imaplib
import threading
import time
from contextlib import contextmanager

from mail_imap import LoginRefused, ReadOnlyInbox
from mail_store import MailError


SLOTS = threading.BoundedSemaphore(4)


@contextmanager
def session(address, password, *, wait=False, check_binding=None):
    if not SLOTS.acquire(blocking=wait):
        raise MailError("busy")
    inbox = None
    try:
        if check_binding:
            check_binding()
        try:
            inbox = ReadOnlyInbox(address)
        except ValueError as error:
            raise MailError(str(error)) from None
        inbox.login(password)
        if check_binding:
            check_binding()
        inbox.identify()
        yield inbox
    except LoginRefused as error:
        raise MailError(error.code) from None
    except (OSError, imaplib.IMAP4.error):
        raise MailError("imap_unreachable") from None
    finally:
        try:
            if inbox is not None:
                inbox.logout()
        finally:
            SLOTS.release()


def verify(address, password, deadline):
    # DNS and a sequence of socket operations can outlive a single socket timeout.
    # The bounded connection thread only returns watermarks. The request owns all writes.
    reply = []
    def read():
        try:
            with session(address, password) as inbox:
                reply.append(inbox.watermark())
        except MailError as error:
            reply.append(error)
        except Exception:
            reply.append(MailError("imap_unreachable"))
    worker = threading.Thread(target=read, daemon=True)
    worker.start()
    worker.join(max(0, deadline - time.monotonic()))
    if worker.is_alive() or not reply:
        raise MailError("imap_unreachable")
    if isinstance(reply[0], MailError):
        raise reply[0]
    return reply[0]
