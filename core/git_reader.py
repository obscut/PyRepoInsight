import subprocess
from datetime import datetime, timezone

from .versioned_static import measure


def inspect(repo, sha):
    def git(*args):
        return subprocess.run(["git", "--no-replace-objects", "-C", str(repo), *args],
                              check=True, capture_output=True, timeout=45).stdout

    if git("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError("需要完整仓库")
    if git("cat-file", "-t", sha).strip() != b"commit":
        raise ValueError("SHA 必须指向提交")
    stamp, *parents = git("show", "-s", "--format=%ct %P", sha).decode().split()
    month = datetime.fromtimestamp(int(stamp), timezone.utc).strftime("%Y-%m")
    base = parents[0] if parents else ""
    diff = git("diff-tree", "--no-commit-id", "-r", "-M50%", "--raw", "-z",
               "--no-abbrev", "--root", *([base, sha] if base else [sha]))
    fields = iter(diff.decode("utf8").split("\0")[:-1])
    files = []
    for header in fields:
        mode, _, blob, _, change = header.split()
        old = next(fields)
        path = next(fields) if change.startswith("R") else old
        status, metrics = "ok", {}
        if not old.endswith(".py"):
            status = "non_python"
        elif change == "A":
            status = "added"
        elif mode not in (":100644", ":100755"):
            status = "not_regular"
        elif int(git("cat-file", "-s", blob)) > 1000000:
            status = "oversize"
        else:
            raw = git("cat-file", "blob", blob)
            try:
                metrics = measure(raw)
            except (SyntaxError, ValueError, LookupError, RecursionError, ArithmeticError):
                status = "parse_error"
        files.append(dict(path=path, old_path=old, change=change, status=status, metrics=metrics))
    return dict(parent=base, merge=len(parents) > 1, month=month), files
