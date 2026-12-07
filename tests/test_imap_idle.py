import threading
import time
import unittest

from biztogmail_app.imap_idle import IdleDeps, run_idle_doorbells


class FakeLogger:
    def __init__(self):
        self.lines = []

    def append(self, message, *, error=False):
        self.lines.append(message)


class FakeClient:
    """imapclient.IMAPClient の IDLE まわりだけを真似る。"""

    def __init__(self, world):
        self.world = world
        self.idling = False

    def login(self, user, password):
        if self.world.login_error:
            raise OSError(self.world.login_error)

    def select_folder(self, folder):
        self.world.folders.append(folder)

    def has_capability(self, name):
        return self.world.idle_capable or name != "IDLE"

    def idle(self):
        if self.world.idle_error:
            raise self.world.idle_error
        self.idling = True

    def idle_check(self, timeout=None):
        end = time.monotonic() + (timeout or 0)
        while time.monotonic() < end:
            if self.world.drop.is_set():
                self.world.drop.clear()
                raise OSError("connection reset")
            if self.world.exists.is_set():
                self.world.exists.clear()
                return [(3, b"EXISTS")]
            time.sleep(0.005)
        return []

    def idle_done(self):
        self.idling = False
        return (b"done", [])

    def logout(self):
        pass


class FakeWorld:
    def __init__(self, accounts):
        self.accounts = accounts
        self.exists = threading.Event()
        self.drop = threading.Event()
        self.login_error = None
        self.idle_error = None
        self.idle_capable = True
        self.connect_times = []
        self.folders = []
        self.connects = 0
        self.forwards = []
        self.forward_error = None
        self._lock = threading.Lock()

    def connect(self, host, port, ssl):
        with self._lock:
            self.connects += 1
            self.connect_times.append(time.monotonic())
        return FakeClient(self)

    def run_account_now(self, account_id, logger=None):
        self.forwards.append(account_id)
        if self.forward_error:
            raise self.forward_error

    def deps(self, **overrides):
        values = dict(
            connect=self.connect,
            run_account_now=self.run_account_now,
            list_accounts=lambda: list(self.accounts),
            resolve_password=lambda account: account.get("pop_password"),
            is_locked_error=lambda e: isinstance(e, LockedError),
            reconcile_interval=0.05,
            idle_check_timeout=0.05,
            idle_reissue=60,
            backoff_initial=0.02,
            backoff_max=0.1,
            join_timeout=2,
        )
        values.update(overrides)
        return IdleDeps(**values)


class LockedError(RuntimeError):
    pass


def imap_account(account_id=1, **overrides):
    account = {
        "id": account_id,
        "email": "a@example.com",
        "enabled": 1,
        "source_protocol": "imap",
        "pop_host": "imap.example.com",
        "pop_port": 993,
        "use_ssl": 1,
        "source_username": "a@example.com",
        "source_folder": None,
        "pop_password": "pw",
    }
    account.update(overrides)
    return account


def wait_until(predicate, timeout=3):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class Supervisor:
    def __init__(self, world, **overrides):
        self.stop = threading.Event()
        self.logger = FakeLogger()
        self.thread = threading.Thread(
            target=run_idle_doorbells,
            args=(self.stop, self.logger, world.deps(**overrides)),
            daemon=True,
        )

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(5)
        assert not self.thread.is_alive()


