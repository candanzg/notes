"""Offline tests for selecting PR versions for the desktop review queue."""

from io import BytesIO
import subprocess
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler

from desktop import GitHubError, PROJECT, github, pull_head, reviewed_head


class PullHeadTests(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.pr = {
            "number": 1181,
            "base": {"repo": {"full_name": PROJECT}},
            "state": "open",
            "draft": False,
            "user": {"login": "candanzg"},
            "head": {"sha": self.sha},
        }

    def test_self_and_other_authors_are_eligible(self):
        for author in ("candanzg", "another-user"):
            pr = {**self.pr, "user": {"login": author}}
            with self.subTest(author=author), patch("desktop.github", return_value=pr):
                self.assertEqual(pull_head(1181), self.sha)

    def test_self_authored_pr_still_requires_open_non_draft_in_target_repo(self):
        for change in (
            {"draft": True},
            {"state": "closed"},
            {"base": {"repo": {"full_name": "other/vllm-gr"}}},
            {"number": 1182},
        ):
            pr = {**self.pr, **change}
            with self.subTest(change=change), patch("desktop.github", return_value=pr):
                self.assertIsNone(pull_head(1181))


class ReviewResultTests(unittest.TestCase):
    original = "a" * 40
    latest = "b" * 40
    since = 1_700_000_000
    posted = "2023-11-14T22:13:21Z"

    def review(self, sha, **fields):
        return {"commit_id": sha, "state": "COMMENTED", "user": {"login": "candanzg"},
                "submitted_at": self.posted, **fields}

    def check(self, reviews=(), comments=(), current=None):
        def api(path):
            if path.startswith("pulls/1276/reviews?"):
                return reviews
            if path.startswith("issues/1276/comments?since="):
                return comments
            self.assertEqual(path, "pulls/1276")
            return {"number": 1276, "base": {"repo": {"full_name": PROJECT}},
                    "state": "closed", "head": {"sha": current or self.latest}}

        with patch("desktop.github", side_effect=api):
            return reviewed_head(1276, self.original, self.since)

    def test_exact_or_latest_review_after_dispatch(self):
        self.assertEqual(self.check([self.review(self.original)]), self.original)
        for state in ("COMMENTED", "CHANGES_REQUESTED", "APPROVED"):
            self.assertEqual(self.check([self.review(self.latest, state=state)]), self.latest)
        both = [self.review(self.original), self.review(self.latest)]
        self.assertEqual(self.check(both), self.latest)

    def test_unrelated_or_unsubmitted_reviews_do_not_count(self):
        reviews = [
            self.review("c" * 40),
            self.review(self.latest, user={"login": "other"}),
            self.review(self.latest, submitted_at="2023-11-14T22:13:19Z"),
            self.review(self.latest, state="PENDING"),
            self.review(self.latest, state="DISMISSED"),
            self.review(None),
        ]
        self.assertIsNone(self.check(reviews))

    def test_approve_comment_still_requires_same_head(self):
        approval = {"body": "/approve\n", "user": {"login": "candanzg"}, "created_at": self.posted}
        self.assertIsNone(self.check(comments=[approval]))
        self.assertEqual(self.check(comments=[approval], current=self.original), self.original)
        self.assertIsNone(self.check(comments=[{**approval, "body": "/approve later"}],
                                     current=self.original))


class GitHubReadTests(unittest.TestCase):
    @patch("desktop.urlopen")
    @patch("desktop.subprocess.run")
    def test_authenticated_get_does_not_forward_authorization(self, git, urlopen):
        git.return_value = subprocess.CompletedProcess([], 0, b"username=candanzg\npassword=test\n")
        urlopen.return_value = BytesIO(b"[]")
        self.assertEqual(github("pulls/1128/reviews"), [])
        self.assertEqual(git.call_args.kwargs["env"]["GCM_INTERACTIVE"], "0")
        req = urlopen.call_args.args[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.host, "api.github.com")
        self.assertEqual(req.get_header("Authorization"), "Bearer test")
        redirected = HTTPRedirectHandler().redirect_request(
            req, None, 302, "Found", {}, "https://example.org/other")
        self.assertFalse(redirected.has_header("Authorization"))

    @patch("desktop.urlopen")
    @patch("desktop.subprocess.run")
    def test_no_anonymous_or_wrong_account_fallback(self, git, urlopen):
        for code, output in [(1, b""), (0, b"username=other\npassword=example\n")]:
            git.return_value = subprocess.CompletedProcess([], code, output)
            with self.assertRaises(GitHubError) as error:
                github("pulls/1128")
            self.assertNotIn("example", str(error.exception))
        urlopen.assert_not_called()

    @patch("desktop._retry_at", 0)
    @patch("desktop.time.time", return_value=100)
    @patch("desktop._authorize")
    @patch("desktop.urlopen")
    def test_reset_deadline_is_shared_by_queries(self, urlopen, authorize, clock):
        urlopen.side_effect = HTTPError("url", 403, "rate", {
            "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "900",
        }, None)
        for path in ["pulls/1128/reviews", "pulls/1276"]:
            with self.assertRaises(GitHubError) as error:
                github(path)
            self.assertEqual(error.exception.retry_at, 901)
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(authorize.call_count, 1)


if __name__ == "__main__":
    unittest.main()
