#!/usr/bin/env python3
"""Compact branch-to-main drain & idle-PR ownership report (stdlib only).

Reads either an injected JSON stats/PR fixture (`--input`) or live GitHub data
(`--live`, 1 GraphQL `gh` call per repo max; aborts immediately on HTTP 403 and
prints ``RATE_LIMITED`` without retrying or looping), then outputs:
  1. Per-repo branch-to-main commit drain ratio
     (e.g. ``107 of 392 remote commits reached main = 27%``).
  2. Open PRs idle strictly longer than ``--idle-hours`` (default 4h) with
     owner looked up via ``scripts/mairon_owner.py`` (``UNOWNED`` when missing,
     ``STALE_OWNER`` when the owner entry's PR is closed/merged), flagging
     ``CONFLICTING`` and ``no review`` states.
  3. Stale owner entries in the owners map whose tracked PRs are closed/merged.

Injected Input JSON Format:
    {
      "generated_at": "2026-12-24T19:00:00Z",
      "repos": [
        {
          "repo": "jleechanorg/worldai",
          "main_commits": 107,
          "remote_branch_only_commits": 285,
          "prs": [
            {
              "number": 12996,
              "title": "Example PR",
              "state": "OPEN",
              "updatedAt": "2026-12-24T12:00:00Z",
              "mergeable": "CONFLICTING",
              "reviewDecision": ""
            }
          ]
        }
      ]
    }
    (``total_remote_commits`` may also be provided instead of
    ``remote_branch_only_commits``.)

CLI Usage:
    python3 scripts/mairon_drain_report.py --input stats.json
    python3 scripts/mairon_drain_report.py --input stats.json --json
    python3 scripts/mairon_drain_report.py --live --repo jleechanorg/worldai --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mairon_owner  # noqa: E402
from mairon_seat_metrics import classify_seat, output_per_slot_hour, parse_iso_utc  # noqa: E402

DEFAULT_IDLE_HOURS = 4.0
GH_TIMEOUT_SECONDS = 60
CLOSED_PR_STATES = frozenset({"CLOSED", "MERGED"})
NO_REVIEW_DECISIONS = frozenset({"", "REVIEW_REQUIRED"})

REPO_PREFIX_ALIASES: dict[str, tuple[str, ...]] = {
    "worldai": ("wa", "worldai"),
    "worldai_fe": ("fe", "worldai_fe"),
    "ai_pet": ("ai_pet", "aipet"),
    "worldai_2d": ("worldai_2d", "2d"),
    "mairon": ("mairon",),
}

GRAPHQL_REPO_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef {
      name
      target {
        ... on Commit {
          history(first: 1) { totalCount }
        }
      }
    }
    pullRequests(states: [OPEN], first: 50, orderBy: {field: UPDATED_AT, direction: ASC}) {
      nodes {
        number
        title
        url
        state
        updatedAt
        mergeable
        reviewDecision
        headRefName
        commits { totalCount }
        reviews(first: 1) { totalCount }
      }
    }
  }
}
""".strip()

Runner = Callable[..., subprocess.CompletedProcess]


def _repo_short_name(repo: str) -> str:
    return repo.rsplit("/", 1)[-1].strip().lower()


def _repo_aliases(repo: str) -> tuple[str, ...]:
    short = _repo_short_name(repo)
    aliases = list(REPO_PREFIX_ALIASES.get(short, (short,)))
    if repo.lower() not in aliases:
        aliases.append(repo.lower())
    return tuple(dict.fromkeys(aliases))


def _extract_pr_refs(text: str) -> list[tuple[str, int]]:
    """Extract (prefix_lower, number) tuples like ('wa', 12996) or ('', 12946)."""
    refs: list[tuple[str, int]] = []
    for match in re.finditer(r"(?<![A-Za-z0-9_])([A-Za-z0-9_-]+)?#(\d+)(?!\d)", text):
        prefix = (match.group(1) or "").lower()
        number = int(match.group(2))
        refs.append((prefix, number))
    return refs


