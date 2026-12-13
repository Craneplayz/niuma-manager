"""Weixin direct chat. Bind once by QR. Persist the iLink cursor, never a web session."""

from dataclasses import dataclass, field
from datetime import datetime
import base64
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from urllib.parse import urlencode, urlsplit

from cryptography.fernet import InvalidToken
import manual_materials
import source_sync
import task_operations
import timetable
import wechat_media

from . import delivery, engine, events, ilink
from .store import (
    TZ,
    account,
    account_lock,
    muted,
    preferences,
    connect,
    digest,
    encode,
    invalidate_channel,
    item,
    reply,
    save_message,
    token,
    wechat_enabled as enabled,
)

WAKE = threading.Event()
_PAIR_LOCK = threading.Lock()
_PAIRS = {}


@dataclass
class Pairing:
    uid: str
    session: str
    qr: str
    host: str = ilink.BASE
    expires: float = field(default_factory=lambda: time.monotonic() + 300)
    poll: threading.Lock = field(default_factory=threading.Lock)


def recent_notices(db, uid):
    """Only proactive attempts from this binding. Unlink clears their interval markers."""
    rows = db.execute(
        """SELECT m.created,m.wechat_ack,m.wechat_silence,m.payload,o.expires FROM butler_messages m
             LEFT JOIN butler_outbox o ON o.user_id=m.user_id AND o.message_id=m.id
            WHERE m.user_id=? AND m.wechat_silence IS NOT NULL ORDER BY m.id DESC LIMIT 6""",
        (uid,),
    ).fetchall()
    result = []
    for created, accepted, silence, payload, expires in rows:
        text = json.loads(payload)["text"].split("\n")[0]
        notice = dict(createdAt=created, summary=text[:47] + "…" if len(text) > 48 else text)
        if accepted:
            notice.update(status="accepted", acceptedAt=accepted)
            if silence >= 0:
                notice["silentSeconds"] = silence
        else:
            notice.update(status="queued" if (expires or 0) > time.time() else "unconfirmed")
        result.append(notice)
    return result


