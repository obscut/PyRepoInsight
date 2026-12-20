"""D3 只读实验中心视图。

边界约束（与 C0 / F13 口径一致）：
- 仅读取配置根目录下固定名称的 JSON / 文本产物；不执行代码、不调用子进程、不写入。
- 实验目录由配置根目录枚举得到；URL 中的实验标识只允许 slug 字符（字母/数字/下划线/连字符），
  拒绝路径穿越（``..``、``/``、``\\``），解析后必须仍位于配置根目录之内。
- 所有动态内容经 Django 模板自动转义；不回显服务器绝对路径与仓库内 ``var/`` 前缀。
- 读取层对产物字段缺失保持容错（``dict.get`` / 默认值），字段存在时才展示；
  不导入实验工具模块，不解析除 JSON / 纯文本之外的产物。
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from django.conf import settings
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import render
from django.views.decorators.http import require_GET

logger = logging.getLogger(__name__)

#: 页面可展示的三个区块（属性测试 / 动态分析 / 实验记录）
SECTIONS = ("properties", "dynamic", "records")

#: 允许的实验标识字符（slug），天然排除路径分隔符与 ``..``
_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]+$")

#: 绝对路径脱敏：盘符开头的路径片段不回显
_ABS_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"']*")

#: 仓库内 var/ 前缀（正斜杠 / 反斜杠两种写法），展示时剥离
_VAR_PREFIX_RE = re.compile(r"^(?:var/extensions/|var\\extensions\\)[^/\\]+[/\\]")


# ----------------------------------------------------------------------
# 目录解析与产物读取（只读、固定文件名、白名单）
# ----------------------------------------------------------------------
def _configured_root() -> Path:
    raw = getattr(settings, "PYREPO_EXPERIMENT_DIR", None)
    if raw is None:
        raw = settings.BASE_DIR / "var" / "extensions" / "experiments"
    return Path(raw)


def _sample_root() -> Path:
    raw = getattr(settings, "PYREPO_EXPERIMENT_SAMPLE_DIR", None)
    if raw is None:
        raw = settings.BASE_DIR / "analysis" / "fixtures" / "experiments"
    return Path(raw)


#: 路径脱敏沿用配置产物目录（与既有口径一致）
def _root_dir() -> Path:
    return _configured_root()


def _safe_text(value: Any) -> str:
    """脱敏文本：移除服务器绝对路径与 var/ 前缀；其余原样返回（模板再做 HTML 转义）。"""
    if value is None:
        return ""
    text = str(value)
    root = str(_root_dir())
    if root and root in text:
        text = text.replace(root, "<实验产物目录>")
    text = _ABS_PATH_RE.sub("（路径已脱敏）", text)
    text = _VAR_PREFIX_RE.sub("", text)
    return text


def _read_json(path: Path) -> tuple[Optional[dict], Optional[str]]:
    """读取 JSON 产物；返回 (data, status)。status: ok / missing / corrupt。"""
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return None, "corrupt"
        return data, "ok"
    except FileNotFoundError:
        return None, "missing"
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("实验产物读取失败 %s: %s", path.name, exc)
        return None, "corrupt"


def _resolve(experiment_id: str) -> Path:
    """按白名单解析实验目录；先查配置目录，再查内置示例目录。

    非法标识 / 穿越 / 两个目录均不存在时一律 404。
    """
    if not _SLUG_RE.match(experiment_id or ""):
        raise Http404("实验标识非法")
    for root in (_configured_root(), _sample_root()):
        root_resolved = root.resolve()
        candidate = (root_resolved / experiment_id).resolve()
        try:
            candidate.relative_to(root_resolved)
        except ValueError:
            continue
        if candidate.is_dir():
            return candidate
    raise Http404("实验不存在")


def _product_dirs(root: Path) -> List[Path]:
    """枚举根目录下标识合法的实验子目录；目录缺失 / 非目录时返回空列表。"""
    if not root.exists() or not root.is_dir():
        return []
    return [child for child in sorted(root.iterdir())
            if child.is_dir() and _SLUG_RE.match(child.name)]


def _load_product(exp_dir: Path) -> Dict[str, Any]:
    meta, status = _read_json(exp_dir / "experiment.json")
    return {
        "id": exp_dir.name,
        "title": (meta or {}).get("title") or exp_dir.name,
        "status": status,
        "meta": meta,
        "available": meta is not None,
    }


def _list_experiments() -> tuple[List[Dict[str, Any]], str]:
    """枚举实验产物；配置目录为空时回退到随包内置示例。

    返回 (实验列表, 来源)：来源 ∈ ``configured`` / ``sample`` / ``none``。
    """
    configured = _product_dirs(_configured_root())
    if configured:
        return [_load_product(d) for d in configured], "configured"
    sample = _product_dirs(_sample_root())
    if sample:
        return [_load_product(d) for d in sample], "sample"
    return [], "none"


# ----------------------------------------------------------------------
# 产物结构规范化（容错：字段缺失用默认值；不重算指标）
# ----------------------------------------------------------------------
def _format_ratio(ratio: Any) -> str:
    if ratio is None:
        return "—"
    try:
        return f"{float(ratio) * 100:.2f}%"
    except (TypeError, ValueError):
        return "—"


def _normalize_run(run: Dict[str, Any]) -> Dict[str, Any]:
    counterexample = run.get("counterexample")
    counter_text = ""
    if counterexample is not None:
        try:
            counter_text = json.dumps(counterexample, ensure_ascii=False)
        except (TypeError, ValueError):
            counter_text = str(counterexample)
    return {
        "version": str(run.get("version") or "—"),
        "seed": run.get("seed"),
        "scenario": str(run.get("scenario") or ""),
        "status": str(run.get("status") or "—"),
        "examples": run.get("examples"),
        "elapsed_seconds": run.get("elapsed_seconds"),
        "stop_reason": str(run.get("stop_reason") or ""),
        "expected": run.get("expected"),
        "actual": run.get("actual"),
        "message": str(run.get("message") or ""),
        "counterexample": _safe_text(counter_text),
        "replay_command": _safe_text(run.get("replay_command") or ""),
        "minimal_input_file": _safe_text(run.get("minimal_input_file") or ""),
    }


def _normalize_properties(meta: Optional[dict]) -> Dict[str, Any]:
    """属性测试区块：按 property_id 分组运行记录，汇总缺陷版 / 修正版发现情况。"""
    if not meta:
        return {"properties": [], "available": False, "note": "missing"}
    runs = meta.get("runs") or []
    groups: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        pid = str(run.get("property_id") or "—")
        if pid not in groups:
            groups[pid] = {
                "property_id": pid,
                "title": run.get("title") or pid,
                "basis": (run.get("basis") or run.get("rationale")
                          or meta.get("basis") or meta.get("rationale") or ""),
                "runs": [],
            }
            order.append(pid)
        groups[pid]["runs"].append(_normalize_run(run))
    properties = []
    for pid in order:
        group = groups[pid]
        normalized = group["runs"]
        group["violation_count"] = sum(1 for r in normalized if r["status"] == "FAIL_VIOLATION")
        group["zero_count"] = sum(1 for r in normalized if r["status"] == "PASS_ZERO_DISCOVERY")
        properties.append(group)
    return {"properties": properties, "available": bool(properties), "note": "ok"}


def _normalize_function(fn: Dict[str, Any]) -> Dict[str, Any]:
    versions: Dict[str, Dict[str, Any]] = {}
    for vname, vdata in (fn.get("versions") or {}).items():
        if not isinstance(vdata, dict):
            continue
        versions[str(vname)] = {
            "qualified_name": _safe_text(vdata.get("qualified_name") or ""),
            "calls": vdata.get("calls"),
            "executed_lines": vdata.get("executed_lines") or [],
            "exceptions": [_safe_text(e) for e in (vdata.get("exceptions") or [])],
            "branch_executed": vdata.get("branch_executed"),
            "branch_total": vdata.get("branch_total"),
            "branch_ratio": _format_ratio(vdata.get("branch_ratio")),
        }
    return {"function": fn.get("function") or "—", "versions": versions}


def _normalize_dynamic(exp_dir: Path) -> Dict[str, Any]:
    """动态分析区块：分支覆盖 / 调用与执行路径对照 / trace 摘要。"""
    coverage, cov_status = _read_json(exp_dir / "coverage.json")
    trace, trace_status = _read_json(exp_dir / "trace.json")
    comparisons: List[Dict[str, Any]] = []
    if isinstance(coverage, dict):
        for comp in coverage.get("comparisons") or []:
            if not isinstance(comp, dict):
                continue
            comparisons.append({
                "property_id": comp.get("property_id") or "—",
                "title": comp.get("title") or "—",
                "samples": comp.get("samples"),
                "functions": [_normalize_function(f) for f in (comp.get("functions") or [])],
            })
    trace_fields = trace.get("fields") if isinstance(trace, dict) else None
    trace_excluded = trace.get("excluded") if isinstance(trace, dict) else None
    note = coverage.get("note") if isinstance(coverage, dict) else ""
    return {
        "comparisons": comparisons,
        "trace_fields": trace_fields or [],
        "trace_excluded": trace_excluded or [],
        "coverage_note": _safe_text(note or ""),
        "available": bool(comparisons) or isinstance(trace, dict),
        "cov_status": cov_status,
        "trace_status": trace_status,
    }


def _normalize_records(meta: Optional[dict], exp_dir: Path) -> Dict[str, Any]:
    """实验记录区块：环境 / 版本 / 种子预算 / 可复现说明 / 产物来源与时间。"""
    meta = meta or {}
    budget = meta.get("budget") or {}
    env = meta.get("environment") or {}
    isolation = env.get("isolation") or {}
    return {
        "experiment_id": meta.get("experiment_id") or exp_dir.name,
        "title": meta.get("title") or exp_dir.name,
        "data_source": _safe_text(meta.get("data_source") or ""),
        "tool_versions": meta.get("tool_versions") or {},
        "environment": {k: _safe_text(v) for k, v in env.items() if not isinstance(v, dict)},
        "isolation": {k: _safe_text(v) for k, v in isolation.items()},
        "seeds": budget.get("seeds"),
        "max_examples": budget.get("max_examples"),
        "time_budget_seconds": budget.get("time_budget_seconds"),
        "early_stop_rule": _safe_text(budget.get("early_stop_rule") or ""),
        "started_at": meta.get("started_at"),
        "finished_at": meta.get("finished_at"),
        "limits": [_safe_text(x) for x in (meta.get("limits") or [])],
        "command": [_safe_text(c) for c in (meta.get("command") or [])],
        "available": bool(meta),
    }


def _read_replay_lines(exp_dir: Path) -> List[str]:
    """读取纯文本重放命令清单；文件缺失 / 损坏时返回空列表（空态由模板处理）。"""
    path = exp_dir / "replay_commands.txt"
    try:
        raw_lines = path.read_text(encoding="utf-8").splitlines()
    except (FileNotFoundError, OSError, UnicodeDecodeError):
        return []
    return [_safe_text(line.strip()) for line in raw_lines if line.strip()]


# ----------------------------------------------------------------------
# 视图
# ----------------------------------------------------------------------
def _experiment_view(exp_dir: Path, meta: Optional[dict],
                     section: Optional[str] = None) -> Dict[str, Any]:
    """单个实验的展示上下文；meta 为 None 时各区块走空态容错。"""
    return {
        "id": exp_dir.name,
        "available": meta is not None,
        "title": (meta or {}).get("title") or exp_dir.name,
        "section": section,
        "properties": _normalize_properties(meta),
        "dynamic": _normalize_dynamic(exp_dir),
        "records": _normalize_records(meta, exp_dir),
        "replay_lines": _read_replay_lines(exp_dir),
    }


@require_GET
def index(request):
    experiments, source = _list_experiments()
    items = [_experiment_view(_resolve(exp["id"]), exp["meta"])
             for exp in experiments]
    return render(request, "analysis/app/experiments/index.html", {
        "active": "experiments", "experiments": items,
        "available": bool(items), "source": source,
        "sample_mode": source == "sample",
    })


@require_GET
def detail(request, experiment_id: str):
    exp_dir = _resolve(experiment_id)
    meta, _status = _read_json(exp_dir / "experiment.json")
    return render(request, "analysis/app/experiments/detail.html",
                  {"view": _experiment_view(exp_dir, meta)})


@require_GET
def section(request, experiment_id: str, section: str):
    if section not in SECTIONS:
        return HttpResponseBadRequest("未知实验区块")
    exp_dir = _resolve(experiment_id)
    meta, _status = _read_json(exp_dir / "experiment.json")
    return render(request, "analysis/app/experiments/detail.html",
                  {"view": _experiment_view(exp_dir, meta, section=section)})
