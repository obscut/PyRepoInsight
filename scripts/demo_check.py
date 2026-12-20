"""F09 演示环境自检（setup.ps1 验证步骤 / start.ps1 前置检查 / smoke_release 共用）。

用法：
    python scripts/demo_check.py                # 默认使用 config.demo_settings
    python scripts/demo_check.py --settings config.settings

输出一行 JSON：
    {"ok": true, "database": "...", "latest_migration": "0011_f08_snapshots_jobs",
     "migrations_applied": [...], "snapshots": [{"repository","source","snapshot_id"}],
     "missing_fixtures": []}

退出码：0 = 迁移到 0011 且五套夹具快照齐全；1 = 未就绪（输出 error 字段）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

EXPECTED_MIGRATION = "0011_f08_snapshots_jobs"
REQUIRED_REPOS = ("fixture/alpha", "fixture/beta", "fixture/empty",
                  "fixture/partial", "fixture/gamma")


def run_check() -> dict:
    import django

    django.setup()
    from django.conf import settings
    from django.db import DatabaseError
    from django.db.migrations.recorder import MigrationRecorder

    db_path = str(settings.DATABASES["default"]["NAME"])
    demo_mode = bool(getattr(settings, "PYREPO_DEMO_MODE", False))
    try:
        applied = sorted(
            MigrationRecorder.Migration.objects.filter(app="analysis")
            .values_list("name", flat=True))
    except DatabaseError as exc:
        return {"ok": False, "database": db_path, "demo_mode": demo_mode,
                "error": f"数据库尚未初始化：{exc}", "migrations_applied": [],
                "latest_migration": "", "expected_migration": EXPECTED_MIGRATION,
                "snapshots": [], "missing_fixtures": list(REQUIRED_REPOS)}

    from analysis.models import AnalysisSnapshot
    from analysis.services.jobs import is_provisional

    snapshots = []
    for snap in AnalysisSnapshot.objects.order_by("repository", "id"):
        if is_provisional(snap):
            continue  # 暂存快照不可见
        snapshots.append({
            "repository": snap.repository,
            "source": snap.source,
            "snapshot_id": str(snap.id),
            "window_start": snap.window_start.isoformat() if snap.window_start else None,
            "window_end": snap.window_end.isoformat() if snap.window_end else None,
        })
    repos = {s["repository"] for s in snapshots}
    missing = [r for r in REQUIRED_REPOS if r not in repos]
    latest = applied[-1] if applied else ""
    ok = latest == EXPECTED_MIGRATION and not missing
    result = {
        "ok": ok, "database": db_path, "demo_mode": demo_mode,
        "latest_migration": latest, "expected_migration": EXPECTED_MIGRATION,
        "migrations_applied": applied, "snapshots": snapshots,
        "missing_fixtures": missing,
    }
    if not ok:
        reasons = []
        if latest != EXPECTED_MIGRATION:
            reasons.append(f"迁移未到 {EXPECTED_MIGRATION}（当前 {latest or '无'}）")
        if missing:
            reasons.append("缺少夹具快照：" + ", ".join(missing))
        result["error"] = "；".join(reasons)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="PyRepoInsight F09 演示环境自检")
    parser.add_argument("--settings", default="config.demo_settings",
                        help="DJANGO_SETTINGS_MODULE（默认 config.demo_settings）")
    args = parser.parse_args(argv)
    os.environ["DJANGO_SETTINGS_MODULE"] = args.settings
    try:
        result = run_check()
    except Exception as exc:  # noqa: BLE001 - 自检失败要给出可读原因
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())