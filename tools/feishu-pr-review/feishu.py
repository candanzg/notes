"""Read personal and group-wide mentions with the signed-in user's Feishu CLI."""

import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from datetime import datetime


def lark(*args, body=None):
    executable = shutil.which("lark-cli")
    if not executable:
        raise RuntimeError("找不到 lark-cli，请按 README 安装后重新打开终端")
    if executable.lower().endswith(".cmd"):
        native = Path(executable).parent / "node_modules/@larksuite/cli/bin/lark-cli.exe"
        if native.is_file():
            executable = str(native)
        elif any(re.search(r'[&|<>^%!"\r\n]', arg) for arg in args):
            raise RuntimeError("飞书参数需要使用原生 lark-cli.exe")
    payload = b""
    if body is not None:
        args = (*args, "--data", "-")
        payload = json.dumps(body).encode("utf-8")
    result = subprocess.run(
        [executable, *args], input=payload, capture_output=True, timeout=50,
        env=dict(os.environ, LARKSUITE_CLI_NO_UPDATE_NOTIFIER="1",
                 LARKSUITE_CLI_NO_SKILLS_NOTIFIER="1"),
    )
    if result.returncode:
        # CLI failures may include message bodies or authentication information.
        raise RuntimeError(f"lark-cli {args[0]} 失败，请检查 auth status --verify、权限和网络")
    response = json.loads(result.stdout.decode("utf-8-sig"))
    if response.get("ok") is False or response.get("code", 0) != 0:
        raise RuntimeError(f"飞书未确认 {args[0]} 操作成功")
    return response


def open_id():
    status = lark("auth", "status", "--json")
    user = (status.get("identities") or {}).get("user") or {}
    value = user.get("openId", "")
    if not value or not value.startswith("ou_"):
        raise RuntimeError("没有读到当前飞书用户的 openId，请用 lark-cli auth login 授权")
    return value


def timestamp(seconds):
    return datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="seconds")


def my_reactions(message_id, me):
    """Return only this user's reactions to this message, keyed by emoji."""
    args = ["im", "reactions", "list", "--as", "user", "--message-id", message_id,
            "--user-id-type", "open_id", "--page-size", "50", "--format", "json"]
    cursor = None
    own = {}
    while True:
        result = lark(*args, *(["--page-token", cursor] if cursor else []))
        page = result.get("data", result)
        for item in page.get("items") or []:
            user = item["operator"]
            if user["operator_type"] == "user" and user["operator_id"] == me:
                own[item["reaction_type"]["emoji_type"]] = item["reaction_id"]
        if not page.get("has_more"):
            return own
        if not page.get("page_token") or page["page_token"] == cursor:
            raise RuntimeError("未能完整读取飞书表情")
        cursor = page["page_token"]


def add_reaction(message_id, emoji):
    result = lark("im", "reactions", "create", "--as", "user", "--message-id", message_id,
                  "--format", "json", body={"reaction_type": {"emoji_type": emoji}})
    return result.get("data", result)["reaction_id"]


def remove_reaction(message_id, reaction_id):
    lark("im", "reactions", "delete", "--as", "user", "--message-id", message_id,
         "--reaction-id", reaction_id, "--format", "json")


# The CLI leaves @_all in text (often with an empty mentions list) and
# renders a rich-text all mention as an at tag. A typed display name is not a mention.
ALL_MENTION = re.compile(
    r"@_all(?![A-Za-z0-9_])"
    r"""|<at\s+user_id=["']all["']\s*>[^<]*</at>"""
)


def mentions_all(msg):
    return bool(ALL_MENTION.search(msg.get("content") or "")) or any(
        m.get("id") in ("all", "@_all") or m.get("key") == "@_all"
        for m in msg.get("mentions") or []
    )


