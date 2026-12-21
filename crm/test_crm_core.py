"""Unit tests for crm/ (empty temp SQLite DBs only; zero prod data)."""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from crm import crm_api, crm_migrate, outreach_safety  # noqa: E402

BKK = ZoneInfo("Asia/Bangkok")


class CrmApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "crm.db")
        self.conn = crm_api.init_db(path=self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_schema_tables_exist(self) -> None:
        names = {
            r[0]
            for r in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        self.assertTrue(
            {"persons", "deals", "inquiries", "touches", "merge_candidates"}.issubset(names)
        )

    def test_dedup_priority_and_username_only_merge_candidate(self) -> None:
        p1 = crm_api.upsert_person(
            self.conn,
            phone_e164=crm_api.normalize_phone("+66 80 000 0001"),
            tg_username="@AliceTest",
            role="client",
            source="test",
        )
        # Same phone -> same person, attaches tg_chat_id
        p1_again = crm_api.upsert_person(
            self.conn,
            phone_e164="+66800000001",
            tg_chat_id=123456,
            source="test",
        )
        self.assertEqual(p1, p1_again)

        # Username-only match -> NEW person + merge_candidate
        p2 = crm_api.upsert_person(
            self.conn,
            tg_username="alicetest",
            source="test_other",
        )
        self.assertNotEqual(p1, p2)
        mc = self.conn.execute(
            "SELECT person_id_a, person_id_b, reason, resolved FROM merge_candidates"
        ).fetchall()
        self.assertEqual(mc, [(p1, p2, "username_only_match", 0)])

    def test_deals_touches_and_inquiry_lifecycle(self) -> None:
        pid = crm_api.upsert_person(self.conn, tg_chat_id=777, role="client", source="test")
        crm_api.add_deal(self.conn, pid, service="rent", stage="new", amount=1000.0)
        crm_api.add_touch(self.conn, pid, channel="tg", direction="in", payload_ref="m1")

        inq1 = crm_api.add_inquiry(self.conn, pid, inq_type="RENT", message="hello")
        crm_api.update_inquiry_qualification(self.conn, pid, "warm")
        crm_api.book_inquiry_consultation(self.conn, pid, "2026-12-22T10:00:00Z")
        inq1_upd = crm_api.add_inquiry(self.conn, pid, inq_type="BUY", message="updated")
        self.assertEqual(inq1, inq1_upd)

        crm_api.close_inquiry(self.conn, pid, "completed")
        inq2 = crm_api.add_inquiry(self.conn, pid, inq_type="GENERAL", message="new req")
        self.assertNotEqual(inq1, inq2)

        row1 = self.conn.execute(
            "SELECT status, close_reason, qualification FROM inquiries WHERE id=?",
            (inq1,),
        ).fetchone()
        self.assertEqual(row1, ("closed", "completed", "warm"))

    def test_unknown_role_is_nulled(self) -> None:
        pid = crm_api.upsert_person(self.conn, tg_chat_id=999, role="invalid_role")
        role = self.conn.execute("SELECT role FROM persons WHERE id=?", (pid,)).fetchone()[0]
        self.assertIsNone(role)


class CrmMigrateTests(unittest.TestCase):
    def test_migrate_from_synthetic_ro_dbs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # contacts.db
            c = sqlite3.connect(base / "contacts.db")
            c.execute(
                "CREATE TABLE contacts (phone_e164 TEXT, email TEXT, category TEXT, source TEXT, imported_at TEXT)"
            )
            c.execute(
                "INSERT INTO contacts VALUES ('+66800000002', 'a@example.test', 'client_rent', 'seed', '2026-01-01')"
            )
            c.commit()
            c.close()
            # users.db
            u = sqlite3.connect(base / "users.db")
            u.execute("CREATE TABLE users (user_id INTEGER, username TEXT, contact TEXT, last_seen TEXT)")
            u.execute(
                "CREATE TABLE leads (id INTEGER, user_id INTEGER, username TEXT, service TEXT, name TEXT, "
                "phone TEXT, interest TEXT, budget TEXT, message TEXT, source TEXT, created_at TEXT, object_id TEXT)"
            )
            u.execute(
                "CREATE TABLE partner_warmup (chat_id INTEGER, username TEXT, first_name TEXT, "
                "last_activity_at TEXT, invited_to_channel INTEGER, created_at TEXT)"
            )
            u.execute(
                "CREATE TABLE warm_outreach (contact_id INTEGER, username TEXT, name TEXT, status TEXT, "
                "first_sent_at TEXT, replied_at TEXT)"
            )
            u.execute("INSERT INTO users VALUES (42, 'bob_test', '+66800000002', '2026-01-02')")
            u.execute(
                "INSERT INTO leads VALUES (1, 42, 'bob_test', 'villa', 'Bob', '+66800000002', '', '5000 USD', '', 'web', '2026-01-03', 'obj-1')"
            )
            u.commit()
            u.close()

            crm = crm_api.init_db(path=str(base / "crm.db"))
            self.assertEqual(crm_migrate.migrate_contacts(crm, base_dir=tmp), 1)
            self.assertEqual(crm_migrate.migrate_users_users(crm, base_dir=tmp), 1)
            self.assertEqual(crm_migrate.migrate_users_leads(crm, base_dir=tmp), 1)
            # Deduplicated into ONE person by phone
            persons_n = crm.execute("SELECT COUNT(*) FROM persons").fetchone()[0]
            deals_n = crm.execute("SELECT COUNT(*) FROM deals").fetchone()[0]
            touches_n = crm.execute("SELECT COUNT(*) FROM touches").fetchone()[0]
            crm.close()
            self.assertEqual(persons_n, 1)
            self.assertEqual(deals_n, 1)
            self.assertEqual(touches_n, 2)


class OutreachSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "safety.db")
        outreach_safety.init_db(db_path=self.db_path)
        self.daytime = datetime(2026, 12, 21, 12, 0, tzinfo=BKK)
        self.night = datetime(2026, 12, 21, 23, 0, tzinfo=BKK)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_limits_preserved(self) -> None:
        self.assertEqual(outreach_safety.DEFAULT_MAX_PER_DAY, 25)
        self.assertEqual(outreach_safety.DEFAULT_BATCH_SIZE, 8)
        self.assertEqual(outreach_safety.DEFAULT_BATCH_PAUSE_S, 900)
        self.assertEqual(outreach_safety.DEGRADE_AT_COUNT, 2)
        self.assertEqual(outreach_safety.DEGRADE_TO_LIMIT, 15)
        self.assertEqual(outreach_safety.STOP_AT_COUNT, 3)
        self.assertEqual(outreach_safety.PEERFLOOD_PAUSE_HOURS, 48)

    def test_quiet_hours_and_daily_limit(self) -> None:
        res_night = outreach_safety.preflight(
            "aud1", "s1", 25, 22, 8, db_path=self.db_path, now=self.night
        )
        self.assertFalse(res_night["ok"])

        res_ok = outreach_safety.preflight(
            "aud1", "s1", 25, 22, 8, db_path=self.db_path, now=self.daytime
        )
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["effective_limit"], 25)

        outreach_safety.increment_today_sent("s1", 25, db_path=self.db_path)
        res_cap = outreach_safety.preflight(
            "aud1", "s1", 25, 22, 8, db_path=self.db_path, now=self.daytime
        )
        self.assertFalse(res_cap["ok"])

    def test_flood_degrades_at_2_and_stops_at_3(self) -> None:
        outreach_safety.record_flood("s1", "FloodWaitError", 3, db_path=self.db_path)
        self.assertEqual(outreach_safety.get_effective_limit(25, db_path=self.db_path), 25)

        outreach_safety.record_flood("s1", "FloodWaitError", 5, db_path=self.db_path)
        self.assertEqual(outreach_safety.get_effective_limit(25, db_path=self.db_path), 15)

        outreach_safety.record_flood("s1", "FloodWaitError", 2, db_path=self.db_path)
        stopped, _ = outreach_safety.get_stop_flag(db_path=self.db_path)
        self.assertTrue(stopped)
        res = outreach_safety.preflight(
            "aud1", "s1", 25, 22, 8, db_path=self.db_path, now=self.daytime
        )
        self.assertFalse(res["ok"])

        outreach_safety.manual_reset_stop(db_path=self.db_path)
        stopped_after, _ = outreach_safety.get_stop_flag(db_path=self.db_path)
        self.assertFalse(stopped_after)

    def test_peerflood_sets_48h_pause_and_audience_gate(self) -> None:
        outreach_safety.record_flood("s1", "PeerFloodError", 1, db_path=self.db_path)
        res = outreach_safety.preflight(
            "aud1", "s1", 25, 22, 8, db_path=self.db_path, now=self.daytime
        )
        self.assertFalse(res["ok"])

        outreach_safety.record_run_end("aud2", "s1", 5, 0, 0, 10, db_path=self.db_path)
        hsr = outreach_safety.hours_since_last_run("aud2", db_path=self.db_path)
        self.assertIsNotNone(hsr)
        self.assertLess(hsr, 1.0)


if __name__ == "__main__":
    unittest.main()
