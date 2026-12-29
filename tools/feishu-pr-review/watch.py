"""Poll Feishu once per minute and deliver review requests to the Codex desktop app."""

import argparse
from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import threading
import time
from uuid import UUID

from desktop import GitHubError, REVIEWER, desktop_cli, enqueue, github, pull_head
from feedback import feedback_step, link_message, setup_feedback
from feishu import mentions, mentions_all, open_id, requested_prs


STATE = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "state")) / "FeishuGrReview"
INTERVAL = 60
OVERLAP = 300
INITIAL_LOOKBACK = 2 * 60 * 60
LABEL = {
    "sending": "投递中或上次被中断，请在桌面核对",
    "uncertain": "投递状态不明，请在桌面核对，未自动重发",
    "queued_warning": "已入队，CLI 有警告，请打开目标会话确认是否已唤醒",
    "queued": "已入队，检视和评论结果见桌面会话",
    "reviewed": "已核对 GitHub 检视结果",
    "cancelled": "已取消投递，未检视",
}


def log(message):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}", flush=True)


def parse_thread(raw):
    """Accept a local conversation UUID or a Codex desktop conversation link."""
    value = raw.strip().removeprefix("codex://threads/").rstrip("/")
    try:
        thread = UUID(value)
    except ValueError:
        raise ValueError("请输入目标 Codex 本地对话的 UUID，或 codex://threads/ 后接 UUID") from None
    if not thread.int:
        raise ValueError("目标对话的 UUID 不能全为零")
    return str(thread)


def configure_thread(value):
    if not value:
        try:
            value = input("请粘贴目标 Codex 本地对话的 UUID 或 codex://threads/ 链接：")
        except EOFError:
            raise ValueError("请在交互终端运行 setup，或传入 --thread") from None
    target = parse_thread(value)
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / "thread.txt").write_text(target + "\n", encoding="ascii")
    print(f"已绑定本机对话 {target}。未启动监听，可先运行 python watch.py doctor。")


