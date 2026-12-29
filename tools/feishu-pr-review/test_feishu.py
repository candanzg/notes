"""Offline checks for Feishu mention and PR matching."""

import unittest
from unittest.mock import patch

from feishu import mentions, requested_prs


class MentionTests(unittest.TestCase):
    def search(self, *messages):
        rows = [{"chat_id": "oc_gr", "msg_type": "text", **m} for m in messages]
        response = {"data": {"messages": rows}}
        with patch("feishu.lark", return_value=response) as cli:
            found = list(mentions(1_700_000_000, 1_700_000_060, ["oc_gr"], "ou_me"))
        cli.assert_called_once()
        args = cli.call_args.args
        self.assertNotIn("--is-at-me", args)
        self.assertEqual(args[args.index("--at-chatter-ids") + 1], "ou_me")
        self.assertEqual(args[args.index("--chat-id") + 1], "oc_gr")
        return [requested_prs(msg) for msg in found]

    def test_all_in_text_and_rich_text(self):
        results = self.search(
            {"content": "@_all review pr: https://github.com/vllm-project/vllm-gr/pull/1358"},
            {"content": "帮忙检视 vllm-gr#1359 @_all", "mentions": []},
            {"msg_type": "post", "content": '<at user_id="all"></at>review pr vllm-gr#1360'},
            {"content": "@所有人 review pr vllm-gr#1361",
             "mentions": [{"id": "all", "name": "所有人"}]},
        )
        self.assertEqual(results, [[1358], [1359], [1360], [1361]])

    def test_self_direct_and_combined(self):
        direct = {"mentions": [{"id": "ou_me", "name": "本人"}],
                  "content": "@本人 review pr vllm-gr#42"}
        results = self.search(
            direct,
            {**direct, "sender": {"id": "ou_me", "sender_type": "user"}},
            {**direct, "content": "@_all @本人 review pr vllm-gr#42 vllm-gr#42"},
        )
        self.assertEqual(results, [[42], [42], [42]])

    def test_no_mention_or_outside_scope(self):
        broadcast = {"content": "@_all 帮忙检视 vllm-gr#42"}
        results = self.search(
            {"content": "@所有人 帮忙检视 vllm-gr#42"},
            {"content": "@_alliance 帮忙检视 vllm-gr#42"},
            {"content": "@我 vllm-gr#1358"},
            {"content": "@其他人 vllm-gr#1358", "mentions": [{"id": "ou_other", "name": "其他人"}]},
            {"content": "帮忙检视 vllm-gr#42", "mentions": [{"id": "ou_other"}]},
            {**broadcast, "sender": {"sender_type": "bot"}},
            {**broadcast, "chat_type": "p2p"},
            {**broadcast, "chat_id": "oc_other"},
            {**broadcast, "deleted": True},
        )
        self.assertEqual(results, [])

    def test_all_with_only_target_pr_references(self):
        url = "https://github.com/vllm-project/vllm-gr/pull/1358"
        results = self.search(
            {"content": "@_all vllm-gr#1358  "},
            {"content": "**@所有人** vllm-gr#1358  ", "mentions": [{"id": "all"}]},
            {"msg_type": "post", "content": '**<at user_id="all"></at>** vllm-gr#1358'},
            {"content": f"@_all {url}"},
            {"msg_type": "post", "content": f'@_all [{url}]({url})'},
            {"content": "@_all vllm-gr#1358、vllm-project/vllm-gr#1359，vllm-gr#1358"},
        )
        self.assertEqual(results, [[1358]] * 5 + [[1358, 1359]])

    def test_personal_mention_with_only_pr_references(self):
        direct = {"mentions": [{"id": "ou_me", "name": "我"}]}
        url = "https://github.com/vllm-project/vllm-gr/pull/1358"
        results = self.search(
            {**direct, "content": "@我 vllm-gr#1358"},
            {**direct, "content": f"{url} @我  ", "sender": {"id": "ou_me"}},
            {**direct, "content": "@_user_1 vllm-gr#1358"},
            {**direct, "msg_type": "post",
             "content": f'**<at user_id="ou_me">我</at>** [{url}]({url})'},
            {**direct, "content": "@_all @我 vllm-gr#1358、vllm-gr#1358"},
            {**direct, "content": "@我 vllm-gr#1358，vllm-gr#1359"},
        )
        self.assertEqual(results, [[1358]] * 5 + [[1358, 1359]])

    def test_personal_mention_still_respects_context_and_opt_out(self):
        for suffix in (
            "vllm-gr#42 仅供参考", "vllm-gr#42 暂时不用检视", "vllm-gr#42 已合并",
            "#42", "vllm-gr#42 https://github.com/other/vllm-gr/pull/43",
        ):
            with self.subTest(suffix=suffix):
                result = self.search({"content": "@本人 " + suffix,
                                      "mentions": [{"id": "ou_me", "name": "本人"}]})
                self.assertEqual(result, [[]])

    def test_feishu_github_preview_with_short_request_and_multiple_mentions(self):
        url = "https://github.com/vllm-project/vllm-gr/pull/1128"
        preview = f"[feat: add adapters by author · Pull Request #1128 · vllm-project/vllm-gr]({url})"
        message = {
            "sender": {"id": "ou_me", "sender_type": "user"},
            "mentions": [{"id": "ou_other", "name": "同事"}, {"id": "ou_me", "name": "我"}],
            "content": preview + "\nreview pr @同事 @我",
        }
        results = self.search(
            message,
            {**message, "content": preview + "\n@同事 @我"},
            {**message, "content": preview + "\n暂时不用 review pr @我"},
            {**message, "content": preview + "\n仅供参考 @我"},
        )
        self.assertEqual(results, [[1128], [1128], [], []])

    def test_preview_uses_destination_and_preserves_surrounding_context(self):
        url = "https://github.com/vllm-project/vllm-gr/pull/1128"
        second = "https://github.com/vllm-project/vllm-gr/pull/1129"
        preview = f"[[CI][GPU] change vllm-gr#999 by author · Pull Request #1128]({url})"
        results = self.search(
            {"msg_type": "post", "content": f"@_all {preview}"},
            {"content": f"@_all {preview} 暂停检视"},
            {"content": "@_all [vllm-gr#999](https://github.com/other/vllm-gr/pull/999) review pr"},
            {"content": f"@_all {preview} [second]({second})"},
        )
        self.assertEqual(results, [[1128], [], [], [1128, 1129]])

    def test_ready_request_is_not_a_review_request(self):
        url = "https://github.com/vllm-project/vllm-gr/pull/42"
        preview = f"[[CI][CUDA] example task · Pull Request #42 · vllm-project/vllm-gr]({url})"
        for phrase, expected in (
            ("麻烦给个 ready，运行测试", []),
            ("请给一个 Ready", []),
            ("麻烦检视一下", [42]),
            ("已经 ready", []),
            ("暂时不用给个 ready", []),
            ("仅供参考，之前说给个ready", []),
        ):
            with self.subTest(phrase=phrase):
                result = self.search({
                    "content": preview + "\n" + phrase + "\n@同事 @我",
                    "mentions": [{"name": "同事", "id": "ou_other"}, {"name": "我", "id": "ou_me"}],
                })
                self.assertEqual(result, [expected])

    def test_broadcast_announcements_do_not_trigger_bare_pr(self):
        results = self.search(
            {"content": "@_all vllm-gr#42 仅供参考"},
            {"content": "@_all vllm-gr#42 已合并"},
            {"content": "@_all vllm-gr#42 https://github.com/other/vllm-gr/pull/43"},
        )
        self.assertEqual(results, [[], [], []])

    def test_all_still_respects_opt_out_and_target_repository(self):
        results = self.search(
            {"content": "@_all #42"},
            {"content": "@_all 暂时不用检视 vllm-gr#42"},
            {"content": "@_all 麻烦检视一下 #42"},
            {"content": "@_all review pr https://github.com/other/vllm-gr/pull/42"},
        )
        self.assertEqual(results, [[], [], [], []])


if __name__ == "__main__":
    unittest.main()
