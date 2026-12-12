"""Decode IMAP BODYSTRUCTURE metadata before fetching individual text sections."""
import re
from email.message import Message

from mail_filters import html_text


def structure(replies):
    # imaplib separates literals (including filenames) from the following syntax.
    chunks = []
    for reply in replies:
        if isinstance(reply, tuple):
            prefix, literal = reply
            chunks.extend((re.sub(rb"\{\d+\}$", b"", prefix), b'"' +
                           literal.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'))
        elif isinstance(reply, bytes):
            chunks.append(reply)
    wire = b" ".join(chunks)
    start = re.search(rb"\bBODYSTRUCTURE\s+(?=\()", wire, re.I)
    if not start:
        raise ValueError("Missing MIME structure")
    stack = []
    for match in re.finditer(rb'\(|\)|"(?:\\.|[^"\\])*"|[^\s()"]+', wire[start.end():]):
        value = match[0]
        if value == b"(":
            if len(stack) >= 64:
                raise ValueError("MIME structure too deep")
            stack.append([])
        elif value == b")":
            value = stack.pop()
            if not stack:
                return value
            stack[-1].append(value)
        else:
            if value.startswith(b'"'):
                value = re.sub(rb"\\(.)", rb"\1", value[1:-1])
            stack[-1].append(value.decode("ascii", "replace").lower())
    raise ValueError("Incomplete MIME structure")


def text_sections(tree):
    parts = []
    attachments = 0

    def visit(node, path):
        nonlocal attachments
        multipart = isinstance(node[0], list)
        if multipart:
            children = next(i for i, item in enumerate(node) if not isinstance(item, list))
            ext = children + 1
            params = node[ext] if len(node) > ext else None
            disposition = node[ext + 1] if len(node) > ext + 1 else None
        else:
            ext = 11 if node[:2] == ["message", "rfc822"] else 9 if node[0] == "text" else 8
            params = node[2]
            disposition = node[ext] if len(node) > ext else None
        attrs = dict(zip(params[::2], params[1::2])) if isinstance(params, list) else {}
        disp_params = disposition[1] if isinstance(disposition, list) and len(disposition) > 1 else None
        names = [*attrs, *(disp_params[::2] if isinstance(disp_params, list) else ())]
        if (isinstance(disposition, list) and disposition and disposition[0] == "attachment"
                or any(name.split("*")[0] in ("name", "filename") for name in names)
                or not multipart and node[0] == "message"):
            attachments += 1
        elif multipart:
            for index, child in enumerate(node[:children], 1):
                visit(child, f"{path}.{index}" if path else str(index))
        elif node[0] == "text" and node[1] in ("plain", "html"):
            parts.append((path or "1", node[1], attrs.get("charset", "utf-8"), node[5]))
    visit(tree, "")
    plain = [part for part in parts if part[1] == "plain"]
    return plain or parts, attachments


def decode_part(raw, kind, charset, encoding):
    msg = Message()
    msg["Content-Transfer-Encoding"] = encoding
    msg.set_payload(raw)
    data = msg.get_payload(decode=True)
    for codec in (charset, "utf-8", "gb18030"):
        try:
            value = data.decode(codec)
            break
        except (UnicodeError, LookupError):
            continue
    else:
        value = data.decode("utf-8", "replace")
    return html_text(value) if kind == "html" else value