def _entry_pr_refs(entry: dict[str, Any]) -> list[tuple[str, int]]:
    refs: list[tuple[str, int]] = []
    scope = str(entry.get("scope") or "")
    refs.extend(_extract_pr_refs(scope))

    # Support slash-chained refs like "wa#12894/#12946" inheriting prior prefix
    inherited_prefix = ""
    resolved: list[tuple[str, int]] = []
    for prefix, num in refs:
        if prefix:
            inherited_prefix = prefix
            resolved.append((prefix, num))
        else:
            resolved.append((inherited_prefix, num))

    for key in ("pr", "prs"):
        val = entry.get(key)
        if isinstance(val, int) and not isinstance(val, bool):
            resolved.append(("", val))
        elif isinstance(val, str):
            resolved.extend(_extract_pr_refs(val))
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, int) and not isinstance(item, bool):
                    resolved.append(("", item))
                elif isinstance(item, str):
                    resolved.extend(_extract_pr_refs(item))
    return resolved


def _is_entry_marked_closed(entry: dict[str, Any]) -> bool:
    state = str(entry.get("state") or entry.get("pr_state") or "").strip().upper()
    return state in CLOSED_PR_STATES or entry.get("stale") is True


def _entry_has_closed_pr(
    entry: dict[str, Any],
    pr_states_by_ref: dict[tuple[str, int], str],
    default_repo_aliases: tuple[str, ...] = (),
) -> tuple[bool, list[str]]:
    """Return (is_stale, closed_pr_labels) when entry's tracked PRs are closed/merged."""
    if _is_entry_marked_closed(entry):
        return True, [str(entry.get("pr") or entry.get("scope") or "closed")]

    refs = _entry_pr_refs(entry)
    if not refs:
        return False, []

    closed_labels: list[str] = []
    has_open = False
    for prefix, num in refs:
        candidate_prefixes = (prefix,) if prefix else default_repo_aliases or ("",)
        matched_state: str | None = None
        for cand in candidate_prefixes:
            if (cand, num) in pr_states_by_ref:
                matched_state = pr_states_by_ref[(cand, num)]
                break
        if matched_state is None and ("*", num) in pr_states_by_ref:
            matched_state = pr_states_by_ref[("*", num)]
        if matched_state is None:
            continue
        if matched_state in CLOSED_PR_STATES:
            label = f"{prefix}#{num}" if prefix else f"#{num}"
            closed_labels.append(f"{label} ({matched_state})")
        elif matched_state == "OPEN":
            has_open = True

    return (bool(closed_labels) and not has_open), closed_labels


def lookup_pr_owner(
    repo: str,
    pr: dict[str, Any],
    areas: dict[str, dict[str, Any]],
    pr_states_by_ref: dict[tuple[str, int], str],
) -> dict[str, str]:
    """Look up PR owner in mairon_owner areas, returning OWNED/UNOWNED/STALE_OWNER."""
    number = pr.get("number")
    aliases = _repo_aliases(repo)
    matched_area: str | None = None
    matched_entry: dict[str, Any] | None = None

    explicit_area = pr.get("owner_area")
    if isinstance(explicit_area, str) and explicit_area in areas:
        matched_area = explicit_area
        matched_entry = areas[explicit_area]

    if matched_entry is None and isinstance(number, int) and not isinstance(number, bool):
        # 1. Exact PR ref match via mairon_owner.lookup candidates + strict boundary check
        for area_name, entry in areas.items():
            refs = _entry_pr_refs(entry)
            for prefix, ref_num in refs:
                if ref_num != number:
                    continue
                if not prefix or prefix in aliases:
                    matched_area = area_name
                    matched_entry = entry
                    break
            if matched_entry is not None:
                break

        # 2. Fallback: area key or surface embeds "<prefix>-<number>" or "-<number>"
        if matched_entry is None:
            num_pat = re.compile(
                rf"(?i)(?:^|[^a-z0-9])(?:{'|'.join(re.escape(a) for a in aliases)})?[-#]{number}(?!\d)"
            )
            for area_name, entry in areas.items():
                haystack = f"{area_name} {entry.get('surface', '')}"
                if num_pat.search(haystack):
                    matched_area = area_name
                    matched_entry = entry
                    break

    if matched_entry is None or matched_area is None:
        return {
            "owner": "UNOWNED",
            "owner_status": "UNOWNED",
            "owner_area": "",
            "owner_workspace": "",
        }

    is_stale, _ = _entry_has_closed_pr(
        matched_entry, pr_states_by_ref, default_repo_aliases=aliases
    )
    if is_stale:
        return {
            "owner": "STALE_OWNER",
            "owner_status": "STALE_OWNER",
            "owner_area": matched_area,
            "owner_workspace": str(matched_entry.get("workspace") or ""),
        }

    surface = str(matched_entry.get("surface") or "").strip() or matched_area
    return {
        "owner": surface,
        "owner_status": "OWNED",
        "owner_area": matched_area,
        "owner_workspace": str(matched_entry.get("workspace") or ""),
    }


