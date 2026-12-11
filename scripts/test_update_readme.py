"""Tests for update_readme. Run: python3 -m unittest discover -s scripts -v"""

from __future__ import annotations

import unittest

import update_readme as ur

LOGIN = "JakeTRogers"
GH = f"https://github.com/{LOGIN}"


def repo(
    name,
    *,
    description="desc",
    archived=False,
    pushed="2026-01-01T00:00:00Z",
    release=None,
):
    return {
        "name": name,
        "url": f"https://github.com/{LOGIN}/{name}",
        "description": description,
        "isArchived": archived,
        "pushedAt": pushed,
        "latestRelease": release,
    }


def release(tag, published):
    return {
        "tagName": tag,
        "url": f"https://example.test/{tag}",
        "publishedAt": published,
    }


def pr(title, repo_name, merged, *, owner=LOGIN, number=1):
    return {
        "title": title,
        "url": f"https://github.com/{owner}/{repo_name}/pull/{number}",
        "mergedAt": merged,
        "repository": {
            "name": repo_name,
            "url": f"https://github.com/{owner}/{repo_name}",
            "owner": {"login": owner},
        },
    }


class MarkdownEscapeTest(unittest.TestCase):
    def test_escapes_markdown_syntax(self):
        self.assertEqual(
            ur.md_escape("a|b *c* [d] <e> `f` ~g~"),
            r"a\|b \*c\* \[d\] \<e\> \`f\` \~g\~",
        )

    def test_escapes_only_entity_like_ampersands(self):
        self.assertEqual(ur.md_escape("download & install"), "download & install")
        self.assertEqual(ur.md_escape("&amp; &#169;"), r"\&amp; \&#169;")

    def test_collapses_whitespace(self):
        self.assertEqual(ur.md_escape("  one\n two\t three "), "one two three")


class FormatDateTest(unittest.TestCase):
    def test_formats_utc_timestamp(self):
        self.assertEqual(ur.format_date("2026-12-01T23:59:59Z"), "Dec 1, 2026")


class ReplaceSectionTest(unittest.TestCase):
    TEXT = "intro\n<!-- x:start -->\nold\n<!-- x:end -->\noutro\n"

    def test_replaces_only_between_markers(self):
        self.assertEqual(
            ur.replace_section(self.TEXT, "x", "new"),
            "intro\n<!-- x:start -->\nnew\n<!-- x:end -->\noutro\n",
        )

    def test_is_idempotent(self):
        once = ur.replace_section(self.TEXT, "x", "new")
        self.assertEqual(ur.replace_section(once, "x", "new"), once)

    def test_keeps_backslashes_literal(self):
        result = ur.replace_section(self.TEXT, "x", r"a \| b \1")
        self.assertIn(r"a \| b \1", result)

    def test_missing_markers_raise(self):
        with self.assertRaisesRegex(ValueError, "found 0"):
            ur.replace_section("no markers here", "x", "new")

    def test_duplicate_markers_raise(self):
        with self.assertRaisesRegex(ValueError, "found 2"):
            ur.replace_section(self.TEXT + self.TEXT, "x", "new")


