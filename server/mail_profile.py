"""Account-wide preference revisions, selected by IMAP arrival time for normal sync."""
import json
import time

from contracts import mail_import as spec
if __package__:
    from . import mail_store as store
else:
    import mail_store as store


def empty():
    return dict(identity=dict(stage=None, entry_year=None, department=None), types=dict(spec.DEFAULTS), notes="")


def merge(previous, patch):
    identity, types = patch.get("identity", {}), patch.get("types", {})
    if (not isinstance(identity, dict) or identity.keys() - previous["identity"].keys()
            or not isinstance(types, dict) or types.keys() - spec.DEFAULTS.keys()
            or any(type(v) is not bool for v in types.values())):
        raise store.MailError("invalid_request")
    identity = previous["identity"] | identity
    stage, year, dept = (identity[k] for k in ("stage", "entry_year", "department"))
    notes = patch.get("notes", previous["notes"])
    if (stage not in (None, "undergraduate", "master", "phd", "other")
            or year is not None and (type(year) is not int or not 2000 <= year <= 2100)
            or dept is not None and (not isinstance(dept, str) or len(dept) > 40)
            or not isinstance(notes, str) or len(notes) > 300):
        raise store.MailError("invalid_request")
    return dict(identity=identity, types=previous["types"] | types, notes=notes)


def get(db, uid, at=None):
    row = db.execute("""SELECT profile,consent,changed FROM mail_profiles WHERE user_id=? AND effective<=?
        ORDER BY effective DESC LIMIT 1""", (uid, float("inf") if at is None else at)).fetchone()
    return dict(json.loads(row[0]) if row else empty(), contract_version=spec.VERSION,
                consent_version=row[1] if row else None, updated_at=store.timestamp(row[2]) if row else None)


def save(db, uid, body):
    if body.get("consent_version") != spec.CONSENT:
        raise store.MailError("consent_required")
    if body.keys() - {"identity", "types", "notes", "consent_version"}:
        raise store.MailError("invalid_request")
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    previous = get(db, uid)
    profile = merge(previous, body)
    now = time.time()
    db.execute("""INSERT INTO mail_profiles VALUES(?,?,?,?,?) ON CONFLICT(user_id,effective)
        DO UPDATE SET profile=excluded.profile,consent=excluded.consent,changed=excluded.changed""",
        (uid, now, json.dumps(profile), spec.CONSENT, now))
    return get(db, uid)


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mail_profiles(user_id TEXT NOT NULL,effective REAL NOT NULL,
        profile TEXT NOT NULL,consent TEXT,changed REAL,PRIMARY KEY(user_id,effective))""")
    if not any(r[1] == "categories" for r in db.execute("PRAGMA table_info(mail_accounts)")):
        return
    mapping = {"course_admin": ("course_work", "course_change", "result"), "activity": ("talk", "activity", "recruit"),
               "school_admin": ("admin",), "code_platform": ("code_platform",), "promotion": ("digest",)}
    owners = {}
    for uid, settings, consent, changed in db.execute(
            "SELECT user_id,categories,consent_version,consented_at FROM mail_accounts ORDER BY consented_at"):
        enabled = owners.get(uid, (set(),))[0]
        old = json.loads(settings)
        for group, kinds in mapping.items():
            if old.get(group, "recognize" if group in ("course_admin", "activity", "school_admin") else "ignore") == "recognize":
                enabled.update(kinds)
        owners[uid] = enabled, consent, changed
    for uid, (enabled, consent, changed) in owners.items():
        profile = empty()
        profile["types"].update({kind: kind in enabled for kinds in mapping.values() for kind in kinds})
        db.execute("INSERT INTO mail_profiles VALUES(?,0,?,?,?)", (uid, json.dumps(profile), consent, changed))
    db.execute("ALTER TABLE mail_accounts DROP COLUMN categories")
