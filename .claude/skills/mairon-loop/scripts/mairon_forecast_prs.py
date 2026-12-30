"""Match forecast pull requests against opened and merged events."""
import re

PR_REF = re.compile(r"(?:(?P<repo>[A-Za-z0-9._-]+)#|#)?(?P<number>\d+)\s*$")


def _pr_key(entry):
    if isinstance(entry, str):
        match = PR_REF.search(entry.replace(" ", ""))
        if not match:
            return None
        repo = match.group("repo")
        return (repo, int(match.group("number")))
    if isinstance(entry, dict):
        repo = entry.get("repo")
        number = entry.get("number", entry.get("pr"))
        if isinstance(number, str):
            parsed = _pr_key(number if "#" in number or repo is None else f"{repo}#{number}")
            if parsed:
                return parsed if repo is None else (repo, parsed[1])
        if repo and number is not None:
            try:
                return (str(repo), int(number))
            except (TypeError, ValueError):
                return None
        if isinstance(entry.get("pr"), str):
            return _pr_key(entry["pr"])
    return None


def _actual_pr_sets(prs):
    merged, opened = set(), set()
    for row in prs or []:
        repo, number, metric = row.get("repo"), row.get("number"), row.get("metric")
        if not repo or number is None:
            continue
        key = (str(repo), int(number))
        short = (str(repo).split("/")[-1], int(number))
        if metric == "merged":
            merged.update((key, short))
        elif metric == "opened":
            opened.update((key, short))
    return merged, opened


def _pr_hit(target, key, merged, opened):
    label = (target or "merged").strip().lower()
    if key is None:
        return "unscored"
    aliases = {key, (key[0].split("/")[-1], key[1])}
    if label in {"merged", "merge", "stage 5", "stage5"}:
        return "hit" if aliases & merged else "miss"
    if label in {"opened", "open"}:
        return "hit" if aliases & opened else "miss"
    if aliases & merged:
        return "hit"
    return "unverified"