def configured_thread(override=None):
    if override is not None:
        return parse_thread(override)
    try:
        return parse_thread((STATE / "thread.txt").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise RuntimeError("尚未绑定本机对话，请先运行 python watch.py setup") from None


def doctor(thread):
    """Check capabilities without sending a task or changing the polling cursor."""
    print(f"目标对话 {thread}（请在桌面端核对）")
    print(f"支持 queue 命令的 Codex CLI {desktop_cli()}")
    me = open_id()
    now = int(time.time())
    list(mentions(now - 60, now, [], me))
    print("飞书登录和群聊提及搜索可用")
    if not isinstance(github("pulls?state=open&per_page=1"), list):
        raise RuntimeError("未能读取目标仓库的 PR 列表")
    print(f"GitHub 查询可用，检视账号 {REVIEWER}。未投递、评论或修改表情。")


def database():
    STATE.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(STATE / "watch.sqlite3", timeout=15)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS progress (
            feed TEXT PRIMARY KEY, started INTEGER NOT NULL, cursor INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS requests (
            feed TEXT, message TEXT, pr INTEGER, due INTEGER, PRIMARY KEY(feed, message, pr)
        );
        CREATE TABLE IF NOT EXISTS deliveries (
            pr INTEGER, sha TEXT, thread TEXT, state TEXT, created INTEGER, PRIMARY KEY(pr, sha)
        );
    """)
    setup_feedback(db)
    return db


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def feed_key(me, thread, groups):
    return digest("|".join([me, thread, *sorted(groups)]))


def queue_requests(db, feed, jobs):
    now = int(time.time())
    added_count = 0
    for message_id, numbers in jobs.items():
        key = digest(message_id)
        added = db.executemany(
            "INSERT OR IGNORE INTO requests(feed, message, pr, due) VALUES (?, ?, ?, ?)",
            [(feed, key, number, now) for number in numbers],
        ).rowcount
        if added:
            link_message(db, feed, key, message_id)
            added_count += added
    return added_count


def poll(db, feed, me, groups):
    now = int(time.time())
    since, last = db.execute("SELECT started, cursor FROM progress WHERE feed=?", (feed,)).fetchone()
    if now <= last:
        return
    if open_id() != me:
        raise RuntimeError("飞书账号已切换，请恢复原账号或重启脚本")
    # Advance the cursor only when all pages and the local queue are committed together.
    seen = set()
    jobs = {}
    for msg in mentions(max(since, last - OVERLAP), now, groups, me):
        seen.add(msg["message_id"])
        if numbers := requested_prs(msg):
            jobs[msg["message_id"]] = numbers
    with db:
        added = queue_requests(db, feed, jobs)
        db.execute("UPDATE progress SET cursor=max(cursor, ?) WHERE feed=?", (now, feed))
    log(f"飞书查询成功（含回查），提及 {len(seen)} 条，匹配 {len(jobs)} 条，新增检视请求 {added} 个")


def deliver(db, exe, thread, number):
    sha = pull_head(number)
    if not sha:
        log(f"#{number} 跳过，未找到目标仓库中的开放、非草稿 PR")
        return
    # Record the claim before launching the external command, even across restarts.
    with db:
        db.execute("BEGIN IMMEDIATE")
        # A previous queued URL may have been reviewed at this newer head.
        prior = db.execute(
            "SELECT queued_sha FROM moved_reviews WHERE pr=? AND reviewed_sha=? LIMIT 1",
            (number, sha),
        ).fetchone()
        if prior:
            log(f"#{number} {sha[:10]} 已在之前的请求中检视，跳过投递")
            return prior[0]
        claimed = db.execute(
            "INSERT OR IGNORE INTO deliveries VALUES (?, ?, ?, 'sending', ?)",
            (number, sha, thread, int(time.time())),
        ).rowcount
    if not claimed:
        log(f"#{number} {sha[:10]} 已有投递记录，跳过")
        return sha
    try:
        state = enqueue(exe, thread, number)
    except (OSError, subprocess.TimeoutExpired):
        state = "uncertain"
    with db:
        db.execute("UPDATE deliveries SET state=? WHERE pr=? AND sha=?", (state, number, sha))
    log(f"#{number} {sha[:10]} {LABEL[state]}")
    return sha


def dispatch(db, feed, exe, thread, message, number):
    try:
        sha = deliver(db, exe, thread, number)
        due = None
    except GitHubError as exc:
        sha, due = None, max(int(time.time()) + 60, exc.retry_at)
        log(f"#{number} {exc}，将在 {datetime.fromtimestamp(due):%H:%M:%S} 重试查询")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log(f"#{number} 查询 GitHub 失败 ({exc})，两分钟后重试")
        sha, due = None, int(time.time()) + 120
    with db:
        db.execute("UPDATE requests SET due=? WHERE feed=? AND message=? AND pr=?",
                   (due, feed, message, number))
        if sha:
            db.execute("INSERT OR IGNORE INTO feedback_heads VALUES (?, ?, ?, ?)",
                       (feed, message, number, sha))


def worker(stop, feed, exe, thread, me):
    db = database()
    try:
        while not stop.is_set():
            job = db.execute(
                "SELECT message, pr FROM requests WHERE feed=? AND due<=? ORDER BY due LIMIT 1",
                (feed, int(time.time())),
            ).fetchone()
            if job:
                dispatch(db, feed, exe, thread, *job)
            elif not feedback_step(db, feed, me, log):
                stop.wait(2)
    finally:
        db.close()


def initialize_progress(db, feed, from_now):
    start = int(time.time()) - (0 if from_now else INITIAL_LOOKBACK)
    with db:
        inserted = db.execute("INSERT OR IGNORE INTO progress VALUES (?, ?, ?)",
                              (feed, start, start)).rowcount
    if from_now:
        log("新范围从现在开始监听" if inserted else "已有监听进度，继续从上次成功的位置补查")


def watch(groups, thread, *, from_now=False):
    exe = desktop_cli()
    me = open_id()
    feed = feed_key(me, thread, groups)
    db = database()
    initialize_progress(db, feed, from_now)
    log(f"桌面 CLI {exe}")
    log(f"自动检视已启动，每分钟查询 @我 和 @所有人，目标会话 {thread}，按 Ctrl+C 停止")
    stop = threading.Event()
    sender = threading.Thread(target=worker, args=(stop, feed, exe, thread, me))
    sender.start()
    try:
        while sender.is_alive():
            start = time.monotonic()
            try:
                poll(db, feed, me, groups)
            except (RuntimeError, ValueError, OSError, KeyError, subprocess.TimeoutExpired) as exc:
                log(f"飞书查询失败，保留进度并在下一轮重试。{exc}")
            stop.wait(max(1, INTERVAL - (time.monotonic() - start)))
        raise RuntimeError("投递线程已停止，请检查上面的错误")
    except KeyboardInterrupt:
        log("停止轮询，等待当前投递结束")
    finally:
        stop.set()
        sender.join()
        db.close()


def check_recent(groups, hours, *, thread=None):
    end = int(time.time())
    me = open_id()
    seen = set()
    candidates = set()
    jobs = {}
    print(f"查询区间 {datetime.fromtimestamp(end - hours * 3600)} 至 {datetime.fromtimestamp(end)}")
    for msg in mentions(end - hours * 3600, end, groups, me):
        if msg["message_id"] in seen:
            continue
        seen.add(msg["message_id"])
        numbers = requested_prs(msg)
        if numbers:
            jobs[msg["message_id"]] = numbers
        candidates.update(numbers)
        prs = ", ".join(f"#{n}" for n in numbers) or "跳过"
        chat = "".join(c for c in (msg.get("chat_name") or "") if c.isprintable())
        target = "@所有人" if mentions_all(msg) else "@我"
        print(msg.get("create_time", ""), msg.get("chat_id", ""), chat, target, prs)
    print(f"共 {len(seen)} 条群聊提及（@我 或 @所有人），匹配 {len(candidates)} 个 PR。")
    if thread and candidates:
        submit_batch(desktop_cli(), me, groups, jobs, thread)


def trial(groups, thread):
    """Handle the next matching personal or group-wide mention only."""
    exe = desktop_cli()
    me = open_id()
    start = int(time.time())
    # Resolve credentials and check search permissions before announcing readiness.
    list(mentions(start - 60, start, groups, me))
    start = int(time.time()) + 1
    log("实验已就绪，等待群里 @你 或 @所有人 的检视请求，也支持本人 @自己")
    seen = set()
    try:
        while True:
            time.sleep(12)
            end = int(time.time())
            try:
                if open_id() != me:
                    raise RuntimeError("飞书账号发生变化")
                batch = list(mentions(start, end, groups, me))
            except (RuntimeError, ValueError, OSError, KeyError, subprocess.TimeoutExpired) as exc:
                log(f"查询失败，将重试。{exc}")
                continue
            for msg in sorted(batch, key=lambda m: m.get("create_time", "")):
                mid = msg["message_id"]
                if mid in seen:
                    continue
                numbers = requested_prs(msg)
                if not numbers:
                    seen.add(mid)
                    log("收到群聊提及，但未匹配到 vllm-gr 检视请求，继续等待")
                    continue
                log("命中 " + ", ".join(f"#{n}" for n in numbers))
                submit_batch(exe, me, groups, {mid: numbers}, thread)
                return
    except KeyboardInterrupt:
        log("实验已停止")


def submit_batch(exe, me, groups, jobs, thread):
    feed = feed_key(me, thread, groups)
    db = database()
    try:
        with db:
            queue_requests(db, feed, jobs)
        # Only this batch is eligible. Do not poll Feishu for more work in once mode.
        pending = {digest(mid) for mid in jobs}
        while pending:
            for key in list(pending):
                rows = db.execute(
                    "SELECT pr FROM requests WHERE feed=? AND message=? AND due<=? ORDER BY pr",
                    (feed, key, int(time.time())),
                ).fetchall()
                for (pr,) in rows:
                    dispatch(db, feed, exe, thread, key, pr)
                feedback_step(db, feed, me, log, key)
                if not db.execute("SELECT 1 FROM feedback WHERE feed=? AND message=?",
                                  (feed, key)).fetchone():
                    pending.remove(key)
            if pending:
                time.sleep(5)
    except KeyboardInterrupt:
        log("本次等待已停止，未完成的表情同步会在相同范围的监听中继续")
    finally:
        db.close()


def status():
    db = database()
    try:
        pending = db.execute("SELECT count(*) FROM requests WHERE due IS NOT NULL").fetchone()[0]
        feedback = db.execute("SELECT count(*) FROM feedback").fetchone()[0]
        print(f"待投递请求 {pending}，待同步表情的消息 {feedback}，最近 20 条投递记录如下")
        for pr, sha, thread, state, created, actual in db.execute(
            "SELECT d.*, m.reviewed_sha FROM deliveries d LEFT JOIN moved_reviews m "
            "ON d.pr=m.pr AND d.sha=m.queued_sha ORDER BY d.created DESC LIMIT 20"
        ):
            version = sha[:10] + (f" → {actual[:10]}" if actual else "")
            print(datetime.fromtimestamp(created), f"#{pr}", version, thread, LABEL[state])
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    setup = modes.add_parser("setup", help="将目标对话 UUID 保存到本机，不启动监听")
    check = modes.add_parser("doctor", help="只读检查桌面 CLI、飞书搜索和 GitHub 查询")
    preview = modes.add_parser("scan", help="只查飞书和显示匹配结果")
    preview.add_argument("--hours", default=24, type=int)
    once = modes.add_parser("once", help="投递一批请求，等表情同步完成后退出")
    once.add_argument("--hours", default=2, type=int)
    experiment = modes.add_parser("trial", help="实际投递下一条匹配请求，等表情同步后退出")
    live = modes.add_parser("watch", help="持续监听，投递检视并按桌面规则发布评论")
    live.add_argument("--from-now", action="store_true", help="新监听范围从现在开始，已有进度不变")
    for mode in (setup, check, once, experiment, live):
        mode.add_argument("--thread", help="目标 Codex 本地对话 UUID，只有 setup 会保存")
    scope = live.add_mutually_exclusive_group(required=True)
    scope.add_argument("--all-groups", action="store_true", help="所有你能搜索的群聊")
    for group in (scope, preview, once, experiment):
        group.add_argument("--chat-id", action="append", default=[], help="可重复指定群 ID")
    modes.add_parser("status", help="查看本机投递状态")
    args = parser.parse_args()
    if args.mode == "setup":
        return configure_thread(args.thread)
    if args.mode == "status":
        return status()
    if args.mode == "doctor":
        return doctor(configured_thread(args.thread))
    if any(not re.fullmatch(r"oc_[A-Za-z0-9_-]+", cid) for cid in args.chat_id):
        parser.error("群 ID 应当以 oc_ 开头")
    if args.mode in {"scan", "once"}:
        if args.hours < 1:
            parser.error("--hours 应为正整数")
        target = configured_thread(args.thread) if args.mode == "once" else None
        return check_recent(args.chat_id, args.hours, thread=target)
    thread = configured_thread(args.thread)
    if args.mode == "trial":
        return trial(args.chat_id, thread)
    watch(args.chat_id, thread, from_now=args.from_now)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        raise SystemExit(str(exc)) from None
