import re


def classify(row):
    """Offline PR excerpts are unverified. Never infer A from text."""
    for key in ("issue", "pr"):
        if type(row[key]) is not int or row[key] <= 0:
            raise ValueError(key)
    if row["issue"] == row["pr"] or not re.fullmatch("[0-9a-f]{40}", row["sha"]):
        raise ValueError("invalid issue/pr or SHA")
    if not isinstance(row["labels"], list) or not all(isinstance(x, str) for x in row["labels"]):
        raise ValueError("labels")
    labels = {x.strip().lower() for x in row["labels"]}
    kinds = {kind for tag, kind in (("bug", "bug"), ("enhancement", "feature"),
                                    ("feature", "feature"), ("refactor", "refactor"))
             if tag in labels}
    pattern = rf"(?im)^[ \t]*(?:fix(?:es|ed)?|clos(?:e|es|ed)|resolv(?:e|es|ed)) +#{row['issue']}[.!]?[ \t]*\r?$"
    explicit = re.search(pattern, row["body"])
    if not explicit or row["merged"] is not True or not isinstance(row["pr_commits"], list) or row["sha"] not in row["pr_commits"]:
        return "C", "other"
    return "B", next(iter(kinds)) if len(kinds) == 1 else "other"
