"""Exercise review reconciliation and reaction retries without any live requests."""

import sqlite3
import unittest
from unittest.mock import Mock, patch

import feedback
import watch
from desktop import GitHubError


class FeedbackTests(unittest.TestCase):
    old = "a" * 40
    latest = "b" * 40

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        with patch.object(watch, "STATE"), patch.object(watch.sqlite3, "connect", return_value=self.db):
            watch.database()
        self.log = Mock()
        with self.db:
            watch.queue_requests(self.db, "feed", {"mid": [1202, 1276]})
            self.db.execute("UPDATE requests SET due=NULL")
            self.db.execute("UPDATE feedback SET ok_id='auto'")
            self.db.execute("INSERT INTO feedback_heads SELECT feed,message,pr,? FROM requests",
                            (self.old,))
            self.db.executemany("INSERT INTO deliveries VALUES (?, ?, 'thread', ?, 100)", [
                (1202, self.old, "reviewed"), (1276, self.old, "queued_warning"),
            ])

    def step(self):
        return feedback.feedback_step(self.db, "feed", "me", self.log)

    @patch("feedback.my_reactions", side_effect=[{"OK": "auto"}, {"DONE": "complete"}])
    @patch("feedback.open_id", return_value="me")
    @patch("feedback.reviewed_head", return_value=latest)
    @patch("feedback.remove_reaction")
    @patch("feedback.add_reaction")
    @patch("watch.enqueue")
    def test_completed_pair_and_new_head_are_not_requeued(
            self, enqueue, add, remove, review, identity, reactions):
        self.assertTrue(self.step())
        self.assertFalse(self.step())
        review.assert_called_once_with(1276, self.old, 100)
        add.assert_called_once_with("mid", "DONE")
        remove.assert_called_once_with("mid", "auto")
        self.assertEqual(self.db.execute("SELECT * FROM feedback").fetchall(), [])
        self.assertEqual(self.db.execute("SELECT * FROM feedback_heads").fetchall(), [])
        with patch("watch.pull_head", return_value=self.latest), patch("watch.log"):
            self.assertEqual(watch.deliver(self.db, "exe", "thread", 1276), self.old)
        enqueue.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM deliveries").fetchone()[0], 2)

    @patch("feedback.update_reactions")
    def test_unreviewed_member_or_rate_limit_keeps_whole_message_pending(self, update):
        for result in (None, GitHubError("rate", 800)):
            with self.db:
                self.db.execute("UPDATE feedback SET next_at=0")
            with patch("feedback.time.time", return_value=200), patch(
                    "feedback.reviewed_head", side_effect=[result]):
                self.assertTrue(self.step())
            expected = 350 if result is None else 800
            self.assertEqual(self.db.execute("SELECT next_at FROM feedback").fetchone(), (expected,))
        update.assert_not_called()

    @patch("feedback.open_id", return_value="me")
    @patch("feedback.my_reactions", side_effect=[
        {"OK": "auto"}, {"OK": "auto"}, {"DONE": "done"}, {"DONE": "done"},
    ])
    @patch("feedback.add_reaction")
    @patch("feedback.remove_reaction")
    @patch("feedback.reviewed_head", return_value=latest)
    def test_unconfirmed_write_retries_only_reactions(self, review, remove, add, reactions, identity):
        self.assertTrue(self.step())
        self.assertEqual(self.db.execute("SELECT count(*) FROM feedback").fetchone(), (1,))
        with self.db:
            self.db.execute("UPDATE feedback SET next_at=0")
        self.assertTrue(self.step())
        self.assertFalse(self.step())
        review.assert_called_once()
        add.assert_called_once()
        remove.assert_called_once()

    @patch("feedback.open_id", return_value="me")
    @patch("feedback.my_reactions", return_value={"DONE": "done", "OK": "manual"})
    @patch("feedback.add_reaction")
    @patch("feedback.remove_reaction")
    def test_manual_reactions_are_preserved(self, remove, add, reactions, identity):
        feedback.update_reactions("mid", "me", "auto", done=True)
        add.assert_not_called()
        remove.assert_not_called()


if __name__ == "__main__":
    unittest.main()