class RenderProjectsTest(unittest.TestCase):
    def test_orders_by_release_then_push_and_hides_archived_and_profile(self):
        table = ur.render_projects(
            [
                repo("old-release", release=release("v1", "2026-01-01T00:00:00Z")),
                repo("no-release-recent", pushed="2026-06-01T00:00:00Z"),
                repo("new-release", release=release("v2", "2026-05-01T00:00:00Z")),
                repo("no-release-old", pushed="2025-01-01T00:00:00Z"),
                repo(
                    "archived",
                    archived=True,
                    release=release("v9", "2026-12-01T00:00:00Z"),
                ),
                repo(LOGIN.lower()),
            ],
            LOGIN,
        )
        names = [
            line.split("]")[0].removeprefix("| [") for line in table.splitlines()[2:]
        ]
        self.assertEqual(
            names, ["new-release", "old-release", "no-release-recent", "no-release-old"]
        )

    def test_row_format(self):
        table = ur.render_projects(
            [
                repo(
                    "tool",
                    description="splits | things",
                    release=release("v1.2.3", "2026-12-11T15:00:00Z"),
                )
            ],
            LOGIN,
        )
        self.assertEqual(
            table.splitlines()[2],
            f"| [tool](https://github.com/{LOGIN}/tool) | splits \\| things"
            " | [v1.2.3](https://example.test/v1.2.3) · Dec 11, 2026 |",
        )

    def test_placeholders_for_missing_description_and_release(self):
        row = ur.render_projects([repo("bare", description=None)], LOGIN).splitlines()[
            2
        ]
        self.assertTrue(row.endswith("| — | — |"), row)

    def test_empty(self):
        self.assertEqual(ur.render_projects([], LOGIN), "_No public projects yet._")


class RenderMergedTest(unittest.TestCase):
    def test_groups_same_title_across_repos(self):
        text = ur.render_merged(
            [
                pr("docs: shared change", "zeta", "2026-12-11T10:00:00Z"),
                pr("docs: shared change", "alpha", "2026-12-11T12:00:00Z"),
                pr("Lone fix", "beta", "2026-12-10T09:00:00Z"),
            ],
            LOGIN,
        )
        self.assertEqual(
            text.splitlines(),
            [
                f"- **docs: shared change** — [alpha]({GH}/alpha/pull/1),"
                f" [zeta]({GH}/zeta/pull/1) · Dec 11, 2026",
                f"- **Lone fix** — [beta]({GH}/beta/pull/1) · Dec 10, 2026",
            ],
        )

    def test_orders_by_merge_time_and_limits_groups(self):
        prs = [
            pr(f"change {n}", "repo", f"2026-12-{n:02d}T00:00:00Z")
            for n in range(1, 10)
        ]
        lines = ur.render_merged(prs, LOGIN, limit=3).splitlines()
        self.assertEqual(
            [line.split("**")[1] for line in lines],
            ["change 9", "change 8", "change 7"],
        )

    def test_names_owner_for_other_peoples_repos(self):
        text = ur.render_merged(
            [pr("Fix typo", "tool", "2026-12-01T00:00:00Z", owner="someone")], LOGIN
        )
        self.assertIn("[someone/tool](", text)

    def test_skips_profile_repo_and_non_pull_request_nodes(self):
        text = ur.render_merged(
            [{}, pr("Tweak bio", LOGIN, "2026-12-01T00:00:00Z")], LOGIN
        )
        self.assertEqual(text, "_Nothing merged recently._")

    def test_escapes_titles(self):
        text = ur.render_merged(
            [pr("Handle <nil> *safely*", "r", "2026-12-01T00:00:00Z")], LOGIN
        )
        self.assertIn(r"**Handle \<nil\> \*safely\***", text)


class RenderReadmeTest(unittest.TestCase):
    def test_fills_both_sections_and_keeps_the_rest(self):
        readme = (
            "# Hi\n<!-- projects:start --><!-- projects:end -->\n"
            "<!-- merged:start --><!-- merged:end -->\nbye\n"
        )
        data = {
            "user": {"repositories": {"nodes": [repo("tool")]}},
            "search": {"nodes": [pr("Ship it", "tool", "2026-12-01T00:00:00Z")]},
        }
        result = ur.render_readme(readme, data, LOGIN)
        self.assertTrue(result.startswith("# Hi\n<!-- projects:start -->\n| Project"))
        self.assertIn("- **Ship it** — [tool]", result)
        self.assertTrue(result.endswith("<!-- merged:end -->\nbye\n"))
        self.assertEqual(ur.render_readme(result, data, LOGIN), result)


if __name__ == "__main__":
    unittest.main()
