"""F12 契约校验测试（core/case_export.validate_case_document）。

拒绝：未知 schema/rule_version、非法 origin/状态/类别、锚点非法、绝对路径、
令牌、重复 case_id、缺字段、非法 diff 来源与缺 reason 的非 matched 配对。
"""
from __future__ import annotations

import copy
import json

import pytest

from core.case_export import validate_case_document

ANCHOR = "e347fb5e93b91f7cf63a575f595f33db8d90fe20"


def _minimal_doc() -> dict:
    return {
        "schema": "F12-cases-1",
        "rule_version": "F12-metrics-1",
        "repo": "encode/httpx",
        "origin": "REAL",
        "anchor_sha": ANCHOR,
        "window": {"start": "2020-01-01T00:00:00Z",
                   "end": "2020-07-01T00:00:00Z"},
        "generated_from": {"trace_run": 12, "collection_run": 7},
        "notes": [],
        "cases": [{
            "case_id": "758", "label": "main", "title": "PR #758",
            "issue_number": 756, "pr_number": 758,
            "evidence": {"issue_url": None, "pr_url": None,
                         "closed_at_utc": None, "merged_at_utc": None,
                         "merge_method": "SQUASH", "evidence_type": None,
                         "landing_method": None, "note": ""},
            "shas": {"base": ANCHOR, "head": ANCHOR},
            "files": [{
                "old_path": None, "new_path": "httpx/a.py",
                "status": "M", "category": "PRODUCTION",
                "churn": {"added": 1, "deleted": 0},
                "before": None, "after": None, "delta": None,
                "pair": None, "pairs": [],
                "diff": {"available": False, "origin": "local-git",
                         "format": "unified", "truncated": False,
                         "max_lines": 400, "hunks": [], "reason": "NO_OBJECT"},
                "missing": ["NO_FUNCTION_PAIR"],
            }],
            "summary": {"files_total": 1, "production_files": 1,
                        "production_churn": 1, "functions_changed": 0,
                        "missing_count": 1, "missing": ["NO_FUNCTION_PAIR"]},
        }],
    }


def test_valid_minimal_doc_passes():
    validate_case_document(_minimal_doc())


def test_reject_unknown_schema():
    doc = _minimal_doc()
    doc["schema"] = "F12-cases-0"
    with pytest.raises(ValueError, match="schema"):
        validate_case_document(doc)


def test_reject_bad_origin():
    doc = _minimal_doc()
    doc["origin"] = "REMOTE"
    with pytest.raises(ValueError, match="origin"):
        validate_case_document(doc)


def test_reject_invalid_anchor():
    doc = _minimal_doc()
    doc["anchor_sha"] = "zzzz"
    with pytest.raises(ValueError, match="anchor"):
        validate_case_document(doc)


def test_reject_illegal_status():
    doc = _minimal_doc()
    doc["cases"][0]["files"][0]["status"] = "X"
    with pytest.raises(ValueError, match="status"):
        validate_case_document(doc)


def test_reject_illegal_category():
    doc = _minimal_doc()
    doc["cases"][0]["files"][0]["category"] = "BIN"
    with pytest.raises(ValueError, match="category"):
        validate_case_document(doc)


def test_reject_absolute_path():
    doc = _minimal_doc()
    doc["cases"][0]["files"][0]["new_path"] = "D:\\repo\\httpx\\a.py"
    with pytest.raises(ValueError, match="绝对路径"):
        validate_case_document(doc)


def test_reject_token():
    doc = _minimal_doc()
    doc["cases"][0]["evidence"]["note"] = "token ghp_" + "a" * 30
    with pytest.raises(ValueError, match="令牌"):
        validate_case_document(doc)


def test_reject_duplicate_case_id():
    doc = _minimal_doc()
    second = copy.deepcopy(doc["cases"][0])
    doc["cases"].append(second)
    with pytest.raises(ValueError, match="重复"):
        validate_case_document(doc)


def test_reject_missing_files():
    doc = _minimal_doc()
    doc["cases"][0]["files"] = None
    with pytest.raises(ValueError, match="files"):
        validate_case_document(doc)


def test_reject_bad_diff_origin():
    doc = _minimal_doc()
    doc["cases"][0]["files"][0]["diff"]["origin"] = "remote"
    with pytest.raises(ValueError, match="origin"):
        validate_case_document(doc)


def test_reject_unmatched_pair_without_reason():
    doc = _minimal_doc()
    pair = {"status": "ambiguous", "match_method": None,
            "qualified_name": "x.f", "start_line_before": 1,
            "end_line_before": 2, "start_line_after": None,
            "end_line_after": None, "before": None, "after": None,
            "delta": None, "reason": ""}
    doc["cases"][0]["files"][0]["pair"] = pair
    with pytest.raises(ValueError, match="reason"):
        validate_case_document(doc)


def test_reject_illegal_pair_status():
    doc = _minimal_doc()
    pair = {"status": "weird", "match_method": None,
            "qualified_name": "x.f", "start_line_before": 1,
            "end_line_before": 2, "start_line_after": None,
            "end_line_after": None, "before": None, "after": None,
            "delta": None, "reason": "NO_COUNTERPART"}
    doc["cases"][0]["files"][0]["pair"] = pair
    with pytest.raises(ValueError, match="pair.status"):
        validate_case_document(doc)


def test_document_serializes_without_sensitive_fields():
    doc = _minimal_doc()
    validate_case_document(doc)
    text = json.dumps(doc, ensure_ascii=False)
    for needle in ("C:\\", "/Users/", "/home/", "ghp_"):
        assert needle not in text
