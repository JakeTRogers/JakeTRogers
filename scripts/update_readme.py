#!/usr/bin/env python3
"""Regenerate the auto-updated sections of the GitHub profile README.

Each generated section sits between a pair of HTML comment markers:

    <!-- projects:start -->
    ...generated, overwritten on every run...
    <!-- projects:end -->

Everything outside the markers is left alone, so edit the rest by hand.

Run it locally with:

    GITHUB_TOKEN=$(gh auth token) python3 scripts/update_readme.py

Dates come out absolute ("Dec 11, 2026") rather than relative ("2 days ago"),
so the README only changes, and the workflow only commits, when something new
actually happened.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

GRAPHQL_URL = "https://api.github.com/graphql"

# Distinct changes listed under "Recently merged". A change landed in several
# repos under the same pull request title counts once.
MERGED_LIMIT = 6

# Merged pull requests fetched before grouping them by title.
SEARCH_WINDOW = 50

# Public repos to leave out of the projects table, by name.
HIDDEN_REPOS: frozenset[str] = frozenset()

# Tags fetched per repo, newest first, when looking for its latest version.
TAG_WINDOW = 20

# A plain version tag: v1.2.3 or 1.2.3. It leaves out prereleases (v2.0.0-rc1),
# moving major tags (v1) and tags for side artifacts (gitstatusd-v1.5.5-1).
VERSION_TAG = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")

DEFAULT_README = Path(__file__).resolve().parent.parent / "README.md"

QUERY = """
query($login: String!, $search: String!, $window: Int!, $tags: Int!) {
  user(login: $login) {
    repositories(first: 100, privacy: PUBLIC, ownerAffiliations: OWNER,
                 isFork: false, orderBy: {field: PUSHED_AT, direction: DESC}) {
      nodes {
        name
        url
        description
        isArchived
        pushedAt
        latestRelease { tagName url publishedAt }
        refs(refPrefix: "refs/tags/", first: $tags,
             orderBy: {field: TAG_COMMIT_DATE, direction: DESC}) {
          nodes {
            name
            target {
              ... on Tag { tagger { date } }
              ... on Commit { committedDate }
            }
          }
        }
      }
    }
  }
  search(query: $search, type: ISSUE, first: $window) {
    nodes {
      ... on PullRequest {
        title
        url
        mergedAt
        repository { name url owner { login } }
      }
    }
  }
}
"""

_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def md_escape(text: str) -> str:
    """Make free text (titles, descriptions) render literally in Markdown."""
    text = " ".join(text.split())
    text = re.sub(r"([\\`*_\[\]<>|~])", r"\\\1", text)
    # Only an ampersand that starts an entity (&amp; &#169;) needs escaping.
    return re.sub(r"&(?=#?\w+;)", r"\\&", text)


def format_date(iso: str) -> str:
    """Turn a GitHub timestamp into 'Dec 11, 2026' (UTC, locale-independent)."""
    moment = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return f"{_MONTHS[moment.month - 1]} {moment.day}, {moment.year}"


def replace_section(text: str, name: str, body: str) -> str:
    """Replace what sits between <!-- name:start --> and <!-- name:end -->."""
    start, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
    matches = pattern.findall(text)
    if len(matches) != 1:
        raise ValueError(
            f"README needs exactly one {start} … {end} pair, found {len(matches)}"
        )
    # A function replacement keeps backslashes in body literal.
    return pattern.sub(lambda _: f"{start}\n{body}\n{end}", text)


class Version(NamedTuple):
    tag: str
    url: str
    date: str | None


def latest_version(repo: Mapping[str, Any]) -> Version | None:
    """The repo's highest plain version tag, linked to its release if it has one.

    Repos that tag versions without publishing releases still get a version,
    and a tag that isn't a plain version never wins, even when GitHub marks its
    release as the latest.
    """
    candidates: dict[str, Version] = {}
    for ref in (repo.get("refs") or {}).get("nodes") or []:
        if VERSION_TAG.fullmatch(ref["name"]):
            target = ref.get("target") or {}
            date = (target.get("tagger") or {}).get("date") or target.get(
                "committedDate"
            )
            url = f"{repo['url']}/releases/tag/{ref['name']}"
            candidates[ref["name"]] = Version(ref["name"], url, date)
    release = repo.get("latestRelease")
    if release and VERSION_TAG.fullmatch(release["tagName"]):
        candidates[release["tagName"]] = Version(
            release["tagName"], release["url"], release["publishedAt"]
        )
    if not candidates:
        return None
    return max(candidates.values(), key=lambda version: _version_key(version.tag))


def _version_key(tag: str) -> tuple[int, ...]:
    match = VERSION_TAG.fullmatch(tag)
    assert match is not None
    return tuple(int(part) for part in match.groups())


def render_projects(repos: Iterable[Mapping[str, Any]], login: str) -> str:
    """A table of public repos, most recently versioned first."""
    shown = [
        (repo, latest_version(repo))
        for repo in repos
        if not repo["isArchived"]
        and repo["name"].lower() != login.lower()
        and repo["name"] not in HIDDEN_REPOS
    ]
    shown.sort(
        key=lambda item: (
            (item[1] and item[1].date) or "",
            item[0].get("pushedAt") or "",
        ),
        reverse=True,
    )
    if not shown:
        return "_No public projects yet._"

    rows = [
        "| Project | What it does | Latest version |",
        "| --- | --- | --- |",
    ]
    for repo, latest in shown:
        if latest is None:
            version = "—"
        else:
            version = f"[{md_escape(latest.tag)}]({latest.url})"
            if latest.date:
                version += f" · {format_date(latest.date)}"
        project = f"[{md_escape(repo['name'])}]({repo['url']})"
        description = md_escape(repo.get("description") or "") or "—"
        rows.append(f"| {project} | {description} | {version} |")
    return "\n".join(rows)


def render_merged(
    pull_requests: Iterable[Mapping[str, Any]],
    login: str,
    limit: int = MERGED_LIMIT,
) -> str:
    """A list of recently merged pull requests, one line per distinct title.

    The same change landed across several repos (same title) becomes one line
    that links each repo to its own pull request.
    """
    profile_repo = login.lower()
    merged = [
        pr
        for pr in pull_requests
        if pr.get("mergedAt")
        and not (
            pr["repository"]["owner"]["login"].lower() == profile_repo
            and pr["repository"]["name"].lower() == profile_repo
        )
    ]
    merged.sort(key=lambda pr: pr["mergedAt"], reverse=True)

    groups: dict[str, list[Mapping[str, Any]]] = {}
    for pr in merged:
        groups.setdefault(" ".join(pr["title"].split()), []).append(pr)

    lines = []
    for title, prs in list(groups.items())[:limit]:
        links = sorted((_repo_label(pr["repository"], login), pr["url"]) for pr in prs)
        repos = ", ".join(f"[{md_escape(label)}]({url})" for label, url in links)
        latest = format_date(prs[0]["mergedAt"])
        lines.append(f"- **{md_escape(title)}** — {repos} · {latest}")
    return "\n".join(lines) or "_Nothing merged recently._"


def _repo_label(repository: Mapping[str, Any], login: str) -> str:
    owner = repository["owner"]["login"]
    if owner.lower() == login.lower():
        return repository["name"]
    return f"{owner}/{repository['name']}"


def render_readme(text: str, data: Mapping[str, Any], login: str) -> str:
    """Fill every generated section of the README from one API response."""
    repos = data["user"]["repositories"]["nodes"]
    pull_requests = data["search"]["nodes"]
    text = replace_section(text, "projects", render_projects(repos, login))
    return replace_section(text, "merged", render_merged(pull_requests, login))


def fetch(login: str, token: str) -> dict[str, Any]:
    """Ask the GitHub GraphQL API for public repos and merged pull requests."""
    payload = {
        "query": QUERY,
        "variables": {
            "login": login,
            "search": f"author:{login} is:pr is:merged is:public sort:updated-desc",
            "window": SEARCH_WINDOW,
            "tags": TAG_WINDOW,
        },
    }
    request = urllib.request.Request(
        GRAPHQL_URL,
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "profile-readme-updater",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")
        raise RuntimeError(f"GitHub API returned {error.code}: {detail}") from error
    if body.get("errors"):
        messages = "; ".join(e.get("message", str(e)) for e in body["errors"])
        raise RuntimeError(f"GitHub API query failed: {messages}")
    if not body.get("data", {}).get("user"):
        raise RuntimeError(f"GitHub user {login!r} not found")
    return body["data"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--login",
        default=os.environ.get("GITHUB_REPOSITORY_OWNER"),
        help="GitHub username (default: $GITHUB_REPOSITORY_OWNER)",
    )
    parser.add_argument(
        "--readme",
        type=Path,
        default=DEFAULT_README,
        help="README to update (default: %(default)s)",
    )
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        parser.error("set GITHUB_TOKEN, e.g. GITHUB_TOKEN=$(gh auth token)")
    if not args.login:
        parser.error("pass --login or set GITHUB_REPOSITORY_OWNER")

    original = args.readme.read_text(encoding="utf-8")
    updated = render_readme(original, fetch(args.login, token), args.login)
    if updated == original:
        print(f"{args.readme} is already up to date.")
        return 0
    args.readme.write_text(updated, encoding="utf-8")
    print(f"Updated {args.readme}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