def _compute_repo_ratio(repo_entry: dict[str, Any]) -> dict[str, Any]:
    repo_name = str(repo_entry.get("repo") or "unknown")
    main_commits = _safe_nonneg_int(
        repo_entry.get("main_commits")
        if repo_entry.get("main_commits") is not None
        else repo_entry.get("commits_reaching_main")
    )
    if repo_entry.get("total_remote_commits") is not None:
        total_remote = _safe_nonneg_int(repo_entry["total_remote_commits"])
        branch_only = max(0, total_remote - main_commits)
    elif repo_entry.get("remote_commits") is not None:
        total_remote = _safe_nonneg_int(repo_entry["remote_commits"])
        branch_only = max(0, total_remote - main_commits)
    else:
        branch_only = _safe_nonneg_int(
            repo_entry.get("remote_branch_only_commits")
            if repo_entry.get("remote_branch_only_commits") is not None
            else repo_entry.get("branch_only_commits")
        )
        total_remote = main_commits + branch_only

    pct = round((main_commits / total_remote) * 100) if total_remote > 0 else 0
    summary = f"{main_commits} of {total_remote} remote commits reached main = {pct}%"
    return {
        "repo": repo_name,
        "main_commits": main_commits,
        "remote_branch_only_commits": branch_only,
        "total_remote_commits": total_remote,
        "reached_main_pct": pct,
        "summary": summary,
    }


def _has_no_review(pr: dict[str, Any]) -> bool:
    decision = str(pr.get("reviewDecision") or "").strip().upper()
    if decision not in NO_REVIEW_DECISIONS:
        return False
    reviews = pr.get("reviews")
    if isinstance(reviews, list) and len(reviews) > 0:
        return False
    if isinstance(reviews, dict):
        total = reviews.get("totalCount")
        if isinstance(total, int) and not isinstance(total, bool) and total > 0:
            return False
    review_count = pr.get("reviewCount")
    if isinstance(review_count, int) and not isinstance(review_count, bool) and review_count > 0:
        return False
    return True


def build_drain_report(
    data: dict[str, Any],
    *,
    owners: dict[str, dict[str, Any]] | None = None,
    owners_path: Path | None = None,
    now: datetime | str | None = None,
    idle_hours: float = DEFAULT_IDLE_HOURS,
) -> dict[str, Any]:
    """Build structured drain report from injected repo stats & PR data."""
    if owners is not None:
        areas = owners
    else:
        target = owners_path or mairon_owner.MAP
        areas = mairon_owner.load(target) if Path(target).is_file() else {}

    ref_now = (
        parse_iso_utc(now)
        if now is not None
        else parse_iso_utc(data.get("generated_at")) or datetime.now(timezone.utc)
    )
    if ref_now is None:
        raise ValueError(f"Invalid reference timestamp: {now!r}")

    raw_repos = data.get("repos") or []
    if isinstance(raw_repos, dict):
        repos_list = [dict(v, repo=k) for k, v in raw_repos.items()]
    else:
        repos_list = list(raw_repos)

    # Index all PR states across all repos so stale owner references can be detected
    pr_states_by_ref: dict[tuple[str, int], str] = {}
    for repo_entry in repos_list:
        repo_name = str(repo_entry.get("repo") or "")
        aliases = _repo_aliases(repo_name)
        for pr in repo_entry.get("prs") or []:
            num = pr.get("number")
            if not isinstance(num, int) or isinstance(num, bool):
                continue
            state = str(pr.get("state") or "OPEN").strip().upper()
            for alias in aliases:
                pr_states_by_ref[(alias, num)] = state
            pr_states_by_ref.setdefault(("*", num), state)

    repo_ratios: list[dict[str, Any]] = []
    idle_prs: list[dict[str, Any]] = []
    idle_threshold = timedelta(hours=idle_hours)

    for repo_entry in repos_list:
        repo_name = str(repo_entry.get("repo") or "unknown")
        repo_ratios.append(_compute_repo_ratio(repo_entry))
        for pr in repo_entry.get("prs") or []:
            state = str(pr.get("state") or "OPEN").strip().upper()
            if state != "OPEN":
                continue
            updated_at = parse_iso_utc(pr.get("updatedAt"))
            if updated_at is None:
                continue
            idle_delta = ref_now - updated_at
            if not (idle_delta > idle_threshold):
                continue

            owner_info = lookup_pr_owner(repo_name, pr, areas, pr_states_by_ref)
            conflicting = str(pr.get("mergeable") or "").strip().upper() == "CONFLICTING"
            no_review = _has_no_review(pr)
            flags: list[str] = []
            if conflicting:
                flags.append("CONFLICTING")
            if no_review:
                flags.append("no review")

            idle_prs.append(
                {
                    "repo": repo_name,
                    "number": pr.get("number"),
                    "title": pr.get("title") or "",
                    "url": pr.get("url") or "",
                    "updatedAt": updated_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "idle_hours": round(idle_delta.total_seconds() / 3600.0, 2),
                    "owner": owner_info["owner"],
                    "owner_status": owner_info["owner_status"],
                    "owner_area": owner_info["owner_area"],
                    "conflicting": conflicting,
                    "no_review": no_review,
                    "flags": flags,
                }
            )

    stale_owners: list[dict[str, Any]] = []
    for area_name, entry in sorted(areas.items()):
        is_stale, closed_prs = _entry_has_closed_pr(entry, pr_states_by_ref)
        if is_stale:
            stale_owners.append(
                {
                    "area": area_name,
                    "surface": str(entry.get("surface") or ""),
                    "workspace": str(entry.get("workspace") or ""),
                    "status": "STALE_OWNER",
                    "closed_prs": closed_prs,
                }
            )

    return {
        "generated_at": ref_now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "idle_threshold_hours": float(idle_hours),
        "repos": repo_ratios,
        "idle_prs": idle_prs,
        "stale_owners": stale_owners,
    }


