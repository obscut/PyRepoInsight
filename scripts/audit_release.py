"""F09.1 源码审计：按发布白名单核对工作区，输出机器可读报告。

用法（在项目根或任意目录执行，脚本自动定位项目根）：
    python scripts/audit_release.py                 # 摘要 + 阻断项
    python scripts/audit_release.py --json          # 完整 JSON（含纳入/排除清单）
    python scripts/audit_release.py --out var/release/audit.json
    python scripts/audit_release.py --root <其他目录>   # 审计解包目录 / 候选目录

退出码：0 = 无阻断项；1 = 有阻断项（缺失必需文件、迁移断档、敏感内容等）。
报告只记录文件名、类别与行号，不打印疑似凭据或路径的命中值。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import release_manifest as RM  # noqa: E402


def _print_summary(report: dict) -> None:
    stats = report["stats"]
    print(f"[audit] root: {report['root']}")
    print(f"[audit] 纳入文件: {stats['included_count']}  总字节: {stats['total_bytes']}  排除条目: {stats['excluded_count']}")
    print(f"[audit] 迁移: {len(stats['migrations'])} 个 (0001 .. {stats['migrations'][-1][:4] if stats['migrations'] else '-'})")
    if report["suspicious"]:
        print(f"[audit] 疑似敏感命中: {len(report['suspicious'])} 处")
        for item in report["suspicious"]:
            print(f"  - {item['path']}:{item['line']} [{item['category']}]")
    if report["blockers"]:
        print(f"[audit] 阻断项: {len(report['blockers'])}")
        for item in report["blockers"]:
            extra = "".join(f" {k}={v}" for k, v in item.items() if k not in ("kind", "path"))
            print(f"  - [{item['kind']}] {item['path']}{extra}")
        print("[audit] 结果: FAIL")
    else:
        print("[audit] 结果: PASS（白名单齐全，无阻断项）")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="PyRepoInsight F09 源码发布审计")
    parser.add_argument("--root", default=str(PROJECT_ROOT), help="待审计根目录（默认项目根）")
    parser.add_argument("--out", default="", help="将完整 JSON 报告写入指定路径")
    parser.add_argument("--json", action="store_true", help="向标准输出打印完整 JSON")
    args = parser.parse_args(argv)

    report = RM.audit(Path(args.root))
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[audit] 报告已写入: {out}")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_summary(report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())