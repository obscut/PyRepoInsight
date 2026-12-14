"""Generate synthetic data only in a new directory."""
import json
import subprocess
from pathlib import Path


def build(root):
    repo = root / "demo"
    manifest = root / "sample.json"
    repo.mkdir(parents=True, exist_ok=False)

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), "-c", "user.name=Fixture",
                                        "-c", "user.email=demo@example.invalid",
                                        "-c", "commit.gpgsign=false", *args]).decode().strip()

    def commit(message):
        git("add", ".")
        git("commit", "-qm", message)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    src = repo / "count.py"
    src.write_text("def count(xs):\n    if xs:\n        return len(xs)\n", encoding="utf8")
    bad = repo / "broken.py"
    bad.write_text("if :\n", encoding="utf8")
    commit("initial")
    src.write_text("def count(xs):\n    return len(xs)\n", encoding="utf8")
    bad.unlink()
    (repo / "test_count.py").write_text("pass\n", encoding="utf8")
    fix = commit("handle empty list")
    src.write_text("def count(xs, start=0):\n    return start + len(xs)\n", encoding="utf8")
    feature = commit("add offset")
    rows = [dict(issue=i, pr=i+10, sha=sha, merged=True, labels=[label],
                 body=f"Closes #{i}", pr_commits=[sha])
            for i, sha, label in [(1, fix, "bug"), (2, feature, "enhancement")]]
    with manifest.open("x", encoding="utf8") as stream:
        json.dump(dict(repository="synthetic/demo", samples=rows), stream, indent=2)
    return repo, manifest


if __name__ == "__main__":
    build(Path("data"))