def _is_rate_limited_error(stderr: str, stdout: str = "") -> bool:
    combined = f"{stderr}\n{stdout}".lower()
    return (
        "http 403" in combined
        or "403 forbidden" in combined
        or "rate limit" in combined
        or "rate_limited" in combined
        or "api rate limit exceeded" in combined
    )


def _safe_nonneg_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if value >= 0 else 0


def fetch_live_repo_stats(
    repos: Sequence[str],
    *,
    runner: Runner = subprocess.run,
) -> tuple[dict[str, Any] | None, bool]:
    """Fetch live branch/PR stats using at most 1 `gh` call per repo; abort on HTTP 403."""
    env = dict(os.environ)
    env["GH_PROMPT_DISABLED"] = "1"
    env["GH_NO_UPDATE_NOTIFIER"] = "1"
    env["GH_PAGER"] = ""

    timeout_bin = shutil.which("timeout")
    gh_prefix = [timeout_bin, f"{GH_TIMEOUT_SECONDS}s", "gh"] if timeout_bin else ["gh"]

    results: list[dict[str, Any]] = []
    for repo in repos:
        if "/" not in repo:
            raise ValueError(f"Expected owner/repo format, got {repo!r}")
        owner, name = repo.split("/", 1)
        cmd = gh_prefix + [
            "api",
            "graphql",
            "-f",
            f"query={GRAPHQL_REPO_QUERY}",
            "-f",
            f"owner={owner}",
            "-f",
            f"name={name}",
        ]
        proc = runner(
            cmd,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_SECONDS,
            env=env,
            check=False,
        )
        if proc.returncode != 0:
            if _is_rate_limited_error(proc.stderr or "", proc.stdout or ""):
                return None, True
            raise RuntimeError(
                f"gh api graphql failed for {repo} (rc={proc.returncode}): {(proc.stderr or '').strip()}"
            )

        payload = json.loads(proc.stdout)
        if not isinstance(payload, dict):
            raise RuntimeError(
                f"gh api graphql returned non-object payload for {repo}"
            )
        errors = payload.get("errors")
        first_err_msg = ""
        if isinstance(errors, list):
            for err in errors:
                if isinstance(err, dict):
                    err_type = str(err.get("type") or "").upper()
                    err_msg = str(err.get("message") or "")
                else:
                    err_type = ""
                    err_msg = str(err)
                if err_type == "RATE_LIMITED" or _is_rate_limited_error(err_msg):
                    return None, True
                if not first_err_msg and err_msg:
                    first_err_msg = err_msg
        data = payload.get("data")
        repo_node = data.get("repository") if isinstance(data, dict) else None
        if not isinstance(repo_node, dict):
            detail = f": {first_err_msg}" if first_err_msg else ""
            raise RuntimeError(
                f"gh api graphql returned missing or non-object repository payload for {repo}{detail}"
            )
        default_ref = repo_node.get("defaultBranchRef")
        default_ref = default_ref if isinstance(default_ref, dict) else {}
        target = default_ref.get("target")
        target = target if isinstance(target, dict) else {}
        history = target.get("history")
        history = history if isinstance(history, dict) else {}
        main_commits = _safe_nonneg_int(history.get("totalCount"))
        pull_requests = repo_node.get("pullRequests")
        raw_pr_nodes = pull_requests.get("nodes") if isinstance(pull_requests, dict) else None
        pr_nodes = (
            [pr for pr in raw_pr_nodes if isinstance(pr, dict)]
            if isinstance(raw_pr_nodes, list)
            else []
        )
        branch_only_commits = sum(
            _safe_nonneg_int(
                pr["commits"].get("totalCount") if isinstance(pr.get("commits"), dict) else None
            )
            for pr in pr_nodes
        )
        results.append(
            {
                "repo": repo,
                "main_commits": main_commits,
                "remote_branch_only_commits": branch_only_commits,
                "prs": pr_nodes,
            }
        )

    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repos": results,
    }, False


