"""
crm_migrate.py — повторно безопасная миграция источников в crm.db (read-only).

Портировано из /root/house_bot/crm_migrate.py.
Все источники (contacts.db, users.db, catalog_users.db, brain.db, partners.db,
lead_metrics.db) открываются в режиме mode=ro — скрипт их не меняет и не удаляет.

Порядок важен: сначала источники с телефонами (contacts.db), потом источники с
tg_chat_id, чтобы дедупликация в crm_api.upsert_person шла по приоритету
(phone -> tg_chat_id -> email -> username).
"""
import os
import re
import sqlite3

try:
    from . import crm_api
except ImportError:  # pragma: no cover - direct script execution
    import crm_api  # type: ignore

BASE_DIR = os.environ.get("CRM_SOURCE_DIR", os.path.dirname(os.path.abspath(__file__)))

PARTNER_CATEGORIES = {"agent_ru", "agent_th", "agent_other", "developer", "mgmt_company_phuket"}
CLIENT_CATEGORIES = {"client_buy", "client_rent", "client_hot"}

BRAIN_STAGE_MAP = {
    "cold": "new",
    "qualifying": "qualified",
    "viewing": "viewing",
    "offer": "offer",
    "won": "won",
    "lost": "lost",
}

CATALOG_STATUS_MAP = {
    "new": "new",
}


def ro_conn(dbname, base_dir=None):
    path = os.path.join(base_dir or BASE_DIR, dbname)
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def parse_amount(text):
    if not text:
        return None
    digits = re.sub(r"[^\d.]", "", str(text))
    if not digits:
        return None
    try:
        return float(digits)
    except ValueError:
        return None


def migrate_contacts(crm, base_dir=None):
    src = ro_conn("contacts.db", base_dir=base_dir)
    rows = src.execute(
        "SELECT phone_e164, email, category, source, imported_at FROM contacts"
    ).fetchall()
    n = 0
    for r in rows:
        phone = crm_api.normalize_phone(r["phone_e164"])
        cat = r["category"] or ""
        role = "partner" if cat in PARTNER_CATEGORIES else ("client" if cat in CLIENT_CATEGORIES else None)
        crm_api.upsert_person(
            crm,
            phone_e164=phone,
            email=(r["email"] or None),
            source=f"contacts_db:{r['source'] or 'contacts'}:{cat or 'unclassified'}",
            role=role,
            first_seen=r["imported_at"],
        )
        n += 1
        if n % 1000 == 0:
            crm.commit()
    crm.commit()
    src.close()
    return n


def migrate_users_users(crm, base_dir=None):
    src = ro_conn("users.db", base_dir=base_dir)
    rows = src.execute("SELECT user_id, username, contact, last_seen FROM users").fetchall()
    n = 0
    for r in rows:
        pid = crm_api.upsert_person(
            crm,
            tg_chat_id=r["user_id"],
            tg_username=r["username"],
            phone_e164=crm_api.normalize_phone(r["contact"]),
            source="users_db.users",
            role="client",
            first_seen=r["last_seen"],
        )
        crm_api.add_touch(crm, pid, channel="sofia_bot", direction="in",
                          ts=r["last_seen"], payload_ref=f"users.db.users.user_id={r['user_id']}")
        n += 1
    crm.commit()
    src.close()
    return n


def migrate_users_leads(crm, base_dir=None):
    src = ro_conn("users.db", base_dir=base_dir)
    rows = src.execute(
        "SELECT id, user_id, username, service, name, phone, interest, budget, message, "
        "source, created_at, object_id FROM leads"
    ).fetchall()
    n = 0
    for r in rows:
        pid = crm_api.upsert_person(
            crm,
            tg_chat_id=r["user_id"],
            tg_username=r["username"],
            phone_e164=crm_api.normalize_phone(r["phone"]),
            source="users_db.leads",
            role="client",
            first_seen=r["created_at"],
        )
        crm_api.add_deal(
            crm, pid,
            service=r["service"] or r["interest"] or "unknown",
            stage="new",
            amount=parse_amount(r["budget"]),
            object_id=r["object_id"],
            created_at=r["created_at"],
        )
        crm_api.add_touch(crm, pid, channel=r["source"] or "sofia_bot", direction="in",
                          ts=r["created_at"], payload_ref=f"users.db.leads.id={r['id']}")
        n += 1
    crm.commit()
    src.close()
    return n


def migrate_users_partner_warmup(crm, base_dir=None):
    src = ro_conn("users.db", base_dir=base_dir)
    rows = src.execute(
        "SELECT chat_id, username, first_name, last_activity_at, invited_to_channel, created_at "
        "FROM partner_warmup"
    ).fetchall()
    n = 0
    for r in rows:
        pid = crm_api.upsert_person(
            crm,
            tg_chat_id=r["chat_id"],
            tg_username=r["username"],
            source="users_db.partner_warmup",
            role="partner",
            first_seen=r["created_at"],
        )
        if r["invited_to_channel"]:
            crm_api.add_touch(crm, pid, channel="partner_channel_invite", direction="out",
                              ts=r["last_activity_at"] or r["created_at"],
                              payload_ref=f"users.db.partner_warmup.chat_id={r['chat_id']}")
        n += 1
    crm.commit()
    src.close()
    return n


