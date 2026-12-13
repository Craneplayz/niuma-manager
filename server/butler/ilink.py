"""Small HTTP adapter for Tencent's iLink bot protocol. No personal WeChat client access."""

import base64
import io
import json
import secrets
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .store import encode

BASE = "https://ilinkai.weixin.qq.com"
CDN = "https://novac2c.cdn.weixin.qq.com/c2c/download"
INFO = dict(channel_version="2.4.10", bot_agent="NiumaManager/0.1")


class Unavailable(Exception):
    """Transport error. Never include raw URLs, responses or credentials in errors."""


class Rejected(Unavailable):
    """The service did not accept this message."""


class Expired(Unavailable):
    """The service rejected the current binding."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def base(url):
    if not isinstance(url, str):
        raise Unavailable()
    try:
        parsed = urlsplit(url)
        domain = parsed.hostname or ""
        if (
            parsed.scheme == "https"
            and domain.endswith(".weixin.qq.com")
            and domain.startswith("ilink")
            and parsed.netloc == domain
            and parsed.path in ("", "/")
            and not (parsed.query or parsed.fragment)
        ):
            return "https://" + domain
    except (ValueError, TypeError):
        pass
    raise Unavailable()


def fetch(request, limit, timeout):
    try:
        with build_opener(NoRedirect).open(request, timeout=timeout) as response:
            data = response.read(limit + 1)
        if len(data) <= limit:
            return data
    except (socket.timeout, TimeoutError):
        raise TimeoutError() from None
    except (HTTPError, URLError, OSError, ValueError):
        pass
    raise Unavailable()


def call(host, endpoint, *, payload=None, auth=None, timeout=15):
    headers = {"iLink-App-Id": "bot", "iLink-App-ClientVersion": str(0x02040A)}
    if payload is not None:
        headers.update(
            {
                "Content-Type": "application/json",
                "AuthorizationType": "ilink_bot_token",
                "X-WECHAT-UIN": base64.b64encode(str(secrets.randbits(32)).encode()).decode(),
            }
        )
    if auth:
        headers["Authorization"] = "Bearer " + auth
    request = Request(
        base(host) + "/ilink/bot/" + endpoint,
        headers=headers,
        data=encode(payload).encode() if payload is not None else None,
    )
    try:
        result = json.loads(fetch(request, 2 * 1024 * 1024, timeout))
    except (ValueError, TypeError, UnicodeError):
        raise Unavailable() from None
    if not isinstance(result, dict):
        raise Unavailable()
    if result.get("ret") in (-14, "-14") or result.get("errcode") in (-14, "-14"):
        raise Expired()
    if any(result.get(k) not in (None, 0, "0") for k in ("ret", "errcode")):
        raise Rejected()
    return result


def start():
    return call(BASE, "get_bot_qrcode?bot_type=3", payload=dict(local_token_list=[]))


def qr_image(content):
    import qrcode

    buffer = io.BytesIO()
    if not isinstance(content, str) or not 1 <= len(content.encode()) <= 1800:
        raise Unavailable()
    qr = qrcode.QRCode(box_size=5, border=4)
    qr.add_data(content)
    qr.make_image().save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def poll(host, qr, verify=None):
    params = dict(qrcode=qr)
    if verify:
        params["verify_code"] = verify
    try:
        return call(host, "get_qrcode_status?" + urlencode(params), timeout=32)
    except TimeoutError:
        return dict(status="wait")


def notify(secret, action):
    if action not in ("start", "stop"):
        raise ValueError()
    return call(
        secret["base"], "msg/notify" + action, payload=dict(base_info=INFO), auth=secret["token"], timeout=5
    )


def updates(secret):
    return call(
        secret["base"],
        "getupdates",
        payload=dict(get_updates_buf=secret.get("cursor", ""), base_info=INFO),
        auth=secret["token"],
        timeout=36,
    )


def send(secret, client_id, text):
    msg = dict(
        message_type=2,
        message_state=2,
        from_user_id="",
        to_user_id=secret["peer"],
        client_id=client_id,
        item_list=[dict(type=1, text_item=dict(text=text))],
    )
    if secret.get("context"):
        msg["context_token"] = secret["context"]
    return call(secret["base"], "sendmessage", payload=dict(msg=msg, base_info=INFO), auth=secret["token"])


def download(item, maximum):
    """Decode a file explicitly sent to this bot, only from the iLink CDN."""
    photo = item.get("type") == 2
    entry = item.get("image_item" if photo else "file_item")
    if not isinstance(entry, dict) or not isinstance(entry.get("media"), dict):
        raise Unavailable()
    if not photo and not isinstance(entry.get("file_name", ""), str):
        raise Unavailable()
    media = entry["media"]
    url = media.get("full_url")
    query = media.get("encrypt_query_param")
    if not url and isinstance(query, str) and query:
        url = CDN + "?" + urlencode({"encrypted_query_param": query})
    if not isinstance(url, str) or not url:
        raise Unavailable()
    try:
        parsed = urlsplit(url or "")
        if (
            parsed.scheme != "https"
            or not parsed.netloc.endswith(".cdn.weixin.qq.com")
            or parsed.netloc != parsed.hostname
            or not parsed.path.startswith("/c2c/")
        ):
            raise Unavailable()
        key = (
            bytes.fromhex(entry["aeskey"])
            if entry.get("aeskey")
            else base64.b64decode(media["aes_key"], validate=True)
        )
        if len(key) == 32:
            key = bytes.fromhex(key.decode("ascii"))
        if len(key) != 16:
            raise Unavailable()
        data = fetch(Request(url), maximum + 16, 25)
        cipher = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
        padded = cipher.update(data) + cipher.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        content = unpadder.update(padded) + unpadder.finalize()
    except (KeyError, TypeError, ValueError, UnicodeError, AttributeError):
        raise Unavailable() from None
    if not 0 < len(content) <= maximum:
        raise Unavailable()
    if photo:
        name = "微信图片.png" if content.startswith(b"\x89PNG") else "微信图片.jpg"
    else:
        name = entry.get("file_name") or "微信文件"
    return name, content
