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
BASE_TREE = f"{REPO}/git/trees/{BASE}?recursive=1"
HEAD_TREE = f"{REPO}/git/trees/{HEAD}?recursive=1"


def blob(path, sha="a" * 40, mode="100644"):
    return {"path": path, "type": "blob", "sha": sha, "mode": mode}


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

    def test_incomplete_tree_does_not_infer_absence(self):
        cases = [
            (False, True, ["tools/known.py"], ["truncated", "relevant_files"]),
            (True, False, [], ["truncated"]),
        ]
        self.responses[BASE_TREE]["tree"] = [blob("tools/old.py")]
        self.responses[HEAD_TREE]["tree"] = [blob("tools/new.py")]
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