class ImapIdleTest(unittest.TestCase):
    def test_initial_connect_triggers_forward(self):
        world = FakeWorld([imap_account(7)])
        with Supervisor(world):
            self.assertTrue(wait_until(lambda: world.forwards == [7]))
        self.assertEqual(world.folders, ["INBOX"])

    def test_exists_triggers_forward(self):
        world = FakeWorld([imap_account(7, source_folder="Work")])
        with Supervisor(world):
            self.assertTrue(wait_until(lambda: len(world.forwards) == 1))
            world.exists.set()
            self.assertTrue(wait_until(lambda: len(world.forwards) == 2))
        self.assertEqual(world.folders[0], "Work")

    def test_reconnects_after_dropped_connection(self):
        world = FakeWorld([imap_account()])
        with Supervisor(world):
            self.assertTrue(wait_until(lambda: world.connects == 1 and len(world.forwards) == 1))
            world.drop.set()
            self.assertTrue(wait_until(lambda: world.connects == 2))
            self.assertTrue(wait_until(lambda: len(world.forwards) == 2))

    def test_failed_login_keeps_retrying(self):
        world = FakeWorld([imap_account()])
        world.login_error = "auth failed"
        with Supervisor(world) as sup:
            self.assertTrue(wait_until(lambda: world.connects >= 3))
            self.assertEqual(world.forwards, [])
            world.login_error = None
            self.assertTrue(wait_until(lambda: world.forwards == [1]))
            self.assertTrue(sup.thread.is_alive())

    def test_backoff_is_not_reset_by_login_when_idle_keeps_failing(self):
        world = FakeWorld([imap_account()])
        world.idle_error = OSError("idle broke")
        with Supervisor(world, backoff_initial=0.05, backoff_max=5):
            self.assertTrue(wait_until(lambda: world.connects >= 4))
        gaps = [b - a for a, b in zip(world.connect_times, world.connect_times[1:])]
        self.assertGreaterEqual(gaps[2], 0.15)

    def test_backoff_resets_after_a_working_idle(self):
        world = FakeWorld([imap_account()])
        with Supervisor(world, backoff_initial=0.05, backoff_max=5):
            self.assertTrue(wait_until(lambda: len(world.forwards) == 1))
            world.login_error = "down"
            world.drop.set()
            self.assertTrue(wait_until(lambda: world.connects >= 4))
            world.login_error = None
            self.assertTrue(wait_until(lambda: len(world.forwards) >= 2, timeout=5))

    def test_server_without_idle_is_not_reconnected(self):
        from imapclient.exceptions import CapabilityError

        for setup in ("raises", "no_capability"):
            world = FakeWorld([imap_account()])
            if setup == "raises":
                world.idle_error = CapabilityError("IDLE not supported")
            else:
                world.idle_capable = False
            with Supervisor(world) as sup:
                self.assertTrue(wait_until(lambda: world.connects == 1))
                time.sleep(0.4)
            self.assertEqual(world.connects, 1)
            self.assertEqual(sum("does not support IDLE" in line for line in sup.logger.lines), 1)

    def test_locked_account_is_not_an_error_and_loop_continues(self):
        world = FakeWorld([imap_account()])
        world.forward_error = LockedError("busy")
        with Supervisor(world) as sup:
            self.assertTrue(wait_until(lambda: len(world.forwards) == 1))
            world.exists.set()
            self.assertTrue(wait_until(lambda: len(world.forwards) == 2))
        self.assertEqual(world.connects, 1)
        self.assertTrue(any("already forwarding" in line for line in sup.logger.lines))

    def test_supervisor_starts_and_stops_doorbells_with_accounts(self):
        world = FakeWorld([imap_account(1)])
        with Supervisor(world):
            self.assertTrue(wait_until(lambda: world.forwards == [1]))
            world.accounts.append(imap_account(2))
            self.assertTrue(wait_until(lambda: 2 in world.forwards))
            world.accounts[0] = imap_account(1, enabled=0)
            time.sleep(0.3)
            before = world.forwards.count(1)
            world.exists.set()  # 残った doorbell(2) だけが反応する
            self.assertTrue(wait_until(lambda: world.forwards.count(2) == 2))
            self.assertEqual(world.forwards.count(1), before)

    def test_credential_change_restarts_doorbell(self):
        world = FakeWorld([imap_account(1)])
        with Supervisor(world):
            self.assertTrue(wait_until(lambda: world.connects == 1))
            world.accounts[0] = imap_account(1, pop_password="new")
            self.assertTrue(wait_until(lambda: world.connects == 2))

    def test_pop_accounts_get_no_doorbell(self):
        world = FakeWorld([imap_account(1, source_protocol="pop3")])
        with Supervisor(world):
            time.sleep(0.3)
        self.assertEqual(world.connects, 0)
        self.assertEqual(world.forwards, [])

    def test_stop_ends_everything_promptly(self):
        world = FakeWorld([imap_account(1), imap_account(2)])
        sup = Supervisor(world)
        sup.thread.start()
        self.assertTrue(wait_until(lambda: len(world.forwards) == 2))
        started = time.monotonic()
        sup.stop.set()
        sup.thread.join(5)
        self.assertFalse(sup.thread.is_alive())
        self.assertLess(time.monotonic() - started, 2)

    def test_stop_during_backoff_is_prompt(self):
        world = FakeWorld([imap_account()])
        world.login_error = "down"
        sup = Supervisor(world, backoff_initial=30, backoff_max=600)
        sup.thread.start()
        self.assertTrue(wait_until(lambda: world.connects == 1))
        started = time.monotonic()
        sup.stop.set()
        sup.thread.join(5)
        self.assertFalse(sup.thread.is_alive())
        self.assertLess(time.monotonic() - started, 2)

    def test_list_accounts_failure_does_not_kill_supervisor(self):
        world = FakeWorld([imap_account()])
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("db down")
            return list(world.accounts)

        with Supervisor(world, list_accounts=flaky):
            self.assertTrue(wait_until(lambda: world.forwards == [1]))


if __name__ == "__main__":
    unittest.main()