def mentions(start, end, groups, me):
    # One user-scoped search includes both direct mentions and @all.
    args = [
        "im", "+messages-search", "--as", "user", "--at-chatter-ids", me,
        "--chat-type", "group", "--sender-type", "user", "--no-reactions",
        "--start", timestamp(start), "--end", timestamp(end),
        "--page-size", "50", "--page-all", "--format", "json",
    ]
    if groups:
        args.extend(["--chat-id", ",".join(groups)])
    response = lark(*args)
    data = response.get("data", response)
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        raise RuntimeError("无法读取消息正文，请检查 search:message 和 im:message.group_msg:get_as_user")
    pagination = (response.get("meta") or {}).get("pagination") or {}
    if data.get("has_more") or pagination.get("complete") is False:
        if end - start < 2:
            raise RuntimeError("飞书搜索结果不完整，保留查询进度")
        mid = (start + end) // 2
        yield from mentions(start, mid, groups, me)
        yield from mentions(mid, end, groups, me)
        return
    for msg in data["messages"]:
        if groups and msg.get("chat_id") not in groups:
            continue
        sender = msg.get("sender") or {}
        if msg.get("deleted") or msg.get("chat_type") == "p2p":
            continue
        if sender.get("sender_type", "user") != "user":
            continue
        # Feishu also records a real self-mention in a message sent by the user.
        if any(m.get("id") == me for m in msg.get("mentions") or []) or mentions_all(msg):
            yield msg


# Feishu expands GitHub links to [page title](url). The title can contain
# bracketed tags such as [CI] and [GPU], and is not part of the user's request.
GITHUB_LINK = re.compile(
    r"\[(?:[^\[\]\r\n]|\[[^\[\]\r\n]*\])*\]\((https://github\.com/[^\s)]+)\)",
    re.I,
)

# Match only explicit references to the upstream repository. No bare #123.
PR = re.compile(
    r"(?<![a-z0-9_./?=&-])(?:https://github\.com/vllm-project/vllm-gr/pull/|"
    r"(?:vllm-project/)?vllm-gr\s*#\s*)([1-9]\d{0,8})(?![a-z0-9_-])", re.I | re.ASCII
)
REQUEST = re.compile(
    r"(?:请|麻烦|能否|可以|方便|帮|辛苦|劳烦|求|再|重新)"
    r".{0,16}?(?:检视|审阅|评审|审查|过目|看一下|看下|看看|review(?![a-z]))"
    r"|(?:检视|评审|审阅|审查|review)\s*(?:一下|下|看看|吧|一波)"
    r"|\b(?:please|pls|plz|could you|can you|would you|kindly)\b.{0,30}?\b(?:review|take a look)\b"
    r"|\b(?:ptal|(?:re-?)?review\s+(?:please|pls|plz))\b"
    r"|^(?:检视|审阅|评审|审查|看下|看一下|看看|(?:re-?)?review)(?:\s+pr)?$",
    re.I | re.DOTALL,
)
IGNORE = re.compile(
    r"不用|无需|不需要|不要|不必|别再|先别|暂缓|暂停|稍后再|撤回|取消|先不|暂不|仅供参考"
    r"|已(?:经)?\s*(?:完成检视|检视|评审|审查|审阅|看过|合并|关闭|批准|通过|review)"
    r"|(?:检视|评审|审阅|审查|review)\s*(?:过了|好了|完了|完成|意见已|已完成)"
    r"|\b(?:do not|don't|not yet|no need|hold off|ignore|merged|closed|reviewed|draft)\b",
    re.I,
)


def requested_prs(msg):
    """Parse a personal or group-wide mention already verified by mentions()."""
    if msg.get("msg_type") not in {"text", "post"}:
        return []
    text = GITHUB_LINK.sub(r" \1 ", html.unescape(msg.get("content") or ""))
    broadcast = mentions_all(msg)
    if broadcast:
        text = ALL_MENTION.sub(" ", text).replace("@所有人", " ")
    text = re.sub(r"<at\b[^>]*>[^<]*</at>|@_user_\d+", " ", text)
    for mention in msg.get("mentions") or []:
        if name := mention.get("name"):
            text = text.replace("@" + name, " ")

    numbers = sorted({int(n) for n in PR.findall(text)})
    if not numbers:
        return []
    # A mention plus only PR references is a request. Check before removing
    # unrelated URLs so mixed messages still require explicit review intent.
    words = PR.sub(" ", text)
    if (broadcast or msg.get("mentions")) and re.fullmatch(
        r"[\s.,，。、!！:：\[\]()（）<>*`]*", words
    ):
        return numbers

    words = re.sub(r"https?://\S+", " ", words)
    words = re.sub(r"[\s,，。!！?？:：\[\]()（）<>]+", " ", words).strip()
    if IGNORE.search(words) or not REQUEST.search(words):
        return []
    return numbers
