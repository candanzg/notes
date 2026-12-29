"""Verify poll summaries without contacting Feishu or the desktop."""

import sqlite3
import unittest
from unittest.mock import patch

import watch


class PollTests(unittest.TestCase):
    def test_summary_separates_mentions_matches_and_new_requests(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        with patch.object(watch, "STATE"), patch.object(watch.sqlite3, "connect", return_value=db):
            watch.database()
        db.execute("INSERT INTO progress VALUES ('feed', 100, 100)")
        db.commit()
        msg = {
            "message_id": "m1",
            "msg_type": "text",
            "mentions": [{"name": "我", "id": "ou_me"}],
            "content": (
                "[feat: title · Pull Request #1128 · vllm-project/vllm-gr]"
                "(https://github.com/vllm-project/vllm-gr/pull/1128)\nreview pr @我"
            ),
        }
        unrelated = {**msg, "message_id": "m2", "content": "@我 #1128"}
        sample = [msg, msg, unrelated]
        with (
            patch.object(watch, "open_id", return_value="ou_me"),
            patch.object(watch, "mentions", side_effect=[sample, sample, []]),
            patch.object(watch.time, "time") as clock,
            patch.object(watch, "log") as log,
        ):
            for now in (200, 260, 320):
                clock.return_value = now
                watch.poll(db, "feed", "ou_me", [])
        reports = [call.args[0] for call in log.call_args_list]
        self.assertIn("提及 2 条，匹配 1 条，新增检视请求 1 个", reports[0])
        self.assertIn("提及 2 条，匹配 1 条，新增检视请求 0 个", reports[1])
        self.assertIn("提及 0 条，匹配 0 条，新增检视请求 0 个", reports[2])
        self.assertEqual(db.execute("SELECT pr FROM requests").fetchall(), [(1128,)])
        self.assertEqual(db.execute("SELECT cursor FROM progress").fetchone(), (320,))


class NewMachineTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from uuid import uuid4

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        state = patch.object(watch, "STATE", self.root)
        state.start()
        self.addCleanup(state.stop)
        self.thread = str(uuid4())

    def test_setup_is_local_and_rejects_bad_replacements(self):
        with patch("builtins.print"), patch.object(watch, "enqueue") as enqueue:
            watch.configure_thread("codex://threads/" + self.thread)
            self.assertEqual(watch.configured_thread(), self.thread)
            with self.assertRaises(ValueError):
                watch.configure_thread("not-a-thread")
            self.assertEqual(watch.configured_thread(), self.thread)
            self.assertEqual([p.name for p in self.root.iterdir()], ["thread.txt"])
            enqueue.assert_not_called()

    def test_missing_thread_prevents_real_delivery(self):
        for args in (["once"], ["watch", "--all-groups"], ["trial"]):
            with patch("sys.argv", ["watch.py", *args]), patch.object(watch, "enqueue") as send:
                with self.assertRaisesRegex(RuntimeError, "setup"):
                    watch.main()
                send.assert_not_called()

    def test_preview_works_without_binding(self):
        with patch("sys.argv", ["watch.py", "scan", "--hours", "2"]), \
             patch.object(watch, "check_recent") as scan:
            watch.main()
        scan.assert_called_once_with([], 2, thread=None)

    def test_doctor_only_reads_dependencies(self):
        with patch("builtins.print"), patch.object(watch, "desktop_cli", return_value="codex"), \
             patch.object(watch, "open_id", return_value="ou_example"), \
             patch.object(watch, "mentions", return_value=[]), \
             patch.object(watch, "github", return_value=[]) as github, \
             patch.object(watch, "enqueue") as enqueue, patch.object(watch, "database") as db:
            watch.doctor(self.thread)
            github.assert_called_once_with("pulls?state=open&per_page=1")
            enqueue.assert_not_called()
            db.assert_not_called()

    def test_watch_trial_and_once_use_same_saved_target(self):
        with patch("builtins.print"):
            watch.configure_thread(self.thread)
        for args, handler, positional, options in [
            (["watch", "--all-groups", "--from-now"], "watch", ([], self.thread), {"from_now": True}),
            (["trial"], "trial", ([], self.thread), {}),
            (["once"], "check_recent", ([], 2), {"thread": self.thread}),
        ]:
            with patch("sys.argv", ["watch.py", *args]), patch.object(watch, handler) as action:
                watch.main()
                action.assert_called_once_with(*positional, **options)

    def test_migration_start_does_not_skip_existing_progress(self):
        db = watch.database()
        self.addCleanup(db.close)
        with patch.object(watch.time, "time", return_value=10000), patch.object(watch, "log"):
            watch.initialize_progress(db, "default", False)
            watch.initialize_progress(db, "default", True)
            watch.initialize_progress(db, "migrated", True)
        self.assertEqual(dict(db.execute("SELECT feed, cursor FROM progress")),
                         {"default": 2800, "migrated": 10000})


if __name__ == "__main__":
    unittest.main()