def migrate_users_warm_outreach(crm, base_dir=None):
    src = ro_conn("users.db", base_dir=base_dir)
    rows = src.execute(
        "SELECT contact_id, username, name, status, first_sent_at, replied_at FROM warm_outreach"
    ).fetchall()
    n = 0
    for r in rows:
        pid = crm_api.upsert_person(
            crm,
            tg_username=r["username"],
            source="users_db.warm_outreach",
            first_seen=r["first_sent_at"],
        )
        crm_api.add_touch(crm, pid, channel="warm_outreach", direction="out",
                          ts=r["first_sent_at"],
                          payload_ref=f"users.db.warm_outreach.contact_id={r['contact_id']}")
        if r["replied_at"]:
            crm_api.add_touch(crm, pid, channel="warm_outreach", direction="in",
                              ts=r["replied_at"],
                              payload_ref=f"users.db.warm_outreach.contact_id={r['contact_id']}")
        n += 1
    crm.commit()
    src.close()
    return n


def migrate_catalog_users(crm, base_dir=None):
    src = ro_conn("catalog_users.db", base_dir=base_dir)
    rows = src.execute(
        "SELECT id, tg_id, username, phone, email, role, self_selected_role, created_at FROM users"
    ).fetchall()
    id_to_tgid = {}
    n = 0
    for r in rows:
        role = r["self_selected_role"] or r["role"]
        crm_api.upsert_person(
            crm,
            tg_chat_id=r["tg_id"],
            tg_username=r["username"],
            phone_e164=crm_api.normalize_phone(r["phone"]),
            email=r["email"],
            source="catalog_users_db.users",
            role=role,
            first_seen=r["created_at"],
        )
        id_to_tgid[r["id"]] = r["tg_id"]
        n += 1
    crm.commit()

    req_rows = src.execute(
        "SELECT id, service_slug, user_id, contact, status, created_at FROM service_requests"
    ).fetchall()
    m = 0
    for r in req_rows:
        tg_id = id_to_tgid.get(r["user_id"])
        pid = crm_api.upsert_person(
            crm,
            tg_chat_id=tg_id,
            phone_e164=crm_api.normalize_phone(r["contact"]) if not tg_id else None,
            source="catalog_users_db.service_requests",
            first_seen=r["created_at"],
        )
        crm_api.add_deal(
            crm, pid,
            service=r["service_slug"],
            stage=CATALOG_STATUS_MAP.get(r["status"], r["status"] or "new"),
            created_at=r["created_at"],
        )
        crm_api.add_touch(crm, pid, channel="catalog", direction="in",
                          ts=r["created_at"], payload_ref=f"catalog_users.db.service_requests.id={r['id']}")
        m += 1
    crm.commit()

    log_rows = src.execute("SELECT id, ts, tg_id, action FROM access_log").fetchall()
    k = 0
    for r in log_rows:
        if not r["tg_id"]:
            continue
        pid = crm_api.upsert_person(crm, tg_chat_id=r["tg_id"], source="catalog_users_db.access_log")
        crm_api.add_touch(crm, pid, channel="catalog", direction="in",
                          ts=r["ts"], payload_ref=f"catalog_users.db.access_log.id={r['id']}; action={r['action']}")
        k += 1
    crm.commit()

    src.close()
    return n, m, k


def migrate_brain_profiles(crm, base_dir=None):
    src = ro_conn("brain.db", base_dir=base_dir)
    rows = src.execute(
        "SELECT chat_id, role, username, phone, stage, service, budget, created_at, last_msg_at "
        "FROM profiles"
    ).fetchall()
    n = 0
    for r in rows:
        pid = crm_api.upsert_person(
            crm,
            tg_chat_id=r["chat_id"],
            tg_username=r["username"],
            phone_e164=crm_api.normalize_phone(r["phone"]),
            source="brain_db.profiles",
            role=r["role"],
            first_seen=r["created_at"],
        )
        if r["service"]:
            crm_api.add_deal(
                crm, pid,
                service=r["service"],
                stage=BRAIN_STAGE_MAP.get(r["stage"], "new"),
                amount=parse_amount(r["budget"]),
                created_at=r["created_at"],
            )
        crm_api.add_touch(crm, pid, channel="brain_dialogue", direction="in",
                          ts=r["last_msg_at"] or r["created_at"],
                          payload_ref=f"brain.db.profiles.chat_id={r['chat_id']}")
        n += 1
    crm.commit()
    src.close()
    return n


