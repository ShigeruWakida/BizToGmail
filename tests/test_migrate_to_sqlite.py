import importlib.util
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine, insert, select

from biztogmail_app.db import accounts_table, account_execution_locks_table, messages_table, metadata, outbound_drafts_table

_spec = importlib.util.spec_from_file_location(
    "migrate_to_sqlite", Path(__file__).resolve().parent.parent / "scripts" / "migrate_to_sqlite.py"
)
mig = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mig)

N_MESSAGES = 2500  # > BATCH, so several batches are exercised


class MigrateToSqliteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.src_path = root / "src.db"
        self.dst_path = root / "dst.db"
        self.src_url = f"sqlite:///{self.src_path.as_posix()}"
        engine = create_engine(self.src_url, future=True)
        metadata.create_all(engine)
        with engine.begin() as con:
            con.execute(insert(accounts_table), [{
                "id": 7, "email": "a@example.com", "pop_host": "imap.example.com", "pop_password": "pw",
                "created_at": "t", "updated_at": "t",
            }])
            con.execute(insert(messages_table), [
                {"uidl": f"imap:acct7:INBOX:{i}", "status": "forwarded", "gmail_id": None, "updated_at": "t"}
                for i in range(N_MESSAGES)
            ])
            con.execute(insert(account_execution_locks_table), [
                {"account_id": 7, "owner": "x", "expires_at": "t", "created_at": "t"}])
            con.execute(insert(outbound_drafts_table), [{
                "draft_message_id": "m1", "draft_id": "d1", "gmail_user": "u@gmail.com", "account_id": 7,
                "state": "filed", "created_at": "t", "updated_at": "t"}])
        engine.dispose()
        self.lines = []

    def run_migrate(self, force=False):
        return mig.migrate(self.src_url, str(self.dst_path), force=force, out=self.lines.append)

    def counts(self):
        engine = create_engine(f"sqlite:///{self.dst_path.as_posix()}", future=True)
        with engine.connect() as con:
            result = {
                t.name: len(con.execute(select(t)).all()) for t in (accounts_table, messages_table,
                account_execution_locks_table, outbound_drafts_table)
            }
        engine.dispose()
        return result

    def test_copies_everything_but_locks(self):
        self.assertTrue(self.run_migrate())
        self.assertEqual(
            self.counts(),
            {"accounts": 1, "messages": N_MESSAGES, "account_execution_locks": 0, "outbound_drafts": 1},
        )

    def test_refuses_non_empty_target_without_force(self):
        self.assertTrue(self.run_migrate())
        self.assertFalse(self.run_migrate())
        self.assertIn("ERROR", self.lines[-1])

    def test_force_rerun_converges(self):
        self.assertTrue(self.run_migrate())
        self.assertTrue(self.run_migrate(force=True))
        self.assertEqual(self.counts()["messages"], N_MESSAGES)

    def test_mismatch_returns_false(self):
        original = mig._copy_table
        mig._copy_table = lambda src, dst, table, cols: None  # simulate a lossy copy
        self.addCleanup(setattr, mig, "_copy_table", original)
        self.assertFalse(self.run_migrate())
        self.assertIn("MISMATCH", "\n".join(self.lines))


if __name__ == "__main__":
    unittest.main()
