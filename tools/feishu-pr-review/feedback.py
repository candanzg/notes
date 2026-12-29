"""Coordinate Feishu reactions per message, independently of the PR delivery queue."""

from datetime import datetime
import subprocess
import time

from desktop import GitHubError, REVIEWER, reviewed_head
from feishu import add_reaction, my_reactions, open_id, remove_reaction


def setup_feedback(db):
    # Keep the original queue schema usable by installations upgrading in place.
    db.executescript("""
        CREATE TABLE IF NOT EXISTS feedback (
            feed TEXT, message TEXT, message_id TEXT NOT NULL, ok_id TEXT,
            next_at INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(feed, message)
        );
        CREATE TABLE IF NOT EXISTS feedback_heads (
            feed TEXT, message TEXT, pr INTEGER, sha TEXT NOT NULL,
            PRIMARY KEY(feed, message, pr)
        );
        CREATE TABLE IF NOT EXISTS moved_reviews (
            pr INTEGER, queued_sha TEXT, reviewed_sha TEXT NOT NULL,
            PRIMARY KEY(pr, queued_sha)
        );
    """)


def link_message(db, feed, key, message_id):
    db.execute("INSERT OR IGNORE INTO feedback(feed, message, message_id) VALUES (?, ?, ?)",
               (feed, key, message_id))


def update_reactions(message_id, me, ok_id, *, done):
    if open_id() != me:
        raise RuntimeError("飞书账号已切换，暂停更新表情")
    own = my_reactions(message_id, me)
    if not done:
        # An empty ID acknowledges a pre-existing manual reaction. Never remove it.
        if "OK" in own or "DONE" in own:
            return ""
        return add_reaction(message_id, "OK")
    # Add first so a failed request never erases the acknowledgement.
    if "DONE" not in own:
        add_reaction(message_id, "DONE")
    if ok_id and own.get("OK") == ok_id:
        remove_reaction(message_id, ok_id)
    confirmed = my_reactions(message_id, me)
    if "DONE" not in confirmed or (ok_id and confirmed.get("OK") == ok_id):
        raise RuntimeError("尚未确认完成表情，保留同步任务")


def advance(db, feed, key, message_id, ok_id, me, log):
    rows = db.execute("""
        SELECT r.pr, h.sha, d.state, d.created
        FROM requests r LEFT JOIN feedback_heads h USING (feed, message, pr)
        LEFT JOIN deliveries d ON d.pr=r.pr AND d.sha=h.sha
        WHERE r.feed=? AND r.message=? ORDER BY r.pr
    """, (feed, key)).fetchall()
    names = ", ".join(f"#{pr}" for pr, *_ in rows)
    if not rows or any(state not in {"queued", "queued_warning", "reviewed"}
                       for _, _, state, _ in rows):
        log(f"{names} 有跳过或未确认的投递，不标记整条消息完成")
        return None

    pending = [row for row in rows if row[2] != "reviewed"]
    if pending and ok_id is None:
        ok_id = update_reactions(message_id, me, None, done=False)
        with db:
            db.execute("UPDATE feedback SET ok_id=? WHERE feed=? AND message=?",
                       (ok_id, feed, key))
        log(f"{names} 已确认投递，原消息已标记")
        return 90

    for pr, sha, _, created in pending:
        actual = reviewed_head(pr, sha, created)
        if actual:
            with db:
                db.execute("UPDATE deliveries SET state='reviewed' WHERE pr=? AND sha=?",
                           (pr, sha))
                if actual != sha:
                    db.execute("INSERT OR REPLACE INTO moved_reviews VALUES (?, ?, ?)",
                               (pr, sha, actual))
            log(f"#{pr} 投递 {sha[:10]}，已找到 {REVIEWER} 对 {actual[:10]} 的检视结果")
        else:
            # The desktop thread processes PRs sequentially. Do not poll the entire
            # backlog while the first PR is still under review.
            return 150 if time.time() - created < 3600 else 900

    update_reactions(message_id, me, ok_id, done=True)
    log(f"{names} 已全部检视，原消息已标记 DONE")
    return None


def feedback_step(db, feed, me, log, message=None):
    """Process one due message. Claim it briefly to avoid duplicate concurrent writes."""
    now = int(time.time())
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""
            SELECT message, message_id, ok_id FROM feedback f
            WHERE f.feed=? AND f.next_at<=? AND (? IS NULL OR f.message=?)
              AND NOT EXISTS (SELECT 1 FROM requests r WHERE r.feed=f.feed
                              AND r.message=f.message AND r.due IS NOT NULL)
            ORDER BY next_at LIMIT 1
        """, (feed, now, message, message)).fetchone()
        if not row:
            return False
        key, message_id, ok_id = row
        db.execute("UPDATE feedback SET next_at=? WHERE feed=? AND message=?",
                   (now + 300, feed, key))
    try:
        delay = advance(db, feed, key, message_id, ok_id, me, log)
    except GitHubError as exc:
        retry = max(int(time.time()) + 60, exc.retry_at)
        log(f"{exc}，将在 {datetime.fromtimestamp(retry):%H:%M:%S} 重试核对检视结果")
        delay = retry - int(time.time())
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired) as exc:
        # Never retry the desktop delivery to fix a reaction or GitHub read failure.
        log(f"检视结果或表情同步失败 ({type(exc).__name__})，稍后重试")
        delay = 180
    with db:
        if delay is None:
            db.execute("DELETE FROM feedback_heads WHERE feed=? AND message=?", (feed, key))
            db.execute("DELETE FROM feedback WHERE feed=? AND message=?", (feed, key))
        else:
            db.execute("UPDATE feedback SET next_at=? WHERE feed=? AND message=?",
                       (int(time.time()) + delay, feed, key))
    return True
