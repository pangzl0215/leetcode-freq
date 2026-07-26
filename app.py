"""
LeetCode Hot 100 tracker.

单文件 Flask，数据全部落 JSON。跑：
    python app.py
然后访问 http://localhost:5001
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import (
    Flask,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
CONFIG_PATH = ROOT / "config.json"
CONFIG_LOCAL_PATH = ROOT / "config.local.json"
PROBLEMS_PATH = DATA_DIR / "problems.json"
PROGRESS_PATH = DATA_DIR / "progress.json"
PROGRESS_LOCAL_PATH = DATA_DIR / "progress.local.json"

STATUS_TODO = "todo"        # 未刷
STATUS_FORGOT = "forgot"    # 🔴 思路忘（新刷或重刷完从这里起步进复习队列）
STATUS_SHAKY = "shaky"      # 仅兼容旧数据，读取时按卡住处理
STATUS_SOLID = "solid"      # 🟢 稳
STATUS_ARCHIVED = "archived"  # 归档，不再复习

SCORE_EASY = "easy"     # 😄 秒A
SCORE_OK = "ok"         # 仅兼容旧数据，读取时按卡住处理
SCORE_HARD = "hard"     # 😩 卡住

app = Flask(__name__)


@app.before_request
def reject_removed_pages():
    removed_paths = ("/cheatsheet", "/calendar")
    if request.path.startswith(removed_paths):
        abort(404)


# ---------- I/O ----------

def load_json(path: Path, default):
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        text = f.read().strip()
        if not text:
            return default
        return json.loads(text)


def save_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


def _today() -> date:
    """返回"今天"的日期，考虑用户配置的 day_boundary_hour（一天何时结束）。

    默认 4（04:00）—— 当天 04:00 到次日 03:59:59 算同一个学习日。
    值域 [0, 6]，允许 0.5 步长（例如 3.5 → 03:30）。
    """
    boundary = float(load_config().get("day_boundary_hour", 4))
    if boundary <= 0:
        return date.today()
    now = datetime.now()
    boundary_hour = int(boundary)
    boundary_minute = int(round((boundary - boundary_hour) * 60))
    threshold = now.replace(hour=boundary_hour, minute=boundary_minute, second=0, microsecond=0)
    if now < threshold:
        return (now - timedelta(days=1)).date()
    return now.date()


def _load_dotenv() -> None:
    """极简 .env 解析器：只支持 KEY=VALUE，不支持 quoting/interp。"""
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip()
        # 剥掉可选的引号
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        os.environ.setdefault(k, v)


_load_dotenv()


def load_config() -> dict:
    """读 config.json，config.local.json 里同名字段覆盖之。

    敏感字段（feishu webhook / secret 等）从 .env 环境变量读，不走 config 文件。
    """
    base = load_json(CONFIG_PATH, {})
    local = load_json(CONFIG_LOCAL_PATH, {})
    base.update(local)
    # 敏感字段从环境变量注入
    if os.environ.get("FEISHU_WEBHOOK"):
        base["feishu_webhook"] = os.environ["FEISHU_WEBHOOK"]
    if os.environ.get("FEISHU_SECRET"):
        base["feishu_secret"] = os.environ["FEISHU_SECRET"]
    return base


def load_problems() -> list[dict]:
    """返回扁平列表，附上 category 字段。"""
    raw = load_json(PROBLEMS_PATH, {"categories": []})
    flat = []
    for cat in raw["categories"]:
        for p in cat["problems"]:
            flat.append({**p, "category": cat["name"]})
    return flat


def load_categories() -> list[dict]:
    """带上 category 名的原始分类结构。"""
    return load_json(PROBLEMS_PATH, {"categories": []})["categories"]


def load_progress() -> dict:
    """读进度：优先 progress.local.json，回退到 progress.json。

    progress.local.json 是你私人的刷题进度，不进 git；
    progress.json 是公开仓库里的空 seed。
    """
    if PROGRESS_LOCAL_PATH.exists():
        return load_json(PROGRESS_LOCAL_PATH, {})
    return load_json(PROGRESS_PATH, {})


def _progress_write_path() -> Path:
    """写进度时首选 local；如果 local 从未存在过，写 seed 那份。"""
    if PROGRESS_LOCAL_PATH.exists() or (DATA_DIR / ".use_local_progress").exists():
        return PROGRESS_LOCAL_PATH
    return PROGRESS_PATH


def save_progress(prog: dict) -> None:
    save_json(_progress_write_path(), prog)


# ---------- SM-2 遗忘曲线 ----------

def _intervals() -> list[int]:
    """仅用于把连续间隔映射成旧版 UI 的“阶段”，不参与排期。"""
    return load_config().get("review_intervals_days", [1, 2, 4, 7, 15, 30, 60])


def _sm2_state(entry: dict) -> dict:
    """读取 SM-2 状态；旧进度会在下一次反馈时自动迁移。"""
    state = entry.get("sm2")
    if isinstance(state, dict):
        return {
            "repetitions": max(0, int(state.get("repetitions", 0))),
            "easiness_factor": max(1.3, float(state.get("easiness_factor", 2.5))),
            "interval_days": max(0, int(state.get("interval_days", 0))),
        }
    return {
        "repetitions": max(0, int(entry.get("review_count", 0))),
        "easiness_factor": 2.5,
        "interval_days": max(0, int(entry.get("review_interval_days", 0))),
    }


def _sm2_review(state: dict, quality: int) -> tuple[dict, int]:
    """保守版 SM-2：卡住=0，很稳=5，并限制早期增长速度。"""
    repetitions = int(state["repetitions"])
    easiness = float(state["easiness_factor"])
    previous_interval = int(state["interval_days"])
    if quality < 3:
        repetitions = 0
        interval = 1
    else:
        repetitions += 1
        if repetitions == 1:
            interval = int(load_config().get("sm2", {}).get("first_interval_days", 3))
        elif repetitions == 2:
            interval = int(load_config().get("sm2", {}).get("second_interval_days", 6))
        else:
            growth_cap = float(load_config().get("sm2", {}).get("maximum_growth_factor", 2.0))
            interval = max(1, round(previous_interval * min(easiness, growth_cap)))

    easiness = max(
        1.3,
        easiness + (0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02)),
    )
    maximum = int(load_config().get("sm2", {}).get("maximum_interval_days", 180))
    interval = min(interval, maximum)
    return {
        "repetitions": repetitions,
        "easiness_factor": round(easiness, 4),
        "interval_days": interval,
    }, interval


def _apply_sm2(entry: dict, quality: int) -> tuple[int, dict]:
    state, interval = _sm2_review(_sm2_state(entry), quality)
    today = _today()
    entry["last_done"] = today.isoformat()
    entry["review_interval_days"] = interval
    entry["review_stage"] = _stage_for_interval(interval)
    entry["next_review"] = (today + timedelta(days=interval)).isoformat()
    entry["sm2"] = state
    entry.pop("fsrs_card", None)
    entry.pop("fsrs", None)
    return interval, state


def _stage_for_interval(interval: int) -> int:
    """把动态间隔映射到展示用阶段，不参与实际调度。"""
    return max(0, sum(1 for days in _intervals() if days <= interval) - 1)


def _next_review_date(stage: int) -> str:
    """stage 从 0 开始，最高档持续按最后一个间隔复习。"""
    intervals = _intervals()
    stage = min(stage, len(intervals) - 1)
    delta = intervals[stage]
    return (_today() + timedelta(days=delta)).isoformat()


def _default_entry() -> dict:
    return {
        "status": STATUS_TODO,
        "history": [],
        "review_stage": -1,
        "review_interval_days": 0,
        "review_count": 0,
        "next_review": "",
        "last_done": "",
        "daily_assigned_on": "",
    }


def apply_first_solve(entry: dict, status: str) -> dict:
    """首次刷题：卡住=0，很稳=5，由 SM-2 计算下次日期。"""
    today = _today().isoformat()
    quality = 5 if status == STATUS_SOLID else 0
    entry["sm2"] = {"repetitions": 0, "easiness_factor": 2.5, "interval_days": 0}
    entry["status"] = status
    entry["review_count"] = 0
    interval, state = _apply_sm2(entry, quality)
    entry["history"].append({
        "date": today, "action": "solve", "status": status,
        "sm2_quality": quality, "interval_days": interval,
        "easiness_factor": state["easiness_factor"],
    })
    return entry


def apply_review(entry: dict, score: str) -> dict:
    """复习反馈叠加已有记忆状态，并由 SM-2 重新排期。"""
    today = _today().isoformat()
    quality = 5 if score == SCORE_EASY else 0
    interval, state = _apply_sm2(entry, quality)
    entry["review_count"] = int(entry.get("review_count", 0)) + 1
    entry["history"].append({
        "date": today, "action": "review", "score": score,
        "sm2_quality": quality, "interval_days": interval,
        "easiness_factor": state["easiness_factor"],
    })
    entry["status"] = STATUS_SOLID if quality == 5 else STATUS_FORGOT
    return entry


# ---------- 今日看板动态计算 ----------

def _get_status(prog: dict, pid: int) -> str:
    status = prog.get(str(pid), {}).get("status", STATUS_TODO)
    return STATUS_FORGOT if status == STATUS_SHAKY else status


def _get_next_review(prog: dict, pid: int) -> str:
    return prog.get(str(pid), {}).get("next_review", "")


def _daily_quota() -> int:
    cfg = load_config().get("daily_quota", {"weekday": 3, "weekend": 6})
    is_weekend = _today().weekday() >= 5
    return cfg["weekend"] if is_weekend else cfg["weekday"]


def _done_today(prog: dict) -> tuple[set[int], set[int]]:
    """今天完成的 pid 集合，拆成 (solved_ids, reviewed_ids)。

    - solve：新题第一次刷完 → 消耗新题配额
    - review：复习到期的题 → 不消耗新题配额（复习自成一路）
    - 推迟 / 归档：都不算完成

    返回两个 disjoint 集合。同一天既 solve 又 review 同一题（极端情况）
    只算 solve。
    """
    today = _today().isoformat()
    solved: set[int] = set()
    reviewed: set[int] = set()
    for pid, entry in prog.items():
        pid_int = int(pid)
        for h in entry.get("history", []):
            if h.get("date") != today:
                continue
            action = h.get("action")
            if action == "solve":
                solved.add(pid_int)
                reviewed.discard(pid_int)
                break
            elif action == "review":
                if pid_int not in solved:
                    reviewed.add(pid_int)
    return solved, reviewed


def _balanced_pick(todo_pool: list[dict], n: int) -> list[dict]:
    """从未刷池里按难度尽量均衡挑 n 道。

    策略：给每档难度定一个 target 数（大致贴合 hot100 简/中/困 = 20/68/12
    的分布 + "别一天全一种" 的诉求），先按 target 取，池子空了再用其他档补。
    保持返回顺序 = todo_pool 里的原顺序（沿用分类推进感）。
    """
    targets_by_n = {
        1: {"简单": 0, "中等": 1, "困难": 0},
        2: {"简单": 1, "中等": 1, "困难": 0},
        3: {"简单": 1, "中等": 1, "困难": 1},
        4: {"简单": 1, "中等": 2, "困难": 1},
        5: {"简单": 2, "中等": 2, "困难": 1},
        6: {"简单": 2, "中等": 3, "困难": 1},
    }
    target = targets_by_n.get(n)
    if target is None:
        # 大 quota 场景：按 2:6:2 大致分
        target = {
            "简单": max(1, n // 4),
            "中等": max(1, n // 2),
            "困难": max(1, n // 6),
        }

    by_diff: dict[str, list[dict]] = {"简单": [], "中等": [], "困难": []}
    for p in todo_pool:
        by_diff.setdefault(p["difficulty"], []).append(p)

    picked_ids: set[int] = set()
    for diff, need in target.items():
        for p in by_diff.get(diff, [])[:need]:
            picked_ids.add(p["id"])

    # 不够 n 个 → 按 todo_pool 原顺序补
    if len(picked_ids) < n:
        for p in todo_pool:
            if len(picked_ids) >= n:
                break
            picked_ids.add(p["id"])

    # 保持原顺序返回，且截断到 n
    return [p for p in todo_pool if p["id"] in picked_ids][:n]


def _ensure_daily_new_assignments(problems: list[dict], prog: dict) -> tuple[list[dict], list[dict]]:
    """每天固定分配 3 道新题，并把之前未完成的题继续留在题单。

    返回 (今日新分配, 往日遗留)。同一天重复刷新不会重复抽题。
    """
    today = _today().isoformat()
    assigned_today: list[dict] = []
    carried_over: list[dict] = []
    assigned_today_count = 0

    for problem in problems:
        entry = prog.get(str(problem["id"]), {})
        assigned_on = entry.get("daily_assigned_on", "")
        if assigned_on == today:
            assigned_today_count += 1
        if _get_status(prog, problem["id"]) != STATUS_TODO:
            continue
        if assigned_on == today:
            assigned_today.append(problem)
        elif assigned_on and assigned_on < today:
            carried_over.append(problem)

    missing = max(0, 3 - assigned_today_count)
    if missing:
        unassigned_pool = [
            problem for problem in problems
            if _get_status(prog, problem["id"]) == STATUS_TODO
            and not prog.get(str(problem["id"]), {}).get("daily_assigned_on")
        ]
        picked = _balanced_pick(unassigned_pool, missing)
        for problem in picked:
            entry = prog.get(str(problem["id"]), _default_entry())
            entry["daily_assigned_on"] = today
            prog[str(problem["id"])] = entry
        if picked:
            save_progress(prog)
            assigned_today.extend(picked)

    return assigned_today, carried_over


def _estimate_finish(todo_left: int, weekday_q: int, weekend_q: int, done_today: int, quota_today: int) -> dict:
    """精确日历模拟：从今天剩余配额开始，逐日按 weekday/weekend 扣，算完成日。

    返回:
        {
          "days_left": int | None,      # 距离刷完还有几天（含今天）；None = 无解
          "finish_date": "YYYY-MM-DD" | None,
          "reachable": bool,            # False = 配额全 0 时 unreachable
        }
    """
    if todo_left <= 0:
        return {"days_left": 0, "finish_date": _today().isoformat(), "reachable": True}
    if weekday_q <= 0 and weekend_q <= 0:
        return {"days_left": None, "finish_date": None, "reachable": False}

    remaining = todo_left
    # 今天：能挤出来的 = quota_today - done_today (最少 0)
    today = _today()
    today_slot = max(0, quota_today - done_today)
    if today_slot > 0:
        remaining -= min(remaining, today_slot)
        if remaining <= 0:
            return {"days_left": 0, "finish_date": today.isoformat(), "reachable": True}

    # 从明天开始逐日累计
    d = today
    days_counted = 0    # 从今天起过了几个整天
    max_iter = 3650     # 硬顶 10 年，防止死循环
    while remaining > 0 and days_counted < max_iter:
        d = d + timedelta(days=1)
        days_counted += 1
        slot = weekend_q if d.weekday() >= 5 else weekday_q
        if slot <= 0:
            continue
        remaining -= min(remaining, slot)

    if remaining > 0:
        return {"days_left": None, "finish_date": None, "reachable": False}
    return {
        "days_left": days_counted,
        "finish_date": d.isoformat(),
        "reachable": True,
    }


def build_dashboard() -> dict:
    """动态构造今日看板。"""
    problems = load_problems()
    prog = load_progress()
    today = _today().isoformat()
    overdue_days = load_config().get("overdue_alert_days", 3)

    by_id = {p["id"]: p for p in problems}
    today_new, carried_new = _ensure_daily_new_assignments(problems, prog)
    solved_today_ids, reviewed_today_ids = _done_today(prog)
    done_today_ids = solved_today_ids | reviewed_today_ids

    # 到期复习：next_review <= today 且状态在复习队列内
    due_review = []
    overdue = []
    for pid_str, entry in prog.items():
        if entry.get("status") in (STATUS_ARCHIVED, STATUS_TODO):
            continue
        nr = entry.get("next_review", "")
        if not nr:
            continue
        pid = int(pid_str)
        if pid in done_today_ids:
            continue
        if nr <= today:
            item = {**by_id.get(pid, {"id": pid, "title": "?", "difficulty": "?"}),
                    "status": entry["status"],
                    "next_review": nr,
                    "review_stage": entry.get("review_stage", 0)}
            due_review.append(item)
            # 逾期红牌
            try:
                if (_today() - date.fromisoformat(nr)).days > overdue_days:
                    overdue.append(pid)
            except ValueError:
                pass

    # 复习题按阶段升序；同阶段先显示更早到期的题，再按题号排列。
    due_review.sort(key=lambda item: (
        item.get("review_stage", 0),
        item.get("next_review", ""),
        item.get("id", 0),
    ))

    # 未刷题只做数量统计；新题由用户从题库中自主选择。
    todo_pool = []
    for p in problems:
        if _get_status(prog, p["id"]) == STATUS_TODO:
            todo_pool.append(p)
    # 逾期数（红牌题的 id 集）
    overdue_set = set(overdue)
    for r in due_review:
        r["is_overdue"] = r["id"] in overdue_set

    # 三日复习窗口：逾期（截至昨天）、今天到期、明天到期。
    tomorrow = (_today() + timedelta(days=1)).isoformat()
    review_yesterday = sorted(
        (item for item in due_review if item["next_review"] < today),
        key=lambda item: (item["next_review"], item["id"]),
    )
    review_today = sorted(
        (item for item in due_review if item["next_review"] == today),
        key=lambda item: item["id"],
    )
    review_tomorrow = []
    for pid_str, entry in prog.items():
        if entry.get("status") in (STATUS_ARCHIVED, STATUS_TODO):
            continue
        if entry.get("next_review") != tomorrow:
            continue
        pid = int(pid_str)
        if pid in done_today_ids:
            continue
        review_tomorrow.append({
            **by_id.get(pid, {"id": pid, "title": "?", "difficulty": "?"}),
            "status": entry["status"],
            "next_review": tomorrow,
            "review_stage": entry.get("review_stage", 0),
        })
    review_tomorrow.sort(key=lambda item: item["id"])

    total = len(problems)
    counts = {
        STATUS_TODO: sum(1 for p in problems if _get_status(prog, p["id"]) == STATUS_TODO),
        STATUS_FORGOT: sum(1 for p in problems if _get_status(prog, p["id"]) == STATUS_FORGOT),
        STATUS_SHAKY: 0,
        STATUS_SOLID: sum(1 for p in problems if _get_status(prog, p["id"]) == STATUS_SOLID),
        STATUS_ARCHIVED: sum(1 for p in problems if _get_status(prog, p["id"]) == STATUS_ARCHIVED),
    }

    # 今天已完成题单：记录本次反馈、更新后的间隔和下次复习日期。
    result_labels = {
        STATUS_FORGOT: "卡住", STATUS_SHAKY: "卡住", STATUS_SOLID: "很稳",
        SCORE_HARD: "卡住", SCORE_OK: "卡住", SCORE_EASY: "很稳",
    }
    completed_today = []
    for pid in sorted(done_today_ids):
        entry = prog.get(str(pid), {})
        today_actions = [h for h in entry.get("history", []) if h.get("date") == today and h.get("action") in ("solve", "review")]
        if not today_actions:
            continue
        latest = today_actions[-1]
        result = latest.get("score") or latest.get("status", "")
        completed_today.append({
            **by_id.get(pid, {"id": pid, "title": "?", "difficulty": "?", "slug": "", "category": "?"}),
            "result": result_labels.get(result, result),
            "status": entry.get("status", STATUS_TODO),
            "review_stage": entry.get("review_stage", 0),
            "review_interval_days": entry.get("review_interval_days", 0),
            "next_review": entry.get("next_review", ""),
            "action": latest.get("action"),
        })
    completed_today.sort(key=lambda item: (
        item.get("review_stage", 0),
        item.get("id", 0),
    ))

    # "整日空档"检测：昨天原本有复习到期,但一道题都没做过。
    # 命中时前端会弹提示,询问是否整体后移一天(见 /api/shift-forward)。
    # 平移后昨天的 next_review 会清零,横幅自动消失,不需要 dismiss 状态。
    yesterday_iso = (_today() - timedelta(days=1)).isoformat()
    y_pending = 0
    y_had_activity = False
    for pid_str, entry in prog.items():
        if entry.get("status") not in (STATUS_ARCHIVED, STATUS_TODO):
            if entry.get("next_review") == yesterday_iso:
                y_pending += 1
        for h in entry.get("history", []):
            if h.get("date") == yesterday_iso and h.get("action") in ("solve", "review"):
                y_had_activity = True
                break
    skipped_yesterday = None
    if y_pending > 0 and not y_had_activity:
        skipped_yesterday = {"date": yesterday_iso, "review_count": y_pending}

    return {
        "date": today,
        "is_weekend": _today().weekday() >= 5,
        "done_today": sorted(done_today_ids),
        "solved_today": sorted(solved_today_ids),
        "reviewed_today": sorted(reviewed_today_ids),
        "due_review": due_review,
        "review_yesterday": review_yesterday,
        "review_today": review_today,
        "review_tomorrow": review_tomorrow,
        "completed_today": completed_today,
        "today_new": today_new,
        "carried_new": carried_new,
        "daily_problem_list": carried_new + today_new,
        "todo_left": len(todo_pool),
        "counts": counts,
        "total": total,
        "skipped_yesterday": skipped_yesterday,
    }


def build_preview(target: date) -> dict:
    """预测某一天（通常是明天）打开看板会看到什么。

    只读快照：模拟 target 那天进看板时 build_dashboard 会算出的数据。
    - 复习列表 = 那天到期或已过期（next_review <= target），且不在"今天已做"里
    - 新题列表 = 从当前 todo 池里按难度均衡取 quota 道（quota 按 target 是工作日/周末算）
    """
    problems = load_problems()
    prog = load_progress()
    by_id = {p["id"]: p for p in problems}
    target_str = target.isoformat()
    overdue_days = load_config().get("overdue_alert_days", 3)

    # 复习到期（假设 today 到 target 之间用户没做题；如果做了会自动从 todo 池里减）
    due_review = []
    for pid_str, entry in prog.items():
        if entry.get("status") in (STATUS_ARCHIVED, STATUS_TODO):
            continue
        nr = entry.get("next_review", "")
        if not nr or nr > target_str:
            continue
        pid = int(pid_str)
        item = {
            **by_id.get(pid, {"id": pid, "title": "?", "difficulty": "?", "slug": ""}),
            "status": entry["status"],
            "next_review": nr,
            "review_stage": entry.get("review_stage", 0),
        }
        try:
            days_overdue = (target - date.fromisoformat(nr)).days
            item["is_overdue"] = days_overdue > overdue_days
        except ValueError:
            item["is_overdue"] = False
        due_review.append(item)

    # 新题：quota 按 target 是否周末算
    dq = load_config().get("daily_quota", {"weekday": 3, "weekend": 6})
    quota = dq["weekend"] if target.weekday() >= 5 else dq["weekday"]

    todo_pool = [p for p in problems if _get_status(prog, p["id"]) == STATUS_TODO]
    today_new = _balanced_pick(todo_pool, quota)
    return {
        "date": target_str,
        "is_weekend": target.weekday() >= 5,
        "quota": quota,
        "due_review": due_review,
        "today_new": today_new,
    }


def build_preview_range(start: date, days: int = 30) -> list[dict]:
    """用 SM-2 前向模拟复习量，假设未来每次按时选择“很稳”。"""
    prog = load_progress()
    problems = load_problems()
    by_id = {p["id"]: p for p in problems}
    overdue_days = load_config().get("overdue_alert_days", 3)
    dq = load_config().get("daily_quota", {"weekday": 3, "weekend": 6})

    # 拷一份可推进的状态：{pid: {"stage": int, "next": "YYYY-MM-DD", "status": str}}
    # 只收进入过复习的题（有 next_review 且状态非 todo/archived），新题 / 归档不参与。
    sim: dict[int, dict] = {}
    for pid_str, entry in prog.items():
        if entry.get("status") in (STATUS_ARCHIVED, STATUS_TODO):
            continue
        nr = entry.get("next_review", "")
        if not nr:
            continue
        sim[int(pid_str)] = {
            "stage": entry.get("review_stage", 0),
            "sm2": _sm2_state(entry),
            "next": nr,
            "status": entry["status"],
        }

    # 今天已经逾期的题：假设 Day+1 时用户"补做"，因此让它们在 Day+1 那天到期一次。
    # 这样 15 天预告不会天天冒同一堆逾期题。同时用当初真正的 next_review 计算 is_overdue。
    today_str = _today().isoformat()
    start_str = start.isoformat()  # Day+1
    for pid, s in sim.items():
        if s["next"] < start_str:  # 逾期，包括 == today 也顺延到 Day+1
            s["_original_due"] = s["next"]
            s["next"] = start_str

    out = []
    for i in range(days):
        target = start + timedelta(days=i)
        target_str = target.isoformat()

        # 落在 target 那天到期的题
        due_ids = [pid for pid, s in sim.items() if s["next"] == target_str]
        due_review = []
        for pid in due_ids:
            s = sim[pid]
            base = by_id.get(pid, {"id": pid, "title": "?", "difficulty": "?", "slug": "", "category": "?"})
            # is_overdue 参考"真实的"逾期程度（相对今天，不是 Day+i）
            original = s.get("_original_due", s["next"])
            try:
                real_overdue = (_today() - date.fromisoformat(original)).days
                is_overdue = real_overdue > overdue_days
            except ValueError:
                is_overdue = False
            due_review.append({
                **base,
                "status": s["status"],
                "next_review": original,  # 展示原始到期日，让用户看到"这本来该 X 号复习"
                "review_stage": s["stage"],
                "is_overdue": is_overdue,
            })

            # 未来预测同样走 SM-2，假设每次反馈“很稳”(quality=5)。
            next_state, delta = _sm2_review(s["sm2"], 5)
            sim[pid]["sm2"] = next_state
            sim[pid]["stage"] = _stage_for_interval(delta)
            sim[pid]["next"] = (target + timedelta(days=delta)).isoformat()
            sim[pid].pop("_original_due", None)

        # quota（按 target 是否周末算）
        quota = dq["weekend"] if target.weekday() >= 5 else dq["weekday"]

        # 新题：只在 Day+1 拉具体题目（用 build_preview 那份现成逻辑）
        today_new = []
        if i == 0:
            today_new = build_preview(target)["today_new"]

        out.append({
            "date": target_str,
            "is_weekend": target.weekday() >= 5,
            "quota": quota,
            "due_review": due_review,
            "today_new": today_new,
        })

    return out


# ---------- 路由 ----------

@app.route("/")
def dashboard():
    return redirect(url_for("preview_page"), code=302)


@app.route("/题库/", strict_slashes=False)
@app.route("/problems", strict_slashes=False)
def problems_page():
    prog = load_progress()
    cats = load_categories()
    for cat in cats:
        for p in cat["problems"]:
            entry = prog.get(str(p["id"]), _default_entry())
            status = entry.get("status", STATUS_TODO)
            p["status"] = STATUS_FORGOT if status == STATUS_SHAKY else status
            p["next_review"] = entry.get("next_review", "")
    return render_template("problems.html", categories=cats, d=build_dashboard())


@app.route("/problem/<int:pid>")
def problem_detail(pid: int):
    problems = load_problems()
    p = next((x for x in problems if x["id"] == pid), None)
    if not p:
        abort(404)
    prog = load_progress()
    entry = prog.get(str(pid), _default_entry())
    return render_template("problem_detail.html", p=p, entry=entry)


@app.route("/preview")
def preview_page():
    """只展示未来复习量、今日新题、第 1 天预告和今天已做。"""
    tomorrow = _today() + timedelta(days=1)
    future = build_preview_range(tomorrow, days=14)

    # 第 1–7 格：最近 7 天实际完成量，同一天同一道题只按最后一次结果计数。
    completed_by_date: dict[str, dict[int, str]] = {}
    for pid_str, entry in load_progress().items():
        pid = int(pid_str)
        for history in entry.get("history", []):
            if history.get("action") not in ("solve", "review"):
                continue
            history_date = history.get("date", "")
            if history_date:
                result = history.get("score") or history.get("status")
                outcome = "solid" if result in (SCORE_EASY, STATUS_SOLID) else "forgot"
                completed_by_date.setdefault(history_date, {})[pid] = outcome

    chart = []
    past_start = _today() - timedelta(days=6)
    history_overrides = load_config().get("history_count_overrides", {})
    for i in range(7):
        target = past_start + timedelta(days=i)
        target_iso = target.isoformat()
        outcomes = completed_by_date.get(target_iso, {})
        raw_solid = sum(1 for outcome in outcomes.values() if outcome == "solid")
        raw_forgot = sum(1 for outcome in outcomes.values() if outcome == "forgot")
        raw_total = raw_solid + raw_forgot
        count = int(history_overrides.get(
            target_iso,
            raw_total,
        ))
        # 人工覆盖总数时，按原有结果比例分配两种颜色。
        solid_count = round(raw_solid * count / raw_total) if raw_total else 0
        forgot_count = count - solid_count
        chart.append({
            "day_index": i + 1,
            "date": target_iso,
            "weekday": target.weekday(),
            "is_weekend": target.weekday() >= 5,
            "review": 0,
            "new": 0,
            "total": count,
            "solid": solid_count,
            "forgot": forgot_count,
            "kind": "history",
            "label": "已完成",
        })

    # 第 8–21 格：SM-2 预测复习量，再叠加每天固定的 3 道新题。
    chart.extend({
        "day_index": i + 8,
        "date": item["date"],
        "weekday": (tomorrow + timedelta(days=i)).weekday(),
        "is_weekend": item["is_weekend"],
        "review": len(item["due_review"]),
        "new": 3,
        "total": len(item["due_review"]) + 3,
        "solid": 0,
        "forgot": 0,
        "kind": "forecast",
        "label": "预测复习",
    } for i, item in enumerate(future))
    dashboard_data = build_dashboard()
    done_count = dashboard_data["total"] - dashboard_data["todo_left"]
    progress_percent = (
        int(done_count * 100 / dashboard_data["total"])
        if dashboard_data["total"] else 0
    )
    daily_quota = load_config().get(
        "daily_quota", {"weekday": 3, "weekend": 3}
    )
    quota_today = (
        int(daily_quota.get("weekend", 3))
        if _today().weekday() >= 5
        else int(daily_quota.get("weekday", 3))
    )
    finish = _estimate_finish(
        todo_left=dashboard_data["todo_left"],
        weekday_q=int(daily_quota.get("weekday", 3)),
        weekend_q=int(daily_quota.get("weekend", 3)),
        done_today=len(dashboard_data["solved_today"]),
        quota_today=quota_today,
    )
    today_items = [
        {
            **problem,
            "review_stage": -1,
            "item_type": "new",
            "new_label": "昨日遗留" if problem in dashboard_data["carried_new"] else "今日新增",
        }
        for problem in dashboard_data["daily_problem_list"]
    ]
    today_items.extend({
        **problem,
        "item_type": "review",
    } for problem in dashboard_data["due_review"])
    today_items.sort(key=lambda item: (
        item.get("review_stage", -1),
        item.get("next_review", ""),
        item.get("id", 0),
    ))

    # 明日完整预告：假设今天的待做题尚未完成，则全部顺延，并额外加入
    # 明天固定的 3 道新题和截至明天到期的复习题。这里只读，不提前落库。
    tomorrow_preview = build_preview(tomorrow)
    current_new_ids = {
        problem["id"] for problem in dashboard_data["daily_problem_list"]
    }
    preview_progress = load_progress()
    unassigned_pool = [
        problem for problem in load_problems()
        if _get_status(preview_progress, problem["id"]) == STATUS_TODO
        and problem["id"] not in current_new_ids
        and not preview_progress.get(str(problem["id"]), {}).get("daily_assigned_on")
    ]
    tomorrow_new = _balanced_pick(unassigned_pool, 3)
    tomorrow_items = [
        {
            **problem,
            "review_stage": -1,
            "item_type": "new",
            "new_label": "今日未完成",
        }
        for problem in dashboard_data["daily_problem_list"]
    ]
    tomorrow_items.extend({
        **problem,
        "review_stage": -1,
        "item_type": "new",
        "new_label": "明日新增",
    } for problem in tomorrow_new)
    tomorrow_items.extend({
        **problem,
        "item_type": "review",
        "new_label": "到期复习",
    } for problem in tomorrow_preview["due_review"])
    tomorrow_items.sort(key=lambda item: (
        item.get("review_stage", -1),
        item.get("next_review", ""),
        item.get("id", 0),
    ))
    selected = {
        "date": dashboard_data["date"],
        "today_queue": today_items,
        "tomorrow_date": tomorrow.isoformat(),
        "tomorrow_queue": tomorrow_items,
        "stats": {
            "done": done_count,
            "total": dashboard_data["total"],
            "progress": progress_percent,
            "days_left": finish["days_left"],
            "finish_date": finish["finish_date"],
            "reachable": finish["reachable"],
        },
    }
    return render_template("preview.html", d=dashboard_data, chart=chart, selected=selected)


@app.route("/calendar")
def calendar_page():
    """打卡日历：两种视图（条形图 = 最近 30 天；月历 = 当月）共用同一份数据。

    URL 参数 `month=YYYY-MM` 用于月历视图切月份；不传则显示当月。
    """
    prog = load_progress()
    today = _today()
    problems = load_problems()
    by_id = {p["id"]: p for p in problems}

    # ---- 收集完整 history: date -> {solve: [pid,...], review: [pid,...]} ----
    counted_actions = {"solve", "review"}
    per_day: dict[str, dict] = {}
    for pid_str, entry in prog.items():
        pid = int(pid_str)
        for h in entry.get("history", []):
            action = h.get("action")
            if action not in counted_actions:
                continue
            d_str = h.get("date", "")
            if not d_str:
                continue
            per_day.setdefault(d_str, {"solve": [], "review": []})
            per_day[d_str][action].append(pid)

    # ---- 找有数据的最早月份，用于月历视图的翻页边界 ----
    earliest_month = None
    if per_day:
        earliest_str = min(per_day.keys())
        earliest_date = date.fromisoformat(earliest_str)
        earliest_month = earliest_date.replace(day=1)

    def _day_detail(d_str: str) -> dict:
        raw = per_day.get(d_str, {"solve": [], "review": []})
        # 拼出题名列表用于 tooltip
        solve_titles = [f"#{pid} {by_id.get(pid,{}).get('title','?')}" for pid in raw["solve"]]
        review_titles = [f"#{pid} {by_id.get(pid,{}).get('title','?')}" for pid in raw["review"]]
        return {
            "solve": len(raw["solve"]),
            "review": len(raw["review"]),
            "total": len(raw["solve"]) + len(raw["review"]),
            "solve_titles": solve_titles,
            "review_titles": review_titles,
        }

    # ============================================================
    # 条形图视图：最近 30 天
    # ============================================================
    days = [today - timedelta(days=i) for i in range(29, -1, -1)]
    zh_weekdays = ["一", "二", "三", "四", "五", "六", "日"]
    series = []
    max_total_bar = 0
    total_all = 0
    for d in days:
        d_str = d.isoformat()
        detail = _day_detail(d_str)
        max_total_bar = max(max_total_bar, detail["total"])
        total_all += detail["total"]
        series.append({
            "date": d_str,
            "day": d.day,
            "month": d.month,
            "weekday": zh_weekdays[d.weekday()],
            "is_weekend": d.weekday() >= 5,
            "is_today": d == today,
            **detail,
        })

    # 连续天：从今天倒推
    streak = 0
    for i, day in enumerate(reversed(series)):
        if day["total"] > 0:
            streak += 1
        elif i == 0 and day["is_today"]:
            continue
        else:
            break

    active_days = sum(1 for d in series if d["total"] > 0)

    # ============================================================
    # 月历视图：目标月份（默认当月）
    # ============================================================
    month_param = request.args.get("month", "")
    try:
        year, mon = map(int, month_param.split("-"))
        target_month = date(year, mon, 1)
    except (ValueError, AttributeError):
        target_month = today.replace(day=1)

    # 生成本月所有日期 + weekday-of-week-start
    if target_month.month == 12:
        next_month = target_month.replace(year=target_month.year + 1, month=1)
    else:
        next_month = target_month.replace(month=target_month.month + 1)
    days_in_month = (next_month - target_month).days
    # 周一开始的 week，Monday = 0
    first_weekday = target_month.weekday()  # 0..6
    month_days = []
    for i in range(days_in_month):
        d = target_month + timedelta(days=i)
        d_str = d.isoformat()
        detail = _day_detail(d_str)
        month_days.append({
            "date": d_str,
            "day": d.day,
            "weekday": zh_weekdays[d.weekday()],
            "is_weekend": d.weekday() >= 5,
            "is_today": d == today,
            "is_future": d > today,
            **detail,
        })

    # 拼成 weeks（每周 7 格，前后不属于本月的留空）
    weeks: list[list] = []
    leading = [None] * first_weekday
    tail_needed = (7 - (len(leading) + len(month_days)) % 7) % 7
    trailing = [None] * tail_needed
    cells = leading + month_days + trailing
    for i in range(0, len(cells), 7):
        weeks.append(cells[i:i + 7])

    # 上/下月导航
    def _shift(dt: date, months: int) -> date:
        m = dt.month + months
        y = dt.year + (m - 1) // 12
        m = ((m - 1) % 12) + 1
        return date(y, m, 1)

    prev_month = _shift(target_month, -1)
    next_month_start = _shift(target_month, 1)
    can_prev = (earliest_month is None) or (prev_month >= earliest_month)
    # 未来月不给翻
    today_month = today.replace(day=1)
    can_next = next_month_start <= today_month

    return render_template(
        "calendar.html",
        # 条形图数据
        series=series,
        max_total=max_total_bar,
        total_all=total_all,
        streak=streak,
        active_days=active_days,
        # 月历数据
        target_month=target_month,
        weeks=weeks,
        month_label=f"{target_month.year} 年 {target_month.month} 月",
        prev_month_str=prev_month.strftime("%Y-%m") if can_prev else "",
        next_month_str=next_month_start.strftime("%Y-%m") if can_next else "",
    )


@app.route("/calendar-card")
def calendar_card_page():
    """独立的 Calendar 卡片页面（截图专用，16:9 横版）。

    没有 topnav / hero，只有一张卡。playwright 截 .calendar-card 元素。
    也可以直接浏览器访问预览。
    """
    prog = load_progress()
    today = _today()
    problems = load_problems()

    # ---- 收集 per_day（跟 calendar_page 一样）----
    counted = {"solve", "review"}
    per_day: dict[str, dict] = {}
    for pid_str, entry in prog.items():
        for h in entry.get("history", []):
            if h.get("action") not in counted:
                continue
            d_str = h.get("date", "")
            if not d_str:
                continue
            per_day.setdefault(d_str, {"solve": 0, "review": 0})
            per_day[d_str][h["action"]] += 1

    zh_weekdays = ["一", "二", "三", "四", "五", "六", "日"]

    # ---- 30-day bars ----
    days = [today - timedelta(days=i) for i in range(29, -1, -1)]
    series = []
    max_total = 0
    total_all = 0
    for d in days:
        raw = per_day.get(d.isoformat(), {"solve": 0, "review": 0})
        total = raw["solve"] + raw["review"]
        max_total = max(max_total, total)
        total_all += total
        series.append({
            "date": d.isoformat(),
            "day": d.day,
            "weekday": zh_weekdays[d.weekday()],
            "is_weekend": d.weekday() >= 5,
            "is_today": d == today,
            "solve": raw["solve"],
            "review": raw["review"],
            "total": total,
        })

    # streak
    streak = 0
    for i, dd in enumerate(reversed(series)):
        if dd["total"] > 0:
            streak += 1
        elif i == 0 and dd["is_today"]:
            continue
        else:
            break

    active_days = sum(1 for d in series if d["total"] > 0)

    # ---- 当月月历 ----
    target_month = today.replace(day=1)
    if target_month.month == 12:
        next_month = target_month.replace(year=target_month.year + 1, month=1)
    else:
        next_month = target_month.replace(month=target_month.month + 1)
    days_in_month = (next_month - target_month).days
    first_weekday = target_month.weekday()
    month_days = []
    for i in range(days_in_month):
        d = target_month + timedelta(days=i)
        raw = per_day.get(d.isoformat(), {"solve": 0, "review": 0})
        total = raw["solve"] + raw["review"]
        month_days.append({
            "day": d.day,
            "is_weekend": d.weekday() >= 5,
            "is_today": d == today,
            "is_future": d > today,
            "total": total,
        })
    weeks = []
    leading = [None] * first_weekday
    tail_needed = (7 - (len(leading) + len(month_days)) % 7) % 7
    cells = leading + month_days + [None] * tail_needed
    for i in range(0, len(cells), 7):
        weeks.append(cells[i:i + 7])

    return render_template(
        "calendar_card.html",
        today_str=today.isoformat(),
        today_weekday=zh_weekdays[today.weekday()],
        series=series,
        max_total=max_total,
        total_all=total_all,
        streak=streak,
        active_days=active_days,
        weeks=weeks,
        month_label=f"{target_month.year} 年 {target_month.month} 月",
    )


# ---------- API ----------

@app.post("/api/problem/<int:pid>/status")
def api_set_status(pid: int):
    """手动改状态 / 首次记录一道题。body: {"status": "forgot"|"solid"|"todo"}"""
    body = request.get_json(force=True)
    status = body.get("status")
    if status not in {STATUS_TODO, STATUS_FORGOT, STATUS_SOLID}:
        return jsonify({"error": "bad status"}), 400
    prog = load_progress()
    entry = prog.get(str(pid), _default_entry())
    if status == STATUS_TODO:
        # 重置这道题
        entry = _default_entry()
    else:
        entry = apply_first_solve(entry, status)
    prog[str(pid)] = entry
    save_progress(prog)
    return jsonify({"ok": True, "entry": entry})


@app.post("/api/problem/<int:pid>/review")
def api_review(pid: int):
    """复习打分。body: {"score": "easy"|"hard"}"""
    body = request.get_json(force=True)
    score = body.get("score")
    if score not in {SCORE_EASY, SCORE_HARD}:
        return jsonify({"error": "bad score"}), 400
    prog = load_progress()
    entry = prog.get(str(pid), _default_entry())
    if entry.get("review_stage", -1) < 0:
        # 没进过复习队列，先当首刷（按 score 映射到 status）
        mapping = {SCORE_EASY: STATUS_SOLID, SCORE_HARD: STATUS_FORGOT}
        entry = apply_first_solve(entry, mapping[score])
    else:
        entry = apply_review(entry, score)
    prog[str(pid)] = entry
    save_progress(prog)
    return jsonify({"ok": True, "entry": entry})


@app.post("/api/problem/<int:pid>/postpone")
def api_postpone(pid: int):
    """今天不想做，把 next_review 推到明天。"""
    prog = load_progress()
    entry = prog.get(str(pid))
    if not entry or not entry.get("next_review"):
        return jsonify({"error": "not in review queue"}), 400
    tomorrow = (_today() + timedelta(days=1)).isoformat()
    entry["next_review"] = tomorrow
    entry["history"].append({"date": _today().isoformat(), "action": "postpone"})
    prog[str(pid)] = entry
    save_progress(prog)
    return jsonify({"ok": True})


@app.post("/api/postpone-overdue")
def api_postpone_overdue():
    """把所有逾期（next_review <= today）的复习题一键推到明天。

    body 可选 {"only_overdue_days": N} —— 仅推迟逾期超过 N 天的（默认 0，即所有到期/逾期）
    返回 {"ok": True, "count": 推迟数}
    """
    body = request.get_json(silent=True) or {}
    threshold = int(body.get("only_overdue_days", 0))
    today = _today()
    tomorrow_iso = (today + timedelta(days=1)).isoformat()
    today_iso = today.isoformat()

    prog = load_progress()
    count = 0
    for pid_str, entry in prog.items():
        if entry.get("status") in (STATUS_ARCHIVED, STATUS_TODO):
            continue
        nr = entry.get("next_review", "")
        if not nr or nr > today_iso:
            continue
        try:
            overdue_days = (today - date.fromisoformat(nr)).days
        except ValueError:
            continue
        if overdue_days < threshold:
            continue
        entry["next_review"] = tomorrow_iso
        entry["history"].append({"date": today_iso, "action": "postpone-batch"})
        count += 1
    save_progress(prog)
    return jsonify({"ok": True, "count": count})


@app.post("/api/shift-forward")
def api_shift_forward():
    """把 next_review >= from_date 的复习题整体后移 days 天。

    用途:某天完全没打卡,不希望原本那天的复习堆到今天;把整个日程平移一天,
    等价于"那天不存在"。

    body:
        from_date: "YYYY-MM-DD"(默认 = 昨天),含。
        days: 整数,默认 1。

    返回 {"ok": True, "count": n, "from": ..., "days": ...}
    """
    body = request.get_json(silent=True) or {}
    from_date_str = body.get("from_date") or (_today() - timedelta(days=1)).isoformat()
    try:
        from_d = date.fromisoformat(from_date_str)
    except ValueError:
        return jsonify({"error": "from_date must be YYYY-MM-DD"}), 400
    days = int(body.get("days", 1))
    if days <= 0 or days > 30:
        return jsonify({"error": "days must be 1..30"}), 400

    today_iso = _today().isoformat()
    prog = load_progress()
    count = 0
    for pid_str, entry in prog.items():
        if entry.get("status") in (STATUS_ARCHIVED, STATUS_TODO):
            continue
        nr = entry.get("next_review", "")
        if not nr:
            continue
        try:
            nr_d = date.fromisoformat(nr)
        except ValueError:
            continue
        if nr_d < from_d:
            continue
        new_nr = (nr_d + timedelta(days=days)).isoformat()
        entry["next_review"] = new_nr
        entry.setdefault("history", []).append({
            "date": today_iso,
            "action": "shift-forward",
            "from": nr,
            "to": new_nr,
            "shift_days": days,
        })
        count += 1
    save_progress(prog)
    return jsonify({"ok": True, "count": count, "from": from_date_str, "days": days})


@app.get("/api/dashboard")
def api_dashboard():
    return jsonify(build_dashboard())


@app.get("/api/preview")
def api_preview():
    """N 天后预告（供 bot 用）。?day=N 默认 1，最大 30。

    使用跟网页 /preview 页面同一套 SM-2 前向模拟逻辑（build_preview_range），
    这样 bot 里"预告 3"跟浏览器里 "Day+3" 看到的题目完全一致。
    """
    try:
        n = int(request.args.get("day", "1"))
    except ValueError:
        n = 1
    n = max(1, min(30, n))
    start = _today() + timedelta(days=1)
    range_ = build_preview_range(start, days=n)
    return jsonify(range_[n - 1])


@app.get("/api/checkin")
def api_checkin():
    """给打卡卡片用：dashboard 关键数字 + streak + finish + today 具体题。"""
    prog = load_progress()
    problems = load_problems()
    by_id = {p["id"]: p for p in problems}
    today = _today()
    today_str = today.isoformat()

    solved_ids, reviewed_ids = _done_today(prog)
    solved = [{
        "id": pid,
        "title": by_id.get(pid, {}).get("title", "?"),
        "difficulty": by_id.get(pid, {}).get("difficulty", "?"),
    } for pid in sorted(solved_ids)]
    reviewed = [{
        "id": pid,
        "title": by_id.get(pid, {}).get("title", "?"),
        "difficulty": by_id.get(pid, {}).get("difficulty", "?"),
    } for pid in sorted(reviewed_ids)]

    # streak: 从今天倒推，直到遇到"没打卡"的一天
    counted = {"solve", "review"}
    active_dates: set[str] = set()
    for pid, entry in prog.items():
        for h in entry.get("history", []):
            if h.get("action") in counted:
                active_dates.add(h.get("date", ""))
    streak = 0
    cursor = today
    while True:
        if cursor.isoformat() in active_dates:
            streak += 1
            cursor -= timedelta(days=1)
        else:
            # 今天还没打卡不算断
            if cursor == today:
                cursor -= timedelta(days=1)
                continue
            break

    # counts + finish 复用 dashboard 里的逻辑
    total = len(problems)
    counts = {
        STATUS_TODO: sum(1 for p in problems if _get_status(prog, p["id"]) == STATUS_TODO),
        STATUS_FORGOT: sum(1 for p in problems if _get_status(prog, p["id"]) == STATUS_FORGOT),
        STATUS_SOLID: sum(1 for p in problems if _get_status(prog, p["id"]) == STATUS_SOLID),
        STATUS_ARCHIVED: sum(1 for p in problems if _get_status(prog, p["id"]) == STATUS_ARCHIVED),
    }
    done_count = total - counts[STATUS_TODO]

    dq = load_config().get("daily_quota", {"weekday": 3, "weekend": 6})
    quota = dq["weekend"] if today.weekday() >= 5 else dq["weekday"]
    todo_pool_size = counts[STATUS_TODO]
    finish = _estimate_finish(
        todo_left=todo_pool_size,
        weekday_q=int(dq.get("weekday", 0)),
        weekend_q=int(dq.get("weekend", 0)),
        done_today=len(solved_ids),
        quota_today=quota,
    )

    # 今日活跃题目的难度分布（只算已 solve 或 reviewed）
    today_diff = {"简单": 0, "中等": 0, "困难": 0}
    for item in solved + reviewed:
        d_ = item.get("difficulty")
        if d_ in today_diff:
            today_diff[d_] += 1

    # 全部有笔记的题里各难度总数（可选，用于卡片下方展示"总体分布"）
    overall_diff = {"简单": 0, "中等": 0, "困难": 0}
    for p in problems:
        s = _get_status(prog, p["id"])
        if s == STATUS_TODO:
            continue
        d_ = p["difficulty"]
        if d_ in overall_diff:
            overall_diff[d_] += 1

    # 一句励志话（分层：完成态 > 里程碑 > 随机池 > 兜底）
    BLURB_POOL = [
        "一天一点，不着急",
        "慢一点也是往前",
        "做了就是做了",
        "与 bug 和解的一天",
        "AC 一下，人生小胜",
        "稳住节奏，稳住手感",
        "保持出场率",
        "今天也守住了",
    ]
    if done_count == 0:
        blurb = "起点即出发"
    elif done_count == total:
        blurb = "100 题首战告捷，恭喜！"
    elif streak > 0 and streak % 7 == 0:
        # 7 的倍数 → "连续 N 周"（周优先，覆盖同时是 5 倍数的场景）
        blurb = f"连续 {streak // 7} 周"
    elif streak == 3 or (streak > 0 and streak % 5 == 0):
        # 3 天 · 或 5 / 10 / 15 / 20 / ... 天里程碑
        blurb = f"连续 {streak} 天"
    elif len(solved_ids) + len(reviewed_ids) > 0:
        import random
        blurb = random.choice(BLURB_POOL)
    else:
        blurb = "明天再来"

    return jsonify({
        "date": today_str,
        "is_weekend": today.weekday() >= 5,
        "weekday": ["一","二","三","四","五","六","日"][today.weekday()],
        "quota": quota,
        "solved": solved,
        "reviewed": reviewed,
        "streak": streak,
        "counts": counts,
        "total": total,
        "done_count": done_count,
        "todo_left": todo_pool_size,
        "finish": finish,
        "today_diff": today_diff,
        "overall_diff": overall_diff,
        "blurb": blurb,
    })


@app.post("/api/checkin/send-to-feishu")
def api_send_checkin_to_feishu():
    """接收前端 html2canvas 生成的 PNG，直接上传并发到飞书私聊。

    body: multipart/form-data，字段 `image` 是 PNG blob。
    需要 .env 里的 FEISHU_APP_ID + FEISHU_APP_SECRET + FEISHU_TARGET_CHAT。
    """
    app_id = os.environ.get("FEISHU_APP_ID", "")
    app_secret = os.environ.get("FEISHU_APP_SECRET", "")
    chat_id = os.environ.get("FEISHU_TARGET_CHAT", "")
    if not (app_id and app_secret and chat_id):
        return jsonify({"error": "飞书凭证未配置 (FEISHU_APP_ID / _SECRET / _TARGET_CHAT)"}), 400

    if "image" not in request.files:
        return jsonify({"error": "缺少 image 字段"}), 400
    upload = request.files["image"]

    # 复用 feishu_daily.py 里的 helper
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from feishu_daily import _tenant_token, _upload_image, _send_image
    except Exception as e:
        return jsonify({"error": f"import failed: {e}"}), 500

    # 存到临时文件（_upload_image 需要 Path）
    import tempfile
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".png")
    try:
        upload.save(tmp.name)
        tmp.close()
        token = _tenant_token(app_id, app_secret)
        image_key = _upload_image(token, Path(tmp.name))
        _send_image(token, chat_id, image_key)
        return jsonify({"ok": True, "image_key": image_key})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        try:
            os.unlink(tmp.name)
        except Exception:
            pass


@app.get("/api/settings")
def api_settings_get():
    """返回可编辑的设置项。"""
    cfg = load_config()
    return jsonify({
        "daily_quota": cfg.get("daily_quota", {"weekday": 3, "weekend": 6}),
        "review_intervals_days": cfg.get("review_intervals_days", [1, 2, 4, 7, 15, 30, 60]),
        "overdue_alert_days": cfg.get("overdue_alert_days", 3),
        "day_boundary_hour": cfg.get("day_boundary_hour", 4),
    })


@app.post("/api/settings")
def api_settings_save():
    """把设置项写入 config.local.json（覆盖 config.json 里的默认值）。"""
    body = request.get_json(force=True)
    dq = body.get("daily_quota", {})
    intervals = body.get("review_intervals_days", [])
    overdue = body.get("overdue_alert_days", 3)
    boundary = body.get("day_boundary_hour", 4)

    if not isinstance(dq.get("weekday"), int) or not isinstance(dq.get("weekend"), int):
        return jsonify({"error": "daily_quota.weekday / weekend must be int"}), 400
    if dq["weekday"] < 0 or dq["weekend"] < 0 or dq["weekday"] > 30 or dq["weekend"] > 30:
        return jsonify({"error": "daily_quota out of range 0..30"}), 400
    if not isinstance(intervals, list) or not all(isinstance(x, int) and x > 0 for x in intervals):
        return jsonify({"error": "review_intervals_days must be list of positive ints"}), 400
    if len(intervals) < 1 or len(intervals) > 10:
        return jsonify({"error": "review_intervals_days must have 1..10 elements"}), 400
    if not isinstance(overdue, int) or overdue < 0:
        return jsonify({"error": "overdue_alert_days must be non-negative int"}), 400
    if not isinstance(boundary, (int, float)) or boundary < 0 or boundary > 6:
        return jsonify({"error": "day_boundary_hour must be within [0, 6]"}), 400

    local = load_json(CONFIG_LOCAL_PATH, {})
    local["daily_quota"] = {"weekday": dq["weekday"], "weekend": dq["weekend"]}
    local["review_intervals_days"] = intervals
    local["overdue_alert_days"] = overdue
    local["day_boundary_hour"] = boundary
    save_json(CONFIG_LOCAL_PATH, local)
    return jsonify({"ok": True})


# ---------- Entry ----------

if __name__ == "__main__":
    port = load_config().get("port", 5001)
    app.run(debug=True, port=port, host="127.0.0.1")
