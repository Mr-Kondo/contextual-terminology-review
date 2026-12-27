"""打ち切られた比較から監視対象の変更を検知する。ネットワークは使わない。"""

import sys
import unittest
from unittest.mock import Mock

from helpers import ROOT

sys.path.insert(0, str(ROOT / "tools"))
from upstream_watch import ApiError, run_check  # noqa: E402


REPO = "repos/example/upstream"
BASE, HEAD = "1" * 40, "2" * 40
DATE = "2026-01-01T00:00:00Z"
TREES = f"{REPO}/git/trees"
BASE_TREE = f"{TREES}/{BASE}?recursive=1"
HEAD_TREE = f"{TREES}/{HEAD}?recursive=1"


def blob(path, sha="a" * 40, mode="100644"):
    return {"path": path, "type": "blob", "sha": sha, "mode": mode}


def directory(path, sha):
    return {"path": path, "type": "tree", "sha": sha, "mode": "040000"}


class UpstreamWatch(unittest.TestCase):
    def setUp(self):
        self.files = [{"filename": f"unwatched/{n}.txt"} for n in range(300)]
        self.responses = {
            REPO: {"default_branch": "main"},
            f"{REPO}/commits/main": {"sha": HEAD, "commit": {"committer": {"date": DATE}}},
            f"{REPO}/compare/{BASE}...{HEAD}": {"files": self.files, "ahead_by": 160},
            BASE_TREE: {"truncated": False, "tree": []},
            HEAD_TREE: {"truncated": False, "tree": []},
            f"{REPO}/releases?per_page=30": [],
        }
        self.api = Mock()
        self.api.get.side_effect = self.get
        self.source = {
            "id": "upstream",
            "kind": "repo",
            "repo": "example/upstream",
            "license": {"spdx": "none"},
            "reviewed": {"ref": "old", "sha": BASE, "at": DATE},
            "watch": {"enabled": True, "paths": ["tools/*"]},
        }

    def get(self, url):
        if url.startswith(f"{REPO}/commits?"):
            return []
        response = self.responses[url]
        if isinstance(response, ApiError):
            raise response
        return response

    def result(self):
        return run_check({"sources": [self.source]}, self.api)["results"][0]

    def assert_no_history_queries(self):
        self.assertFalse(any("/commits?" in call.args[0] for call in self.api.get.call_args_list))

    def assert_tree_requests(self, *expected):
        actual = [call.args[0] for call in self.api.get.call_args_list if call.args[0].startswith(TREES)]
        self.assertCountEqual(actual, expected)

    def test_recovers_deletion_omitted_from_compare(self):
        retained = blob("tools/keep.py")
        self.responses[BASE_TREE]["tree"] = [
            blob("tools/install.py"),
            blob("unwatched/old.txt"),
            retained,
        ]
        self.responses[HEAD_TREE]["tree"] = [retained]

        result = self.result()

        self.assertEqual(result["relevant_files"], ["tools/install.py"])
        self.assertEqual(result["relevant_count"], 1)
        self.assertEqual(result["status"], "changed")
        self.assertTrue(result["truncated"])
        self.assertEqual(result["reasons"], ["relevant_files"])
        self.assert_no_history_queries()

    def test_compares_tree_entries_and_retains_known_compare_paths(self):
        same = blob("tools/same.py")
        self.responses[BASE_TREE]["tree"] = [
            same,
            blob("tools/also-listed.py"),
            blob("tools/content.py"),
            blob("tools/mode.py"),
            {"path": "tools/vendor", "type": "commit", "sha": "b" * 40, "mode": "160000"},
            {"path": "tools/folder", "type": "tree", "sha": "d" * 40, "mode": "040000"},
        ]
        self.responses[HEAD_TREE]["tree"] = [
            same,
            blob("tools/content.py", sha="c" * 40),
            blob("tools/mode.py", mode="100755"),
            blob("tools/added.py"),
            {"path": "tools/folder", "type": "tree", "sha": "e" * 40, "mode": "040000"},
        ]
        self.files[0] = {"filename": "tools/known.py"}
        self.files[1] = {"filename": "tools/also-listed.py"}

        result = self.result()

        self.assertEqual(
            result["relevant_files"],
            [
                "tools/known.py", "tools/also-listed.py", "tools/added.py",
                "tools/content.py", "tools/mode.py", "tools/vendor",
            ],
        )
        self.assertEqual(result["relevant_count"], 6)
        self.assert_no_history_queries()

    def test_recovers_deletion_when_both_recursive_trees_are_cut_off(self):
        base_tools, head_tools = f"{TREES}/{'3' * 40}", f"{TREES}/{'4' * 40}"
        base_root, head_root = f"{TREES}/{BASE}", f"{TREES}/{HEAD}"
        retained = blob("keep.py")
        self.source["watch"]["paths"] = [
            "tools/install.py", "tools/keep.py", "tools/added.py", "tools/known.py",
        ]
        self.files[0] = {"filename": "tools/known.py"}
        self.responses.update({
            BASE_TREE: {"truncated": True, "tree": []},
            HEAD_TREE: {"truncated": True, "tree": [blob("tools/install.py")]},
            base_root: {"truncated": False, "tree": [
                directory("tools", "3" * 40), directory("tools2", "5" * 40),
            ]},
            head_root: {"truncated": False, "tree": [directory("tools", "4" * 40)]},
            base_tools: {"truncated": False, "tree": [blob("install.py"), retained]},
            head_tools: {"truncated": False, "tree": [retained, blob("added.py")]},
        })

        result = self.result()

        self.assertEqual(
            result["relevant_files"], ["tools/known.py", "tools/added.py", "tools/install.py"],
        )
        self.assertEqual(result["reasons"], ["relevant_files"])
        self.assertEqual(result["status"], "changed")
        self.assertTrue(result["truncated"])
        self.assert_tree_requests(BASE_TREE, base_root, base_tools, HEAD_TREE, head_root, head_tools)

    def test_one_sided_walk_keeps_glob_and_gitlink_semantics(self):
        base_root, docs, shared = f"{TREES}/{BASE}", f"{TREES}/{'3' * 40}", f"{TREES}/{'4' * 40}"
        self.source["watch"]["paths"] = ["docs/*watch?.md", "docs/vendor"]
        self.responses.update({
            BASE_TREE: {"truncated": True, "tree": []},
            HEAD_TREE: {"truncated": False, "tree": [blob("docs/one/watch1.md")]},
            base_root: {"truncated": False, "tree": [
                directory("docs", "3" * 40), directory("docs2", "5" * 40),
            ]},
            docs: {"truncated": False, "tree": [
                directory("one", "4" * 40), directory("two", "4" * 40),
                {"path": "vendor", "type": "commit", "sha": "6" * 40, "mode": "160000"},
            ]},
            shared: {"truncated": False, "tree": [blob("watch1.md"), blob("ignored.txt")]},
        })

        result = self.result()

        self.assertEqual(result["relevant_files"], ["docs/two/watch1.md", "docs/vendor"])
        self.assertEqual(result["reasons"], ["relevant_files"])
        self.assert_tree_requests(BASE_TREE, base_root, docs, shared, shared, HEAD_TREE)

    def test_walk_descends_past_each_glob_metacharacter(self):
        self.responses.update({
            BASE_TREE: {"truncated": True, "tree": []},
            f"{TREES}/{BASE}": {"truncated": False, "tree": [directory("tools", "3" * 40)]},
            f"{TREES}/{'3' * 40}": {"truncated": False, "tree": [blob("old.py")]},
        })
        for pattern in ("tool*/old.py", "tool?/old.py", "tool[s]/old.py"):
            with self.subTest(pattern=pattern):
                self.source["watch"]["paths"] = [pattern]
                result = self.result()
                self.assertEqual(result["relevant_files"], ["tools/old.py"])
                self.assertEqual(result["reasons"], ["relevant_files"])

    def test_incomplete_tree_does_not_infer_absence(self):
        cases = [
            (False, True, ["tools/known.py"], ["truncated", "relevant_files"]),
            (True, False, [], ["truncated"]),
        ]
        self.responses[BASE_TREE]["tree"] = [blob("tools/old.py")]
        self.responses[HEAD_TREE]["tree"] = [blob("tools/new.py")]
        for sha in (BASE, HEAD):
            self.responses[f"{TREES}/{sha}"] = {"truncated": True, "tree": []}
        for base_truncated, head_truncated, known, reasons in cases:
            with self.subTest(base_truncated=base_truncated, head_truncated=head_truncated):
                self.responses[BASE_TREE]["truncated"] = base_truncated
                self.responses[HEAD_TREE]["truncated"] = head_truncated
                self.files[0] = {"filename": known[0] if known else "unwatched/0.txt"}

                result = self.result()

                self.assertEqual(result["relevant_files"], known)
                self.assertEqual(result["reasons"], reasons)
                self.assertEqual(result["status"], "changed")
                self.assertTrue(result["truncated"])
                self.assert_no_history_queries()

    def test_required_child_cutoff_keeps_only_known_compare_paths(self):
        head_root, head_tools = f"{TREES}/{HEAD}", f"{TREES}/{'3' * 40}"
        self.files[0] = {"filename": "tools/known.py"}
        self.responses[BASE_TREE]["tree"] = [blob("tools/install.py")]
        self.responses.update({
            HEAD_TREE: {"truncated": True, "tree": []},
            head_root: {"truncated": False, "tree": [directory("tools", "3" * 40)]},
            head_tools: {"truncated": True, "tree": []},
        })

        result = self.result()

        self.assertEqual(result["status"], "changed")
        self.assertEqual(result["relevant_files"], ["tools/known.py"])
        self.assertEqual(result["reasons"], ["truncated", "relevant_files"])
        self.assert_tree_requests(BASE_TREE, HEAD_TREE, head_root, head_tools)

    def test_walk_completes_at_budget_and_stops_when_another_request_is_needed(self):
        self.files[0] = {"filename": "tools/known.py"}
        self.source["watch"]["paths"] = ["*.py"]
        expected_child_urls = []
        for commit, start, leaves in ((BASE, 100, [blob("install.py")]), (HEAD, 200, [])):
            children = []
            for number in range(start, start + 59):
                sha = f"{number:040x}"
                children.append(directory(f"child-{number}", sha))
                self.responses[f"{TREES}/{sha}"] = {"truncated": False, "tree": []}
                expected_child_urls.append(f"{TREES}/{sha}")
            self.responses[f"{TREES}/{commit}?recursive=1"]["truncated"] = True
            self.responses[f"{TREES}/{commit}"] = {"truncated": False, "tree": children + leaves}

        result = self.result()

        self.assertEqual(result["status"], "changed")
        self.assertEqual(result["relevant_files"], ["tools/known.py", "install.py"])
        self.assertEqual(result["reasons"], ["relevant_files"])
        self.assert_tree_requests(
            BASE_TREE, HEAD_TREE, f"{TREES}/{BASE}", f"{TREES}/{HEAD}",
            *expected_child_urls,
        )

        extra = "9" * 40
        self.responses[f"{TREES}/{HEAD}"]["tree"].append(directory("extra", extra))
        self.responses[f"{TREES}/{extra}"] = {"truncated": False, "tree": []}
        self.api.get.reset_mock()

        result = self.result()

        self.assertEqual(result["status"], "changed")
        self.assertEqual(result["relevant_files"], ["tools/known.py"])
        self.assertEqual(result["reasons"], ["truncated", "relevant_files"])
        head_tree_urls = {f"{TREES}/{HEAD}", f"{TREES}/{extra}"}
        head_tree_urls.update(f"{TREES}/{number:040x}" for number in range(200, 259))
        head_requests = [call.args[0] for call in self.api.get.call_args_list if call.args[0] in head_tree_urls]
        self.assertIn(f"{TREES}/{HEAD}", head_requests)
        self.assertLessEqual(len(head_requests), 60)

    def test_failed_or_malformed_nonrecursive_tree_is_error(self):
        base_root, base_tools = f"{TREES}/{BASE}", f"{TREES}/{'3' * 40}"
        self.responses[BASE_TREE] = {"truncated": True, "tree": []}
        self.responses[base_tools] = ApiError(503, "子ツリーを取得できない")
        entry_cases = [(blob(name), "パス", []) for name in ("", ".", "..", "not/relative")] + [
            (directory("tools", "invalid"), "SHA", []),
            (directory("tools", "3" * 40), "子ツリーを取得できない", [base_tools]),
        ]
        cases = [
            ({"truncated": False, "tree": [entry]}, error, children)
            for entry, error, children in entry_cases
        ] + [
            (ApiError(503, "ルートツリーを取得できない"), "ルートツリーを取得できない", []),
            ({"truncated": "true", "tree": []}, "応答形式", []),
            ({"truncated": False, "tree": {}}, "応答形式", []),
        ]
        for response, error, children in cases:
            with self.subTest(response=response):
                self.api.get.reset_mock()
                self.responses[base_root] = response
                result = self.result()
                self.assertEqual(result["status"], "error")
                self.assertIn(error, result["error"])
                self.assertNotIn("relevant_files", result)
                self.assert_tree_requests(BASE_TREE, base_root, *children)

    def test_failed_or_malformed_tree_is_error(self):
        valid = {"truncated": False, "tree": []}
        cases = [
            ApiError(503, "取得に失敗した"),
            {"truncated": False},
            {"tree": []},
            {"truncated": "false", "tree": []},
            {"truncated": False, "tree": {}},
            [],
        ]
        path_blob = blob("tools/file")
        for missing in path_blob:
            incomplete = {key: value for key, value in path_blob.items() if key != missing}
            cases.append({"truncated": False, "tree": [incomplete]})
        for url in (BASE_TREE, HEAD_TREE):
            for response in cases:
                with self.subTest(url=url, response=response):
                    self.responses.update({BASE_TREE: valid, HEAD_TREE: valid, url: response})
                    result = self.result()
                    self.assertEqual(result["status"], "error")
                    self.assertNotIn("relevant_files", result)

    def test_complete_trees_without_watched_changes_report_unchanged(self):
        for url in (BASE_TREE, HEAD_TREE):
            self.responses[url]["tree"] = [blob("tools/same.py")]

        result = self.result()

        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(result["relevant_files"], [])
        self.assertEqual(result["reasons"], [])
        self.assertTrue(result["truncated"])
        self.assert_no_history_queries()

    def test_short_compare_uses_its_file_list_without_requesting_trees(self):
        self.files[:] = [{"filename": "other/install.py", "previous_filename": "tools/install.py"}]
        del self.responses[BASE_TREE], self.responses[HEAD_TREE]

        result = self.result()

        self.assertEqual(result["relevant_files"], ["other/install.py"])
        self.assertNotIn("truncated", result)
