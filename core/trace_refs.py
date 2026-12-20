"""F03.2 引用解析：正文中的 Issue / PR / Commit 引用与关闭关键词识别
（docs/F03-plan.md §2）。

规则：
- 三种形态：完整 URL（github.com/{o}/{r}/issues|pull/{n}、/commit/{sha}）、
  跨仓简写 {owner}/{repo}#{n}、本仓简写 #n；
- 关闭关键词 fixes/fixed/fix、closes/closed/close、resolves/resolved/resolve
  （大小写不敏感、允许冒号）紧邻引用时标记 closing，与普通引用区分；
- 忽略围栏代码块（```/~~~）、缩进代码块（4 空格或制表符）与引用块（> 行）；
- 否定语境（not/never/without 等，同一句内且位于引用之前）标记 negated，
  不产生证据；否定优先于关闭关键词（"not fix #12" 不算关闭引用）；
- 简写左侧要求边界：C#123、SHA#1、URL 中的 /pull/7 不重复匹配。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional

CLOSING_KEYWORDS = ("fix", "fixes", "fixed", "close", "closes", "closed",
                    "resolve", "resolves", "resolved")

_URL_RE = re.compile(
    r"https?://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<name>[A-Za-z0-9_.-]+)/"
    r"(?P<kind>issues?|pull)/(?P<num>\d+)\b", re.IGNORECASE)
_COMMIT_URL_RE = re.compile(
    r"https?://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<name>[A-Za-z0-9_.-]+)/"
    r"commit/(?P<sha>[0-9a-fA-F]{40})\b")
_XREPO_RE = re.compile(
    r"(?<![A-Za-z0-9_.#/-])(?P<owner>[A-Za-z0-9_.-]+)/(?P<name>[A-Za-z0-9_.-]+)"
    r"#(?P<num>\d+)\b")
_PLAIN_RE = re.compile(r"(?<![A-Za-z0-9_#])#(?P<num>\d+)\b")

_NEGATION_RE = re.compile(
    r"\b(?:not|never|no|without|unrelated|doesn'?t|don'?t|isn'?t|aren'?t|"
    r"won'?t|can'?t)\b", re.IGNORECASE)
_CLOSING_BEFORE_RE = re.compile(
    r"\b(fix(?:es|ed)?|clos(?:e|es|ed)|resolv(?:e|es|ed))\b[^A-Za-z0-9#]*$",
    re.IGNORECASE)
_SENTENCE_BOUNDARY_RE = re.compile(r"[.!?;\n]")


@dataclass
class Reference:
    """一条引用：kind 为 issue/pr/commit；简写形态 kind 为 None，由调用方
    对照快照消歧（GitHub Issue 与 PR 共用一个编号序列，同一号码只可能是其一）。"""
    owner: str
    name: str
    number: Optional[int]
    kind: Optional[str]
    sha: str
    raw: str
    start: int
    end: int
    closing: bool
    keyword: str
    negated: bool

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"


def _mask(text: str, matches) -> str:
    """把已匹配片段替换为等长空格，保持偏移量不变，避免重复匹配。"""
    chars = list(text)
    for m in matches:
        for i in range(m.start(), m.end()):
            chars[i] = " "
    return "".join(chars)


def _sentence_prefix(text: str, start: int) -> str:
    """引用所在句、引用之前的文本（否定与关闭关键词只在同一句内生效）。"""
    bound = max((i for i in (text.rfind(ch, 0, start)
                             for ch in (".", "!", "?", ";", "\n")) if i >= 0),
                default=-1)
    return text[bound + 1:start]


def _scan_linewise(text: str) -> List[Reference]:
    """逐行扫描；代码块（围栏/缩进）与引用块整行跳过。"""
    refs: List[Reference] = []
    in_fence = False
    for line in text.split("\n"):
        stripped = line.lstrip(" ")
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if line.startswith(("    ", "\t")):
            continue  # 缩进代码块
        if stripped.startswith(">"):
            continue  # 引用块
        refs.extend(_scan_line(line))
    return refs


def _scan_line(line: str) -> List[Reference]:
    masked = line
    urls = list(_URL_RE.finditer(masked)) + list(_COMMIT_URL_RE.finditer(masked))
    masked = _mask(masked, urls)
    xrepos = list(_XREPO_RE.finditer(masked))
    masked = _mask(masked, xrepos)
    plains = list(_PLAIN_RE.finditer(masked))
    return _build(line, urls, xrepos, plains)


def _build(line: str, urls, xrepos, plains) -> List[Reference]:
    refs: List[Reference] = []
    for m in urls:
        if "sha" in m.groupdict() and m.group("sha"):
            refs.append(Reference(
                owner=m.group("owner").lower(), name=m.group("name").lower(),
                number=None, kind="commit", sha=m.group("sha").lower(),
                raw=m.group(0), start=m.start(), end=m.end(),
                closing=False, keyword="", negated=False))
        else:
            kind = "issue" if m.group("kind").lower().startswith("issue") else "pr"
            refs.append(Reference(
                owner=m.group("owner").lower(), name=m.group("name").lower(),
                number=int(m.group("num")), kind=kind, sha="",
                raw=m.group(0), start=m.start(), end=m.end(),
                closing=False, keyword="", negated=False))
    for m in xrepos:
        refs.append(Reference(
            owner=m.group("owner").lower(), name=m.group("name").lower(),
            number=int(m.group("num")), kind=None, sha="",
            raw=m.group(0), start=m.start(), end=m.end(),
            closing=False, keyword="", negated=False))
    for m in plains:
        refs.append(Reference(
            owner="", name="", number=int(m.group("num")), kind=None, sha="",
            raw=m.group(0), start=m.start(), end=m.end(),
            closing=False, keyword="", negated=False))
    for ref in refs:
        prefix = _sentence_prefix(line, ref.start)
        ref.negated = bool(_NEGATION_RE.search(prefix))
        kw = _CLOSING_BEFORE_RE.search(prefix)
        if kw and not ref.negated:
            ref.closing = True
            ref.keyword = kw.group(1).lower()
    return refs


def scan_references(text: str, default_owner: str, default_name: str) -> List[Reference]:
    """扫描文本中的全部引用。裸 #n 与无仓库简写按调用方仓库身份补全 owner/name。"""
    refs = _scan_linewise(text or "")
    for ref in refs:
        if ref.kind == "commit":
            continue  # commit URL 自带 owner/name
        if not ref.owner:
            ref.owner = default_owner.lower()
        if not ref.name:
            ref.name = default_name.lower()
    return refs
