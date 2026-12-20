"""F06 历史统计聚合（history-1 规则）。

输入：core.history_git 遍历得到的窗口内提交与逐提交差异；输出：
- 月度（UTC 自然月补零，无提交月份不补零以外的插值）、路径触达、热点文件、
  文件类型分布相关的聚合行；
- 总计与完整性口径；历史缺失 / 不完整时受影响指标为 null / 空，绝不冒充零提交。

口径（docs/F06-development.md §2）：
- 月提交数按唯一 SHA；月文件数按去重路径；月触达按 (SHA, path) 去重；
- 文本 churn = 新增 + 删除；二进制单列（binary_touches / binary_files_not_counted），
  文本行数 null；纯改名计触达、churn=0；空提交只增提交数；
- 热点按路径汇总不同 SHA 数，次序：触达数降序 → 文本 churn 降序（空值最后）→ 路径升序；
  热点只表示修改频率，不推断缺陷风险；
- 每百次落地的已核验 Bug 提交数由服务层结合 F03/F05 产物计算：主指标只取 F05
  严格标签（LABEL）主样本中的 BUG_FIX 合格 PR，关键词回退仅进诊断块。
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from core.file_category import classify_file  # noqa: F401  (规则版本来源)

COVERAGE_COMPLETE = "COMPLETE"
COVERAGE_INCOMPLETE = "INCOMPLETE"


def _is_boundary(dt: datetime) -> bool:
    return dt.day == 1 and dt.hour == 0 and dt.minute == 0 and dt.second == 0


def month_range(start: datetime, end: datetime) -> List[Tuple[str, bool, bool]]:
    """返回与窗口 [start, end) 相交的所有 UTC 自然月。

    每项 (month, is_first, is_last)；partial_month 由首尾月是否被窗口截断判定。
    """
    start_idx = start.year * 12 + (start.month - 1)
    end_idx = end.year * 12 + (end.month - 1)
    upper = end_idx if _is_boundary(end) else end_idx + 1
    months: List[Tuple[str, bool, bool]] = []
    for idx in range(start_idx, upper):
        year, month = divmod(idx, 12)
        months.append((f"{year:04d}-{month + 1:02d}",
                       idx == start_idx, idx == upper - 1))
    return months


def _partial_month(is_first: bool, is_last: bool,
                   start: datetime, end: datetime) -> bool:
    if is_first and not _is_boundary(start):
        return True
    if is_last and not _is_boundary(end):
        return True
    return False


def aggregate(commits: List, diffs: Dict[str, list],
              start: datetime, end: datetime, *,
              diffs_completed: bool) -> dict:
    """聚合提交 / 触达 / 月度 / 热点行。

    commits: List[history_git.Commit]；diffs: sha -> List[history_git.DiffEntry]。
    diffs_completed=False 时，差异相关总计与月度 churn 字段置空（不冒充零）。
    """
    commit_rows: List[dict] = []
    touch_rows: List[dict] = []

    month_commits: Dict[str, set] = defaultdict(set)
    month_paths: Dict[str, set] = defaultdict(set)
    month_touches: Dict[str, int] = defaultdict(int)
    month_added: Dict[str, int] = defaultdict(int)
    month_deleted: Dict[str, int] = defaultdict(int)
    month_binary: Dict[str, set] = defaultdict(set)

    hotspot_paths: Dict[str, dict] = {}
    touch_keys: set = set()

    for commit in commits:
        month = commit.month
        month_commits[month].add(commit.sha)
        commit_rows.append({
            "sha": commit.sha,
            "first_parent": commit.first_parent,
            "committed_at_utc": commit.committed_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "month": month,
            "is_merge": "yes" if commit.is_merge else "no",
            "strict_bug": "no",  # 由服务层按落地 SHA 集合回填
        })

        for entry in diffs.get(commit.sha, []):
            key = (commit.sha, entry.path)
            touch_keys.add(key)
            month_paths[month].add(entry.path)
            month_touches[month] += 1
            touch_rows.append({
                "sha": entry.sha,
                "path": entry.path,
                "old_path": entry.old_path,
                "status": entry.status,
                "category": entry.category,
                "binary": "yes" if entry.binary else "no",
                "added": "" if entry.binary else entry.added,
                "deleted": "" if entry.binary else entry.deleted,
            })
            if entry.binary:
                month_binary[month].add(entry.path)
            else:
                month_added[month] += entry.added or 0
                month_deleted[month] += entry.deleted or 0

            hotspot = hotspot_paths.setdefault(entry.path, {
                "category": entry.category, "shas": set(),
                "added": 0, "deleted": 0, "binary": set(), "last": None,
            })
            hotspot["shas"].add(entry.sha)
            if entry.binary:
                hotspot["binary"].add(entry.path)
            else:
                hotspot["added"] += entry.added or 0
                hotspot["deleted"] += entry.deleted or 0
            if hotspot["last"] is None or commit.committed_at > hotspot["last"]:
                hotspot["last"] = commit.committed_at

    # ---- 月度行（自然月补零） ----
    month_rows: List[dict] = []
    for month, is_first, is_last in month_range(start, end):
        partial = _partial_month(is_first, is_last, start, end)
        if diffs_completed:
            month_rows.append({
                "month": month,
                "partial_month": "yes" if partial else "no",
                "commits": len(month_commits.get(month, set())),
                "paths": len(month_paths.get(month, set())),
                "touches": month_touches.get(month, 0),
                "added": month_added.get(month, 0),
                "deleted": month_deleted.get(month, 0),
                "binary_count": len(month_binary.get(month, set())),
                "coverage": COVERAGE_COMPLETE,
            })
        else:
            month_rows.append({
                "month": month,
                "partial_month": "yes" if partial else "no",
                "commits": len(month_commits.get(month, set())),
                "paths": 0,
                "touches": 0,
                "added": "",
                "deleted": "",
                "binary_count": 0,
                "coverage": COVERAGE_INCOMPLETE,
            })

    # ---- 热点行 ----
    hotspot_rows: List[dict] = []
    for path, data in hotspot_paths.items():
        text_churn: Optional[int] = data["added"] + data["deleted"]
        if data["added"] == 0 and data["deleted"] == 0:
            text_churn = None  # 纯改名 / 纯二进制：文本 churn 空值
        hotspot_rows.append({
            "path": path,
            "category": data["category"],
            "commit_count": len(data["shas"]),
            "text_churn": "" if text_churn is None else text_churn,
            "binary_count": len(data["binary"]),
            "last_commit_at": data["last"].strftime("%Y-%m-%dT%H:%M:%SZ")
            if data["last"] else "",
        })
    def _hotspot_key(row: dict) -> tuple:
        churn = row["text_churn"]
        null_flag = 1 if churn == "" else 0  # 空值排最后
        return (-row["commit_count"], null_flag,
                -(churn if churn != "" else 0), row["path"])

    hotspot_rows.sort(key=_hotspot_key)

    # ---- 总计 ----
    if diffs_completed:
        total_added = sum(
            int(r["added"]) for r in touch_rows if r["binary"] == "no")
        total_deleted = sum(
            int(r["deleted"]) for r in touch_rows if r["binary"] == "no")
        totals = {
            "commits": len(commits),
            "merges": sum(1 for c in commits if c.is_merge),
            "months": len(month_rows),
            "paths": len({r["path"] for r in touch_rows}),
            "touches": len(touch_keys),
            "added": total_added,
            "deleted": total_deleted,
            "text_churn": total_added + total_deleted,
            "binary_touches": sum(1 for r in touch_rows if r["binary"] == "yes"),
            "binary_files_not_counted": len(
                {r["path"] for r in touch_rows if r["binary"] == "yes"}),
        }
    else:
        totals = {
            "commits": len(commits),
            "merges": sum(1 for c in commits if c.is_merge),
            "months": len(month_rows),
            "paths": None,
            "touches": None,
            "added": None,
            "deleted": None,
            "text_churn": None,
            "binary_touches": None,
            "binary_files_not_counted": None,
        }

    return {
        "commit_rows": commit_rows,
        "touch_rows": touch_rows,
        "month_rows": month_rows,
        "hotspot_rows": hotspot_rows,
        "totals": totals,
    }