def migrate_partners(crm, base_dir=None):
    src = ro_conn("partners.db", base_dir=base_dir)
    rows = src.execute(
        "SELECT id, tg_chat_id, phone, username, contact_name, crm_status, created_at FROM partners"
    ).fetchall()
    id_to_pid = {}
    n = 0
    for r in rows:
        pid = crm_api.upsert_person(
            crm,
            tg_chat_id=r["tg_chat_id"],
            tg_username=r["username"],
            phone_e164=crm_api.normalize_phone(r["phone"]),
            source="partners_db.partners",
            role="partner",
            first_seen=r["created_at"],
        )
        crm_api.add_deal(crm, pid, service="partner_onboarding",
                         stage=r["crm_status"] or "new", created_at=r["created_at"])
        id_to_pid[r["id"]] = pid
        n += 1
    crm.commit()

    msg_rows = src.execute(
        "SELECT id, partner_id, direction, created_at FROM partner_messages"
    ).fetchall()
    m = 0
    skipped = 0
    for r in msg_rows:
        pid = id_to_pid.get(r["partner_id"])
        if not pid:
            skipped += 1  # orphaned row, partner_id has no matching partners.db.partners record
            continue
        crm_api.add_touch(crm, pid, channel="partner_bot", direction=r["direction"] or "in",
                          ts=r["created_at"], payload_ref=f"partners.db.partner_messages.id={r['id']}")
        m += 1
    crm.commit()
    src.close()
    return n, m, skipped


def migrate_lead_metrics(crm, base_dir=None):
    src = ro_conn("lead_metrics.db", base_dir=base_dir)
    n = 0
    for r in src.execute("SELECT user_id, source, first_ts FROM user_source").fetchall():
        crm_api.upsert_person(crm, tg_chat_id=r["user_id"], source=f"lead_metrics_db:{r['source']}",
                              first_seen=r["first_ts"])
        n += 1
    crm.commit()

    m = 0
    for r in src.execute("SELECT id, ts_utc, user_id, username, source, kind FROM lead_events").fetchall():
        pid = crm_api.upsert_person(crm, tg_chat_id=r["user_id"], tg_username=r["username"],
                                    source="lead_metrics_db.lead_events", first_seen=r["ts_utc"])
        crm_api.add_touch(crm, pid, channel=r["source"], direction="in", ts=r["ts_utc"],
                          payload_ref=f"lead_metrics.db.lead_events.id={r['id']}; kind={r['kind']}")
        m += 1
    crm.commit()
    src.close()
    return n, m


def main(base_dir=None, crm_path=None):
    crm = crm_api.init_db(path=crm_path)

    c1 = migrate_contacts(crm, base_dir=base_dir)
    print(f"contacts.db.contacts -> {c1} persons processed")

    c2 = migrate_users_users(crm, base_dir=base_dir)
    print(f"users.db.users -> {c2} persons processed")

    c3 = migrate_users_leads(crm, base_dir=base_dir)
    print(f"users.db.leads -> {c3} deals/touches processed")

    c4 = migrate_users_partner_warmup(crm, base_dir=base_dir)
    print(f"users.db.partner_warmup -> {c4} persons processed")

    c5 = migrate_users_warm_outreach(crm, base_dir=base_dir)
    print(f"users.db.warm_outreach -> {c5} persons processed")

    c6a, c6b, c6c = migrate_catalog_users(crm, base_dir=base_dir)
    print(f"catalog_users.db.users -> {c6a} persons, service_requests -> {c6b} deals, access_log -> {c6c} touches")

    c7 = migrate_brain_profiles(crm, base_dir=base_dir)
    print(f"brain.db.profiles -> {c7} persons processed")

    c8a, c8b, c8skip = migrate_partners(crm, base_dir=base_dir)
    print(f"partners.db.partners -> {c8a} persons, partner_messages -> {c8b} touches ({c8skip} orphaned rows skipped)")

    c9a, c9b = migrate_lead_metrics(crm, base_dir=base_dir)
    print(f"lead_metrics.db.user_source -> {c9a} persons, lead_events -> {c9b} touches")

    persons_n = crm.execute("SELECT COUNT(*) FROM persons").fetchone()[0]
    deals_n = crm.execute("SELECT COUNT(*) FROM deals").fetchone()[0]
    touches_n = crm.execute("SELECT COUNT(*) FROM touches").fetchone()[0]
    merge_n = crm.execute("SELECT COUNT(*) FROM merge_candidates").fetchone()[0]
    print("---")
    print(f"persons={persons_n} deals={deals_n} touches={touches_n} merge_candidates={merge_n}")

    dup_phone = crm.execute(
        "SELECT COUNT(*) FROM (SELECT phone_e164 FROM persons WHERE phone_e164 IS NOT NULL "
        "GROUP BY phone_e164 HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    dup_chat = crm.execute(
        "SELECT COUNT(*) FROM (SELECT tg_chat_id FROM persons WHERE tg_chat_id IS NOT NULL "
        "GROUP BY tg_chat_id HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    print(f"duplicate phone_e164 groups: {dup_phone}, duplicate tg_chat_id groups: {dup_chat}")

    crm.close()


if __name__ == "__main__":
    main()
