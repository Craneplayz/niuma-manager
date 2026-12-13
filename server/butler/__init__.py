"""Authenticated web endpoint and lifecycle for the shared 牛马管家 service."""

import os
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlsplit

from . import engine, events, store, weixin
from .focus_alerts import focus_changed as focus_changed
from .store import initialize as initialize, invalidate_channel as invalidate_channel


def enabled():
    default = "1" if os.environ.get("NIUMA_ENVIRONMENT", "development") == "development" else "0"
    return os.environ.get("NIUMA_ENABLE_BUTLER", default) == "1"


def route(handler, db, uid, session, path, body, error):
    if not path.startswith("/api/butler"):
        return False
    if not enabled():
        raise error(404, "当前环境未开启牛马管家。")

    def guard(conn):
        user, current = handler.user(conn)
        if current != session or user["id"] != uid:
            raise error(401, "请重新登录。")

    if handler.command == "GET" and path == "/api/butler":
        params = parse_qs(urlsplit(handler.path).query)
        if params.get("owner", [uid])[0] != uid:
            raise error(409, "账号已切换，请刷新。")
        # Initialize outside a deferred read transaction. Two devices can
        # request their first snapshot at the same time.
        store.account(db, uid)
        db.commit()
        db.execute("BEGIN")
        guard(db)
        row = store.account(db, uid)
        if params.get("revision") == [row["revision"]]:
            latest = (
                db.execute("SELECT max(id) FROM butler_messages WHERE user_id=?", (uid,)).fetchone()[0] or 0
            )
            if (
                params.get("cursor") == [str(latest)]
                and params.get("wechat") == [weixin.status(db, uid)["tag"]]
                and params.get("seen") == [str(row["seen"])]
                and not db.execute("SELECT 1 FROM butler_jobs WHERE user_id=?", (uid,)).fetchone()
            ):
                handler.reply(200, dict(owner=uid, unchanged=True))
                return True
        state = store.read_state(db, uid)
    elif handler.command == "POST" and path in ("/api/butler/open", "/api/butler/seen"):
        if isinstance(body, dict) and body.get("owner", uid) != uid:
            raise error(409, "账号已切换，请刷新后再试。")
        engine.validate(body, path.rsplit("/", 1)[-1], error)
        with store.account_lock(uid):
            db.execute("BEGIN IMMEDIATE")
            guard(db)
            store.account(db, uid)
            if path.endswith("/open"):
                events.tick(db, uid, opened=True)
            else:
                cursor = body.get("cursor")
                db.execute(
                    """UPDATE butler_accounts SET seen=max(seen,coalesce((SELECT max(id) FROM butler_messages
                              WHERE user_id=? AND id<=?),0)) WHERE user_id=?""",
                    (uid, cursor, uid),
                )
            state = store.read_state(db, uid)
            db.commit()
    elif handler.command == "POST" and path in ("/api/butler/turn", "/api/butler/change"):
        state = engine.execute(db, uid, body, error, guard=guard, kind=path.rsplit("/", 1)[-1])
    elif handler.command == "POST" and path == "/api/butler/wechat":
        state = weixin.pair(db, uid, session, body, guard, error)
    else:
        raise error(404, "管家操作不存在。")
    handler.reply(200, state)
    return True


def check_accounts(path):
    with store.connect(path) as db:
        rows = db.execute(
            """SELECT a.user_id FROM butler_accounts a JOIN users u ON a.user_id=u.id
                           WHERE last_tick<=? OR EXISTS (SELECT 1 FROM butler_jobs j WHERE j.user_id=a.user_id)
                           ORDER BY last_tick""",
            (time.time() - 20,),
        ).fetchall()
    for row in rows:
        uid = row[0]
        lock = store.account_lock(uid)
        if not lock.acquire(blocking=False):
            continue
        try:
            with store.connect(path) as db:
                if db.execute("SELECT 1 FROM butler_accounts WHERE user_id=?", (uid,)).fetchone():
                    events.tick(db, uid)
        except (sqlite3.Error, KeyError, ValueError, TypeError, OverflowError):
            print('{"event":"butler_check_deferred"}', flush=True)
        finally:
            lock.release()


def start_worker(path, error):
    stop = threading.Event()

    def checks():
        while not stop.is_set():
            try:
                check_accounts(path)
            except sqlite3.Error:
                print('{"event":"butler_store_busy"}', flush=True)
            stop.wait(4)

    def messages():
        threads = {}
        senders = {}
        while not stop.is_set():
            weixin.WAKE.clear()
            try:
                weixin.reconcile(path, error, threads, stop)
                weixin.dispatch(path, error, senders)
            except (sqlite3.Error, OSError, error):
                print('{"event":"butler_weixin_deferred"}', flush=True)
            weixin.WAKE.wait(2)

    if enabled():
        threading.Thread(target=checks, name="niuma-butler", daemon=True).start()
        if weixin.enabled():
            threading.Thread(target=messages, name="niuma-butler-messages", daemon=True).start()
    return stop