def notice_line(entry):
    timestamp = entry.get("acceptedAt", entry["createdAt"])
    date = datetime.fromtimestamp(timestamp, TZ).strftime("%m-%d %H:%M")
    label = {"queued": "待发送", "accepted": "微信已接受", "unconfirmed": "未确认"}[entry["status"]]
    age = entry.get("silentSeconds")
    if age is not None:
        hours, minutes = divmod(age // 60, 60)
        elapsed = " ".join(
            x for x in (f"{hours} 小时" if hours else "", f"{minutes} 分钟" if minutes else "") if x
        )
        label += "，距上次微信发言 " + (elapsed or "不到 1 分钟")
    elif entry["status"] == "accepted":
        label += "，当时还没收到你的微信"
    return f"{date} · {label}\n{entry['summary']}"


def status(db, uid):
    row = db.execute(
        """SELECT w.status,w.last_received,w.last_accepted,
                      (SELECT count(*) FROM butler_outbox o WHERE o.user_id=w.user_id AND o.binding=w.binding
                       AND o.expires>?) AS pending, w.binding, m.created, w.probe_accepted, q.expires
               FROM butler_wechat w
               LEFT JOIN butler_messages m ON m.user_id=w.user_id AND m.id=w.probe_id
               LEFT JOIN butler_outbox q ON q.user_id=w.user_id AND q.message_id=w.probe_id AND q.binding=w.binding
               WHERE w.user_id=?""",
        (time.time(), uid),
    ).fetchone()
    result = dict(
        enabled=enabled(uid),
        linked=bool(row),
        status=(row[0] if row else "unlinked") if enabled(uid) else "disabled",
    )
    if row:
        result.update(lastReceived=row[1], lastAccepted=row[2], pending=row[3])
        history = recent_notices(db, uid)
        if history:
            result["recentNotices"] = history
        if row[5] is not None:
            pending = row[7] is not None and row[7] > time.time()
            result.update(
                probeAt=row[5], probeStatus="accepted" if row[6] else "queued" if pending else "expired"
            )
    return dict(result, tag=digest([result, row[4] if row else None])[:16])


def report(turn, topic=None):
    state = status(turn.db, turn.uid)
    tips = {
        "connected": "微信已连接，可在微信消息列表里打开 ClawBot 直接聊。",
        "retrying": "微信连接中断了，服务器正在自动重试。提醒也会留在这里。",
        "blocked": "微信暂未接受发送。请在微信里给 ClawBot 发一句话，我会再试。",
        "expired": "微信授权已过期。请在网页重新扫码连接。",
        "disabled": "当前环境或账号还没开启微信直聊。",
        "unlinked": "还没连接，请在网页的微信直聊页用自己的微信扫码。",
    }
    details = []
    if topic == "test":
        details.append("连接后，在网页「微信直聊」点“发一条微信测试消息”，分别核对手机和电脑上的会话与通知。")
    if topic == "delivery":
        details.append("管家不要求每天发言。长时间不说话后微信是否仍接受提醒，以微信当时的限制为准。")
        details.append("手机和电脑需登录同一微信，分别检查聊天记录和通知设置。")
    if state["linked"]:
        for key, label in [("lastReceived", "收到你的微信"), ("lastAccepted", "微信接受发送")]:
            if state.get(key):
                details.append(label + "　" + datetime.fromtimestamp(state[key], TZ).strftime("%m-%d %H:%M"))
        details.append(f"待发送 {state['pending']} 条。时间按北京时间，微信没有提供各设备的已读或送达记录。")
    if topic in ("categories", "delivery") or state["linked"]:
        details.append(delivery.describe(turn.prefs))
        if topic == "categories":
            details.append("系统作业通知单独设置。微信里的提问和导入结果仍会直接回复。")
    if topic == "receipts":
        recent = state.get("recentNotices", [])
        if recent:
            return reply(
                f"最近 {len(recent)} 条主动提醒，按北京时间显示。手机和电脑是否收到，请分别在微信里核对。",
                details=[notice_line(r) for r in recent],
                links=[dict(target="wechat", label="查看微信直聊")],
            )
        details.append("这个连接还没有主动提醒的发送记录。测试消息和回复单独计算。")
    if topic == "categories":
        return reply(
            tips[state["status"]],
            details=details,
            links=[dict(target="butler", label="选择微信消息"), dict(target="wechat", label="查看微信直聊")],
        )
    return reply(tips[state["status"]], details=details, links=[dict(target="wechat", label="查看微信直聊")])


def key(db, error, *, create=False):
    folder = Path(db.execute("PRAGMA database_list").fetchone()[2]).parent
    return source_sync.cipher(folder / "butler-weixin.key", error, create=create)


def active(db, uid, binding):
    if not enabled(uid):
        return None
    return db.execute(
        "SELECT * FROM butler_wechat WHERE user_id=? AND binding=? AND status!=?", (uid, binding, "expired")
    ).fetchone()


def ensure(db, uid, binding, error):
    if not active(db, uid, binding):
        raise error(409, "微信连接已经变化。")


def load(db, row, error):
    try:
        secret = json.loads(key(db, error).decrypt(row["encrypted"]))
    except (InvalidToken, ValueError):
        raise error(503, "请重新连接微信。") from None
    if secret.get("owner") != row["user_id"] or secret.get("binding") != row["binding"]:
        raise error(409, "微信连接已变化。")
    return secret


def persist(db, secret, error, *, status=None):
    args = [key(db, error).encrypt(encode(secret).encode()), status, secret["owner"], secret["binding"]]
    db.execute(
        "UPDATE butler_wechat SET encrypted=?,status=coalesce(?,status) WHERE user_id=? AND binding=?", args
    )


def probe(db, uid, body, guard, error):
    """Only a deliberate click sends this fixed message to this account's own linked chat."""
    db.execute("BEGIN IMMEDIATE")
    guard(db)
    state = status(db, uid)
    if state["status"] != "connected" or state["tag"] != body.get("tag"):
        raise error(409, "微信连接已变化。请刷新连接状态后再测试。")
    if state.get("probeStatus") == "queued":
        db.commit()
        return dict(status="queued")
    now = time.time()
    if state.get("probeAt", 0) > now - 60:
        raise error(429, "刚刚已发送测试，请稍后再试。")
    stamp = datetime.fromtimestamp(now, TZ).strftime("%m月%d日 %H:%M")
    message = reply(
        f"牛马管家 · 微信直聊测试（{stamp}）\n请看手机和电脑上的对话里是否都有这条消息。", "event"
    )
    mid = save_message(db, uid, "web", message, send=True, expires=now + 300)
    db.execute("UPDATE butler_wechat SET probe_id=?,probe_accepted=0 WHERE user_id=?", (mid, uid))
    db.commit()
    WAKE.set()
    return dict(status="queued")


def pair(db, uid, session, body, guard, error):
    """One live QR per owner. Recheck the ticket *after* each network request."""
    engine.validate(body, "pair", error)
    if uid != body["owner"]:
        raise error(409, "账号已变化。")
    op = body["operation"]
    ticket = body.get("ticket")

    def current():
        # Rechecked in the transaction committing the binding. A password
        # change can keep this web session alive while revoking its old QR.
        return (
            db.execute(
                "SELECT 1 FROM butler_accounts WHERE user_id=? AND pair_key=?", (uid, digest(ticket))
            ).fetchone()
            is not None
        )

    with account_lock(uid):
        guard(db)
        if op == "probe":
            return probe(db, uid, body, guard, error)
        if op == "start" and enabled(uid):
            ticket = token()
            db.execute("BEGIN IMMEDIATE")
            guard(db)
            account(db, uid)
            db.execute("UPDATE butler_accounts SET pair_key=? WHERE user_id=?", (digest(ticket), uid))
            db.commit()
        with _PAIR_LOCK:
            for code, entry in list(_PAIRS.items()):
                if entry.expires < time.monotonic() or (entry.uid == uid and op in ("start", "unlink")):
                    del _PAIRS[code]
            if op == "start" and enabled(uid):
                entry = Pairing(uid, digest(session), "")
                _PAIRS[ticket] = entry
            elif op in ("poll", "cancel"):
                entry = _PAIRS.get(ticket)
                if not entry or entry.uid != uid or entry.session != digest(session):
                    return dict(status="expired")
                if op == "cancel" or not current():
                    del _PAIRS[ticket]
                    return dict(status="expired")
        if op == "unlink":
            db.execute("BEGIN IMMEDIATE")
            guard(db)
            invalidate_channel(db, uid)
            db.commit()
            return dict(status="unlinked")
        if not enabled(uid):
            raise error(503, "当前环境未启用微信直聊。")
    if not entry.poll.acquire(blocking=False):
        return dict(status="wait")
    try:
        if op == "start":
            data = ilink.start()
            if not isinstance(data.get("qrcode"), str) or not data["qrcode"]:
                raise ilink.Unavailable()
            qr = ilink.qr_image(data.get("qrcode_img_content"))
        else:
            result = ilink.poll(entry.host, entry.qr, body.get("code"))
        with account_lock(uid):
            guard(db)
            with _PAIR_LOCK:
                if _PAIRS.get(ticket) is not entry or entry.expires < time.monotonic() or not current():
                    _PAIRS.pop(ticket, None)
                    return dict(status="expired")
                if op == "start":
                    entry.qr = data["qrcode"]
                    return dict(ticket=ticket, status="wait", qr=qr)
                state = result.get("status")
                if state == "scaned_but_redirect":
                    host = result.get("redirect_host")
                    if not isinstance(host, str):
                        raise ilink.Unavailable()
                    entry.host = ilink.base("https://" + host)
                    return dict(status="scaned")
                if state in ("scaned", "wait", "need_verifycode"):
                    return dict(status=state)
                del _PAIRS[ticket]
            if state == "binded_redirect" and status(db, uid)["status"] == "connected":
                return dict(status="confirmed")
            if state != "confirmed":
                return dict(status="expired")
            peer, bot, auth = (result.get(k) for k in ("ilink_user_id", "ilink_bot_id", "bot_token"))
            if not all(isinstance(s, str) and s.strip() for s in (peer, bot, auth)):
                raise ilink.Unavailable()
            binding = token()
            secret = dict(
                owner=uid,
                binding=binding,
                base=ilink.base(result.get("baseurl") or entry.host),
                peer=peer,
                bot=bot,
                token=auth,
            )
            db.execute("BEGIN IMMEDIATE")
            guard(db)
            if not current():
                db.rollback()
                return dict(status="expired")
            existing = db.execute("SELECT peer_hash FROM butler_wechat WHERE user_id=?", (uid,)).fetchone()
            if existing and existing[0] != digest(peer):
                raise error(409, "需要先断开原微信，才能连接另一个微信。")
            invalidate_channel(db, uid, preserve_context=True)
            encrypted = key(db, error, create=True).encrypt(encode(secret).encode())
            db.execute(
                """INSERT INTO butler_wechat(user_id,binding,peer_hash,bot_hash,encrypted,status,bound)
                          VALUES(?,?,?,?,?,?,?)""",
                (uid, binding, digest(peer), digest(bot), encrypted, "connected", time.time()),
            )
            save_message(
                db, uid, "system", reply("微信已连接。你可以直接在微信对话里问我“今天要做什么”。", "event")
            )
            db.commit()
        WAKE.set()
        return dict(status="confirmed")
    except sqlite3.IntegrityError:
        db.rollback()
        raise error(409, "这个微信已有连接。请先在原账号解除绑定。") from None
    except (ilink.Unavailable, TimeoutError):
        with _PAIR_LOCK:
            _PAIRS.pop(ticket, None)
        raise error(503, "微信暂时没有返回有效连接，请稍后再试。") from None
    finally:
        entry.poll.release()


def link(target, *, date=None, task_id=None, focus=None, record=None):
    site = os.environ.get("NIUMA_BUTLER_SITE", "").rstrip("/")
    if not site:
        return ""
    url = urlsplit(site)
    if url.scheme != "https" or not url.hostname or url.query or url.fragment or url.username:
        return ""
    params = {"butler": target}
    if date:
        params["date"] = date
    if task_id:
        params["task"] = task_id
    if target == "history" and focus in ("text", "teaching", "mail", "public") and record:
        params.update(focus=focus, record=record)
    return site + "/?" + urlencode(params)


def pages(payload):
    """Fit long receipts into readable replies. Keep each numbered row together."""
    lines = [payload["text"]]
    items = payload.get("items", [])
    if (
        payload.get("kind") == "done"
        and len(items) == 1
        and payload.get("gesture") == "calendar"
        and f"《{items[0]['title']}》" in lines[0]
        and "→" in lines[0]
    ):
        items = []
    for i, t in enumerate(items, 1):
        due = " ".join(filter(None, [t.get("date"), t.get("time")]))
        due = t.get("dateChange") or (f"截止 {due}" if due else "")
        lines.append(
            f"{i}. " + " · ".join(filter(None, [t.get("course"), t.get("title"), due, t.get("annotation")]))
        )
    lines.extend(payload.get("details", []))
    parts = []
    page = ""
    for line in lines:
        if len(page) + len(line) + 1 > 1050 and page:
            parts.append(page)
            page = ""
        while len(line) > 1050:
            parts.append(line[:1050])
            line = line[1050:]
        page = page + "\n" + line if page else line
    return [*parts, page]


def page_text(parts, number):
    if len(parts) == 1:
        return parts[0]
    return f"明细 {number}/{len(parts)}\n" + parts[number - 1]


def more_details(turn, number):
    mid = turn.context.get("detailSource")
    args = [turn.uid]
    query = "SELECT id,payload,inverse FROM butler_messages WHERE user_id=? AND json_extract(payload,'$.role')='assistant'"
    if mid:
        query += " AND id=?"
        args.append(mid)
    row = turn.db.execute(query + " ORDER BY id DESC LIMIT 1", args).fetchone()
    if not row:
        return reply("没有可查看的上一条明细。")
    previous = json.loads(row["payload"])
    parts = pages(previous)
    turn.context["detailSource"] = row["id"]
    if number < 1 or number > len(parts):
        return reply(f"这条消息只有 {len(parts)} 页。", suggestions=["明细1"])
    buttons = [f"明细{number + 1}"] if number < len(parts) else previous.get("suggestions", [])
    if number == len(parts) and row["inverse"]:
        buttons = ["撤回", *buttons[:1]]
    return reply(
        page_text(parts, number),
        suggestions=buttons,
        links=previous.get("links") if number == len(parts) else [],
    )


def render(payload, can_undo=False):
    parts = pages(payload)
    if len(parts) > 1 and payload["text"].startswith("明细 ") and payload["kind"] == "answer":
        # A requested page already includes its heading.
        parts = [payload["text"]]
    if len(parts) > 1:
        return page_text(parts, 1) + "\n回复“明细2”继续查看。"
    suffix = []
    for dest in payload.get("links", [])[:2]:
        url = link(
            dest["target"],
            date=dest.get("date"),
            task_id=dest.get("taskId"),
            focus=dest.get("focus"),
            record=dest.get("record"),
        )
        suffix.append(dest["label"] + " " + url if url else "网页 → " + dest["label"])
    suggestions = payload.get("suggestions", [])[:3]
    if can_undo:
        suggestions = ["撤回", *suggestions[:1]]
    if suggestions:
        suffix.append("可回复　" + " / ".join(suggestions))
    return "\n".join([parts[0], *suffix])


def reference_key(binding, value):
    # iLink returns uint64 as either a JSON integer or a decimal string.
    # Never pass it through a float, a browser or SQLite's signed int64.
    if type(value) not in (int, str):
        return None
    raw = str(value).strip()
    if not (0 < len(raw) <= 20 and raw.isascii() and raw.isdecimal() and 0 < int(raw) < 2**64):
        return None
    return digest([binding, str(int(raw))])


def resolve_reference(db, uid, binding, ref):
    """Only a whole, unambiguous message previously sent on this binding can supply context."""
    if not isinstance(ref, dict) or ref.get("partial_text") is not None:
        return None
    nested = ref.get("message_item")
    if nested is not None and not isinstance(nested, dict):
        return None
    nested_id = (nested or {}).get("msg_id")
    key = reference_key(binding, ref.get("svr_id") or nested_id)
    if not key or nested_id and reference_key(binding, nested_id) != key:
        return None
    matches = db.execute(
        "SELECT id FROM butler_messages WHERE user_id=? AND wechat_ref=? LIMIT 2", (uid, key)
    ).fetchall()
    return matches[0][0] if len(matches) == 1 else None


def inbound(db, row, message, error):
    """A QR-bound peer, a complete direct message and a stable platform id are mandatory."""
    uid, binding = row["user_id"], row["binding"]
    identity = message.get("message_id") or message.get("client_id")
    if (
        type(identity) not in (str, int)
        or not identity
        or message.get("message_type") != 1
        or message.get("message_state", 2) != 2
        or message.get("group_id")
        or message.get("delete_time_ms")
    ):
        return
    secret = load(db, row, error)
    if message.get("from_user_id") != secret["peer"] or message.get("to_user_id") not in (
        None,
        "",
        secret["bot"],
    ):
        return
    try:
        created = int(message.get("create_time_ms") or 0)
    except (TypeError, ValueError, OverflowError):
        return
    if created and created < int(row["bound"] * 1000) - 30000:
        return
    # The same platform message may reappear with a fresh cursor on re-pair.
    turn_id = digest([row["bot_hash"], row["peer_hash"], str(identity)])
    if db.execute("SELECT 1 FROM butler_receipts WHERE user_id=? AND turn_id=?", (uid, turn_id)).fetchone():
        return
    items = message.get("item_list") or []
    texts = []
    files = []
    issue = ""
    if not isinstance(items, list) or len(items) > 30:
        items = []
        issue = "这条消息包含太多内容，请分开发送。"
    references = [value["ref_msg"] for value in items if isinstance(value, dict) and "ref_msg" in value]
    if references and (len(items) != 1 or items[0].get("type") not in (1, 3)):
        items = []
        issue = "请只引用一条完整的管家消息，用文字告诉我要办什么。附件请单独发送。"
    for value in items:
        if not isinstance(value, dict):
            issue = "这条消息我没读懂，请重新发一次。"
            break
        kind = value.get("type")
        if kind in (1, 3):
            part = value.get("text_item" if kind == 1 else "voice_item")
            if (
                not isinstance(part, dict)
                or not isinstance(part.get("text"), str)
                or not part["text"].strip()
            ):
                issue = "没有读到文字。可以重新发一条文字消息。"
                break
            texts.append(part["text"])
        elif kind in (2, 4) and len(files) < 10 and manual_materials.enabled():
            try:
                files.append(ilink.download(value, wechat_media.MAX_ASSET))
            except (ilink.Unavailable, TimeoutError):
                issue = "微信附件没能下载，请重发一次或在网页上传。"
                break
        else:
            issue = "这条消息我还读不了。请直接发文字，或在已启用文件识别的环境里发送图片、PDF、DOCX。"
            break
    text = "\n".join(texts).strip()
    if len(text) > 4000:
        issue = "这段话超过了 4000 字，请分开发送。"
    if not text and not files and not issue:
        return

    def guard(conn):
        ensure(conn, uid, binding, error)

    with account_lock(uid):
        db.execute("BEGIN IMMEDIATE")
        guard(db)
        if db.execute(
            "SELECT 1 FROM butler_receipts WHERE user_id=? AND turn_id=?", (uid, turn_id)
        ).fetchone():
            db.rollback()
            return
        secret = load(db, active(db, uid, binding), error)
        if isinstance(message.get("context_token"), str) and message["context_token"]:
            secret["context"] = message["context_token"]
        persist(db, secret, error, status="connected")
        db.execute(
            "UPDATE butler_wechat SET last_received=? WHERE user_id=? AND binding=?",
            (time.time(), uid, binding),
        )
        body = dict(owner=uid, turnId=turn_id, text=text, revision=account(db, uid)["revision"])
        if references and not issue:
            mid = resolve_reference(db, uid, binding, references[0])
            if mid is None:
                issue = "我没能核对这条引用，没有做改动。请重新查询任务，或直接告诉我任务名。"
            else:
                body["replyTo"] = mid
        if created:
            # A delayed confirmation cannot approve a newer question on the web.
            latest = db.execute(
                "SELECT created,payload FROM butler_messages WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,)
            ).fetchone()
            if (
                latest
                and created + 1000 < int(latest["created"] * 1000)
                and json.loads(latest["payload"])["channel"] != "wechat"
            ):
                issue = "这条微信发出后，另一端的对话已经变化。请看过最新消息后再说一次。"
        if files and not issue and any(name.casefold().endswith(".xls") for name, _ in files):
            if len(files) != 1 or len(files[0][1]) > timetable.MAX_FILE:
                issue = "请单独发一份不超过 512 KB 的 XLS 课表。"
            else:
                body["timetable"] = base64.b64encode(files[0][1]).decode("ascii")
            files = []
        if files and not issue:
            path = Path(db.execute("PRAGMA database_list").fetchone()[2])
            try:
                refs = [
                    wechat_media.store_asset(
                        db, uid, path.parent, path, name, data, manual=True, in_transaction=True
                    )[1]["file_ref"]
                    for name, data in files
                ]
                body["files"] = list(dict.fromkeys(refs))
            except wechat_media.MediaError as exc:
                issue = exc.message
        if issue:
            db.execute(
                "INSERT INTO butler_receipts VALUES(?,?,?,?)",
                (uid, turn_id, digest(str(identity)), time.time()),
            )
            save_message(db, uid, "wechat", reply(issue, "error"), send=True)
            db.execute("UPDATE butler_accounts SET context='{}',revision=? WHERE user_id=?", (token(), uid))
            db.commit()
        else:
            engine.execute(db, uid, body, error, channel="wechat", guard=guard)
    WAKE.set()


def set_status(db, uid, binding, value):
    result = db.execute(
        """UPDATE butler_wechat SET status=? WHERE user_id=? AND binding=?
                         AND status!=? AND status!='expired'""",
        (value, uid, binding, value),
    )
    if result.rowcount and value == "expired":
        # A renewed authorization always has a new binding. These messages
        # cannot be sent again and must not continue showing as queued.
        db.execute("DELETE FROM butler_outbox WHERE user_id=? AND binding=?", (uid, binding))
    if result.rowcount and value in ("expired", "blocked"):
        msg = (
            "微信连接已过期，请重新扫码。"
            if value == "expired"
            else "微信暂时未接受消息。提醒已保存在这里，可以给管家发条微信再试。"
        )
        save_message(
            db,
            uid,
            "system",
            reply(msg, "event", gesture="explain", links=[dict(target="wechat", label="查看微信连接")]),
        )
    db.commit()


def receive(path, uid, binding, error):
    with connect(path) as db:
        row = active(db, uid, binding)
        if not row:
            return False
        secret = load(db, row, error)
    # Do not hold a database transaction or user lock during a long poll.
    data = ilink.updates(secret)
    if not isinstance(data.get("msgs") or [], list):
        raise ilink.Unavailable()
    with connect(path) as db:
        for message in data.get("msgs") or []:
            row = active(db, uid, binding)
            if not row:
                return False
            if isinstance(message, dict):
                inbound(db, row, message, error)
        cursor = data.get("get_updates_buf")
        if isinstance(cursor, str) and cursor and cursor != secret.get("cursor"):
            db.execute("BEGIN IMMEDIATE")
            row = active(db, uid, binding)
            if not row:
                return False
            secret = load(db, row, error)
            secret["cursor"] = cursor
            persist(db, secret, error)
        db.execute(
            """UPDATE butler_wechat SET status='connected' WHERE user_id=?
                       AND binding=? AND status='retrying'""",
            (uid, binding),
        )
    return True


def listen(path, uid, binding, error, stop):
    # Announce the channel lifecycle to iLink. This does not send chat messages,
    # renew permissions or manufacture user activity.
    try:
        with connect(path) as db:
            row = active(db, uid, binding)
            if not row:
                return
            secret = load(db, row, error)
        ilink.notify(secret, "start")
    except (ilink.Unavailable, TimeoutError, error, sqlite3.Error):
        pass
    delay = 2
    while enabled(uid) and not stop.is_set():
        try:
            if not receive(path, uid, binding, error):
                return
            delay = 2
            stop.wait(0.3)
        except TimeoutError:
            stop.wait(0.3)
            continue
        except ilink.Expired:
            with connect(path) as db:
                set_status(db, uid, binding, "expired")
            return
        except (
            ilink.Unavailable,
            sqlite3.Error,
            error,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            OverflowError,
        ):
            with connect(path) as db:
                if not active(db, uid, binding):
                    return
                db.execute(
                    """UPDATE butler_wechat SET status='retrying' WHERE user_id=?
                              AND binding=? AND status='connected'""",
                    (uid, binding),
                )
            stop.wait(delay)
            delay = min(120, delay * 2)


def reconcile(path, error, threads, stop):
    if not enabled():
        return
    with connect(path) as db:
        rows = db.execute("SELECT user_id,binding FROM butler_wechat WHERE status!='expired'").fetchall()
    for binding, thread in list(threads.items()):
        if not thread.is_alive():
            del threads[binding]
    for uid, binding in rows:
        if binding not in threads and enabled(uid):
            thread = threading.Thread(
                target=listen, args=(path, uid, binding, error, stop), daemon=True, name="niuma-weixin"
            )
            threads[binding] = thread
            thread.start()


def ready(db):
    """Oldest eligible entry per account. Preserve order across retries."""
    now = time.time()
    if db.execute("SELECT 1 FROM butler_outbox WHERE expires<=? LIMIT 1", (now,)).fetchone():
        db.execute("DELETE FROM butler_outbox WHERE expires<=?", (now,))
    entries = db.execute(
        """SELECT o.* FROM butler_outbox o JOIN butler_wechat w ON w.user_id=o.user_id
                         AND w.binding=o.binding WHERE w.status NOT IN ('expired','blocked') AND o.retry_at<=?
                         AND NOT EXISTS (SELECT 1 FROM butler_outbox x WHERE x.user_id=o.user_id
                                         AND x.message_id<o.message_id)
                         ORDER BY o.retry_at,o.message_id""",
        (now,),
    ).fetchall()
    return [row for row in entries if enabled(row["user_id"])][:8]


def dispatch(path, error, workers):
    """One coordinator per API. A slow platform response must not stall other users."""

    def send_one(entry):
        try:
            deliver(path, error, entry)
        except (sqlite3.Error, OSError, error, ValueError):
            print('{"event":"butler_weixin_deferred"}', flush=True)
        finally:
            WAKE.set()

    for uid, worker in list(workers.items()):
        if not worker.is_alive():
            del workers[uid]
    if len(workers) >= 4 or not enabled():
        return
    with connect(path) as db:
        entries = ready(db)
    for entry in entries:
        uid = entry["user_id"]
        if uid in workers:
            continue
        worker = threading.Thread(target=send_one, args=(entry,), daemon=True, name="niuma-weixin-send")
        workers[uid] = worker
        worker.start()
        if len(workers) >= 4:
            break


def delivery_text(db, uid, message, now):
    """Never deliver an obsolete prompt or silently change the meaning of a numbered reply."""
    payload = json.loads(message["payload"])
    rows = payload.get("items", [])
    if message["condition_json"]:
        # One-shot rules are already consumed. The queue keeps just the predicate,
        # never a second copy of the message or a reschedulable rule.
        condition = json.loads(message["condition_json"])
        tasks = task_operations.workspace(db, uid)["value"] if condition["kind"] == "tasks" else []
        result = events.condition_result(db, uid, tasks, now, condition)
        if (
            result is None
            or (condition.get("report") and not payload["text"].endswith(result["headline"]))
            or result.get("details", []) != payload.get("details", [])
            or [item(t) for t in result.get("rows", [])] != rows
        ):
            return None
    elif payload["channel"] == "system" and payload.get("gesture") == "remind" and rows:
        current = {t["id"]: t for t in task_operations.workspace(db, uid)["value"]}
        kept = [prior for prior in rows if prior["id"] in current and item(current[prior["id"]]) == prior]
        if not kept:
            return None
        if len(kept) != len(rows):
            payload = dict(payload, text=f"还有 {len(kept)} 项任务快截止了。", items=kept)
    return render(payload, bool(message["inverse"]))


def deliver(path, error, entry=None):
    """Retry transient failures with a stable client id. Check the binding again after queueing."""
    if not enabled():
        return False
    with connect(path) as db:
        if entry is None:
            entries = ready(db)
            if not entries:
                return False
            entry = entries[0]
        uid, binding, mid = entry["user_id"], entry["binding"], entry["message_id"]
        db.commit()
        # Keep the send ordered, but leave the conversation usable during a
        # slow platform call. Re-read the binding before applying its result.
        with account_lock(("sender", uid)):
            return send_entry(db, uid, binding, mid, error)


def send_entry(db, uid, binding, mid, error):
    with account_lock(uid):
        row = active(db, uid, binding)
        now = time.time()
        message = db.execute(
            """SELECT m.payload,m.inverse,o.attempts,o.purpose,o.condition_json FROM butler_outbox o JOIN butler_messages m
                              ON m.id=o.message_id AND m.user_id=o.user_id WHERE o.user_id=?
                              AND o.binding=? AND o.message_id=? AND o.expires>? AND o.retry_at<=?""",
            (uid, binding, mid, now, now),
        ).fetchone()
        if not row or row["status"] == "blocked" or not message:
            return True
        try:
            secret = load(db, row, error)
        except error:
            # A lost key must not block delivery to other accounts.
            set_status(db, uid, binding, "expired")
            return True
        # A proactive retry must respect quiet hours even when it was first
        # queued earlier. Replies to the user's own questions still go through.
        local_time = datetime.fromtimestamp(now, TZ)
        purpose = message["purpose"]
        prefs = preferences(account(db, uid))
        skip = purpose and (not delivery.enabled(prefs, purpose) or muted(prefs, local_time))
        text = None if skip else delivery_text(db, uid, message, local_time)
        if not text:
            db.execute(
                "DELETE FROM butler_outbox WHERE user_id=? AND binding=? AND message_id=?",
                (uid, binding, mid),
            )
            return True
    try:
        receipt = ilink.send(secret, "niuma-" + digest([binding, mid])[:32], text)
        result = "connected"
    except ilink.Expired:
        result = "expired"
    except ilink.Rejected:
        result = "blocked"
    except (ilink.Unavailable, TimeoutError):
        result = "retrying"
    with account_lock(uid):
        db.execute("BEGIN IMMEDIATE")
        current = active(db, uid, binding)
        if (
            not current
            or not db.execute(
                "SELECT 1 FROM butler_outbox WHERE user_id=? AND binding=? AND message_id=?",
                (uid, binding, mid),
            ).fetchone()
        ):
            return True
        if result == "connected":
            accepted = time.time()
            payload = json.loads(message["payload"])
            reference = None
            # Don't bind a shortened, stale-filtered or paginated list to the original numbering.
            if (
                isinstance(receipt, dict)
                and len(pages(payload)) == 1
                and text == render(payload, bool(message["inverse"]))
            ):
                reference = reference_key(binding, receipt.get("message_id"))
            # Capture the interval at the attempt, not ACK time. An inbound
            # message can arrive while the platform is still handling the send.
            prior = row["last_received"]
            silence = max(0, int(now - prior)) if prior is not None else -1
            db.execute(
                """UPDATE butler_messages SET wechat_ack=?,wechat_ref=?,
                    wechat_silence=CASE WHEN wechat_silence IS NOT NULL THEN ? END
                    WHERE user_id=? AND id=?""",
                (accepted, reference, silence, uid, mid),
            )
            db.execute(
                "DELETE FROM butler_outbox WHERE user_id=? AND binding=? AND message_id=?",
                (uid, binding, mid),
            )
            db.execute(
                """UPDATE butler_wechat SET last_accepted=?,
                        probe_accepted=CASE WHEN probe_id=? THEN 1 ELSE probe_accepted END
                        WHERE user_id=? AND binding=?""",
                (accepted, mid, uid, binding),
            )
        elif result == "retrying":
            wait = min(600, 5 * 2 ** min(message["attempts"], 7))
            db.execute(
                "UPDATE butler_outbox SET attempts=attempts+1,retry_at=? WHERE user_id=? AND message_id=?",
                (time.time() + wait, uid, mid),
            )
            if message["attempts"] < 3:
                return True
        elif result == "blocked" and current["last_received"] != row["last_received"]:
            # The user has already reopened the thread. The next attempt can
            # use the newly received context instead of blocking that answer.
            return True
        set_status(db, uid, binding, result)
    return True