def format_human_report(report: dict[str, Any]) -> str:
    """Render a compact, readable text drain report."""
    lines: list[str] = [f"Drain Report ({report['generated_at']}):"]
    for repo in report["repos"]:
        lines.append(f"  {repo['repo']}: {repo['summary']}")

    idle_prs = report["idle_prs"]
    lines.append(
        f"Idle Open PRs (>{report['idle_threshold_hours']:g}h): {len(idle_prs)}"
    )
    for pr in idle_prs:
        flags_str = f" [{', '.join(pr['flags'])}]" if pr["flags"] else ""
        lines.append(
            f"  {pr['repo']}#{pr['number']} idle={pr['idle_hours']}h "
            f"owner={pr['owner']}{flags_str} {pr['title']}"
        )

    stale_owners = report["stale_owners"]
    if stale_owners:
        lines.append(f"Stale Owners ({len(stale_owners)}):")
        for entry in stale_owners:
            lines.append(
                f"  {entry['status']} {entry['area']} ({entry['surface']}): "
                f"{', '.join(entry['closed_prs'])}"
            )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compact branch-to-main drain and idle-PR ownership report."
    )
    parser.add_argument("--input", type=Path, default=None, help="Injected JSON input fixture")
    parser.add_argument("--live", action="store_true", help="Fetch live stats via gh (1 call/repo)")
    parser.add_argument(
        "--repo",
        action="append",
        dest="repos",
        default=None,
        help="GitHub owner/repo for --live mode (repeatable)",
    )
    parser.add_argument("--owners", type=Path, default=None, help="Override surface-owners.json path")
    parser.add_argument(
        "--idle-hours",
        type=float,
        default=DEFAULT_IDLE_HOURS,
        help="Idle PR threshold in hours (strictly greater than; default 4.0)",
    )
    parser.add_argument("--now", type=str, default=None, help="Override UTC ISO-8601 reference time")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    runner: Runner = subprocess.run,
) -> int:
    args = build_parser().parse_args(argv)
    if args.live:
        repos = args.repos or ["jleechanorg/worldai", "jleechanorg/worldai_fe"]
        data, rate_limited = fetch_live_repo_stats(repos, runner=runner)
        if rate_limited or data is None:
            sys.stdout.write("RATE_LIMITED\n")
            return 1
    elif args.input is not None:
        data = json.loads(args.input.read_text(encoding="utf-8"))
    else:
        sys.stderr.write("Specify --input <path.json> or --live\n")
        return 2

    report = build_drain_report(
        data,
        owners_path=args.owners,
        now=args.now,
        idle_hours=args.idle_hours,
    )
    if args.json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        sys.stdout.write(format_human_report(report) + "\n")
    return 0


__all__ = [
    "build_drain_report",
    "classify_seat",
    "fetch_live_repo_stats",
    "format_human_report",
    "lookup_pr_owner",
    "main",
    "output_per_slot_hour",
]


if __name__ == "__main__":
    raise SystemExit(main())
