"""F04.1 文件分层规则（docs/F04-metric-definition.md §10）。

稳定、版本化的路径分类：只依赖仓库内路径（新路径优先，删除时用旧路径），
不依赖网络、Git 历史或仓库外部配置；规则变更必须升级 RULE_VERSION。

类别（互斥，按以下优先级判定）：
1. VENDORED      第三方/ vendored 目录
2. GENERATED     生成代码（protobuf、*.generated.py、generated/ 目录等）
3. TEST          测试目录 / test_*.py / *_test.py / conftest.py
4. CONFIGURATION 已知配置文件与配置后缀（setup.cfg、pyproject.toml 等）
5. DOCUMENTATION 文档目录或文档后缀/常见文档名
6. PRODUCTION    .py / .pyi 源码
7. OTHER         其余文件
"""
from __future__ import annotations

from typing import Tuple

RULE_VERSION = "file-category-1"

PRODUCTION = "PRODUCTION"
TEST = "TEST"
DOCUMENTATION = "DOCUMENTATION"
CONFIGURATION = "CONFIGURATION"
GENERATED = "GENERATED"
VENDORED = "VENDORED"
OTHER = "OTHER"

CATEGORIES: Tuple[str, ...] = (
    PRODUCTION, TEST, DOCUMENTATION, CONFIGURATION, GENERATED, VENDORED, OTHER)

_VENDORED_DIRS = {
    "vendor", "vendors", "vendored", "third_party", "third-party",
    "_vendor", "node_modules", "extern", "external",
}
_GENERATED_DIRS = {"generated", "gen", "__generated__", "autogen",
                   "migrations"}
_GENERATED_SUFFIXES = (
    "_pb2.py", "_pb2_grpc.py", ".generated.py", ".gen.py", ".pb.go",
)
_TEST_DIRS = {"tests", "test", "testing", "spec", "specs", "testdata"}
_DOC_DIRS = {"docs", "doc", "documentation", "wiki"}
_DOC_SUFFIXES = (".md", ".rst", ".adoc", ".textile", ".rtf", ".pdf")
_CONFIG_DIRS = {".github", ".circleci", ".gitlab", ".git"}
_CONFIG_SUFFIXES = (
    ".cfg", ".ini", ".toml", ".yaml", ".yml", ".json", ".xml",
    ".properties", ".conf", ".lock", ".in",
)
_CONFIG_NAMES = {
    "setup.py", "setup.cfg", "pyproject.toml", "tox.ini", "pytest.ini",
    "mypy.ini", "ruff.toml", ".flake8", ".coveragerc", ".editorconfig",
    ".gitignore", ".gitattributes", ".dockerignore", "requirements.txt",
    "requirements-dev.txt", "requirements_test.txt", "constraints.txt",
    "manifest.in", "makefile", "dockerfile", "docker-compose.yml",
    "docker-compose.yaml", "package.json", "package-lock.json",
}
_DOC_NAMES = {
    "readme", "changelog", "changes", "license", "licence", "contributing",
    "authors", "code_of_conduct", "security", "install", "history",
}
_PYTHON_SUFFIXES = (".py", ".pyi")


def _parts(path: str) -> list:
    norm = (path or "").replace("\\", "/").strip("/")
    return [p for p in norm.lower().split("/") if p]


def classify_file(path: str) -> str:
    """返回文件类别（CATEGORIES 之一）。path 为空时返回 OTHER。"""
    parts = _parts(path)
    if not parts:
        return OTHER
    basename = parts[-1]
    dirs = set(parts[:-1])

    if dirs & _VENDORED_DIRS:
        return VENDORED
    if (dirs & _GENERATED_DIRS
            or basename.endswith(_GENERATED_SUFFIXES)
            or ".generated." in basename):
        return GENERATED
    if (dirs & _TEST_DIRS
            or basename.startswith("test_")
            or basename.endswith("_test.py")
            or basename == "conftest.py"):
        return TEST
    if basename in _CONFIG_NAMES or (dirs & _CONFIG_DIRS):
        return CONFIGURATION
    doc_stem = basename.split(".", 1)[0]
    if (dirs & _DOC_DIRS
            or basename.endswith(_DOC_SUFFIXES)
            or basename.endswith(".txt") and basename not in _CONFIG_NAMES
            or doc_stem in _DOC_NAMES):
        return DOCUMENTATION
    if basename.endswith(_CONFIG_SUFFIXES):
        return CONFIGURATION
    if basename.endswith(_PYTHON_SUFFIXES):
        return PRODUCTION
    return OTHER


def is_production_python(path: str) -> bool:
    return (path or "").lower().endswith(_PYTHON_SUFFIXES) and \
        classify_file(path) == PRODUCTION