"""打ち切られた比較から監視対象の変更を検知する。外部通信は使わない。"""

import os
import sys
import unittest
from pathlib import Path
from subprocess import CalledProcessError, CompletedProcess, TimeoutExpired, run as run_git
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from helpers import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import upstream_watch  # noqa: E402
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
        self.git = self.enterContext(patch("upstream_watch.subprocess.run", side_effect=FileNotFoundError("git")))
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
                self.assertEqual(result["warnings"], ["Git でも監視パスの照合を完了できなかった"])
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
        self.git.assert_not_called()

        extra = "9" * 40
        self.responses[f"{TREES}/{HEAD}"]["tree"].append(directory("extra", extra))
        self.responses[f"{TREES}/{extra}"] = {"truncated": False, "tree": []}
        self.api.get.reset_mock()

        result = self.result()

        self.assertEqual(result["status"], "changed")
        self.assertEqual(result["relevant_files"], ["tools/known.py"])
        self.assertEqual(result["reasons"], ["truncated", "relevant_files"])
        self.assertEqual(result["warnings"], ["Git でも監視パスの照合を完了できなかった"])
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
                self.git.assert_not_called()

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
                    self.git.assert_not_called()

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
        self.git.assert_not_called()

    def make_git_history(self):
        origin = Path(self.enterContext(TemporaryDirectory())).resolve()
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

        def git(*args):
            return run_git(
                ["git", "-C", str(origin), "-c", f"core.hooksPath={os.devnull}",
                 "-c", "commit.gpgsign=false", "-c", "user.name=Test",
                 "-c", "user.email=test@example.invalid", *args],
                env=env, check=True, capture_output=True, timeout=30,
            ).stdout

        git("init", "--quiet", "--template=", "--object-format=sha1")
        git("config", "uploadpack.allowFilter", "true")
        git("config", "uploadpack.allowReachableSHA1InWant", "true")
        (origin / "tools").mkdir()
        (origin / "tools/install.py").write_text("old\n", encoding="utf-8")
        (origin / "tools/move.py").write_text("moved outside tools\n", encoding="utf-8")
        (origin / "tools/日本語 名.py").write_text("keep this content\n", encoding="utf-8")
        (origin / "unwatched.txt").write_text("removed\n", encoding="utf-8")
        git("add", ".")
        git("update-index", "--chmod=-x", "tools/日本語 名.py")
        git("commit", "--quiet", "-m", "base")
        base = git("rev-parse", "HEAD").decode().strip()
        git("rm", "--quiet", "tools/install.py", "unwatched.txt")
        git("mv", "tools/move.py", "moved.py")
        git("update-index", "--chmod=+x", "tools/日本語 名.py")
        (origin / "tools/known.py").write_text("known from compare\n", encoding="utf-8")
        git("add", "tools/known.py")
        for number in range(59):
            child = origin / "tools" / f"child-{number}"
            child.mkdir()
            (child / "unwatched.txt").write_text(f"{number}\n", encoding="utf-8")
        git("add", "tools/child-*")
        git("commit", "--quiet", "-m", "head")
        head = git("rev-parse", "HEAD").decode().strip()
        (origin / "tools/install.py").write_text("old\n", encoding="utf-8")
        git("add", "tools/install.py")
        git("commit", "--quiet", "-m", "later restoration")
        return origin, git, base, head

    def test_git_fallback_detects_deletion_after_cutoff_or_budget(self):
        origin, git, base, head = self.make_git_history()
        actual_tip = git("rev-parse", "HEAD")
        actual_refs = git("show-ref")
        actual_config = (origin / ".git/config").read_bytes()
        actual_packs = sorted((origin / ".git/objects/pack").iterdir())
        head_root = f"{TREES}/{head}"
        tools_sha = git("rev-parse", f"{head}:tools").decode().strip()
        children = []
        for line in git("ls-tree", f"{head}:tools").decode().splitlines():
            fields, name = line.split("\t")
            if name.startswith("child-"):
                sha = fields.split()[2]
                children.append(directory(name, sha))
                self.responses[f"{TREES}/{sha}"] = {"truncated": False, "tree": [blob("unwatched.txt")]}
        self.assertEqual(len({child["sha"] for child in children}), 59)
        self.source["reviewed"]["sha"] = base
        self.source["watch"]["paths"] = ["tools/*.py"]
        self.files[0] = {"filename": "tools/known.py"}
        self.responses.update({
            f"{REPO}/commits/main": {"sha": head, "commit": {"committer": {"date": DATE}}},
            f"{REPO}/compare/{base}...{head}": {"files": self.files, "ahead_by": 160},
            f"{TREES}/{base}?recursive=1": {"truncated": False, "tree": [blob("tools/install.py")]},
            f"{TREES}/{head}?recursive=1": {"truncated": True, "tree": []},
            head_root: {"truncated": False, "tree": [directory("tools", tools_sha)]},
        })

        def fetch_locally(command, **kwargs):
            self.assertTrue(kwargs["check"])
            self.assertGreater(kwargs["timeout"], 0)
            self.assertLessEqual(kwargs["timeout"], 120)
            self.assertNotIn("GIT_DIR", kwargs["env"])
            self.assertNotIn("GIT_ALLOW_PROTOCOL", kwargs["env"])
            if "init" in command:
                self.assertIn("--bare", command)
            if "diff-tree" in command:
                self.assertIn("-z", command)
                self.assertIn("--no-renames", command)
            if "fetch" in command:
                self.assertEqual(command[-4:], ["--", "https://github.com/example/upstream.git", base, head])
                self.assertIn("protocol.allow=never", command)
                self.assertIn("protocol.https.allow=always", command)
                self.assertIn("--depth=1", command)
                self.assertIn("--filter=blob:none", command)
                command = [*command[:-3], origin.as_uri(), base, head]
                kwargs["env"] = {**kwargs["env"], "GIT_ALLOW_PROTOCOL": "file"}
            return run_git(command, **kwargs)

        self.git.side_effect = fetch_locally
        for cutoff in (True, False):
            with self.subTest(cutoff=cutoff):
                self.git.reset_mock()
                self.api.get.reset_mock()
                self.responses[f"{TREES}/{tools_sha}"] = {"truncated": cutoff, "tree": [] if cutoff else children}
                with patch.dict(os.environ, GIT_DIR=str(origin / ".git"), GIT_ALLOW_PROTOCOL="file"):
                    result = self.result()

                self.assertEqual(
                    result["relevant_files"],
                    ["tools/known.py", "tools/install.py", "tools/move.py", "tools/日本語 名.py"],
                )
                self.assertEqual(result["warnings"], [])
                self.assertEqual(result["reasons"], ["relevant_files"])
                self.assertEqual(result["status"], "changed")
                self.assertTrue(result["truncated"])
                self.assertEqual(result["head"]["sha"], head)
                self.assertEqual(self.git.call_count, 3)
                self.assertFalse(Path(self.git.call_args.kwargs["cwd"]).exists())
                self.assert_tree_requests(
                    f"{TREES}/{base}?recursive=1", f"{TREES}/{head}?recursive=1",
                    head_root, f"{TREES}/{tools_sha}",
                    *(f"{TREES}/{child['sha']}" for child in ([] if cutoff else children[1:])),
                )

        self.assertEqual(git("rev-parse", "HEAD"), actual_tip)
        self.assertEqual(git("show-ref"), actual_refs)
        self.assertEqual((origin / ".git/config").read_bytes(), actual_config)
        self.assertEqual(sorted((origin / ".git/objects/pack").iterdir()), actual_packs)
        self.assertFalse((origin / ".git/FETCH_HEAD").exists())

    def prepare_incomplete_git_fallback(self):
        self.files[0] = {"filename": "tools/known.py"}
        self.responses[HEAD_TREE]["truncated"] = True
        self.responses[f"{TREES}/{HEAD}"] = {"truncated": True, "tree": []}

    def assert_git_fallback_incomplete(self):
        result = self.result()
        self.assertEqual(result["status"], "changed")
        self.assertEqual(result["relevant_files"], ["tools/known.py"])
        self.assertEqual(result["reasons"], ["truncated", "relevant_files"])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["warnings"], ["Git でも監視パスの照合を完了できなかった"])
        self.assertNotIn("private detail", str(result))

    def test_git_fallback_failure_discards_partial_output(self):
        self.prepare_incomplete_git_fallback()
        ok = CompletedProcess(["git"], 0, stdout=b"")
        cases = [
            [FileNotFoundError("private detail")],
            [ok, TimeoutExpired(["git"], 120, stderr=b"private detail")],
            [ok, CalledProcessError(128, ["git"], stderr=b"private detail")],
            [ok, ok, CalledProcessError(128, ["git"], output=b"tools/install.py\0")],
            [ok, ok, CompletedProcess(["git"], 0, stdout=b"tools/install.py\0tools/\xff.py\0")],
        ]
        for commands in cases:
            with self.subTest(commands=commands):
                self.git.reset_mock()
                self.git.side_effect = commands
                self.assert_git_fallback_incomplete()
                self.assertEqual(self.git.call_count, len(commands))
                self.assertFalse(Path(self.git.call_args.kwargs["cwd"]).exists())

    def test_git_fallback_cleanup_failure_discards_result(self):
        self.prepare_incomplete_git_fallback()
        temporary = self.enterContext(TemporaryDirectory())
        self.git.side_effect = [
            CompletedProcess(["git"], 0, stdout=b""),
            CompletedProcess(["git"], 0, stdout=b""),
            CompletedProcess(["git"], 0, stdout=b"tools/install.py\0"),
        ]
        context = Mock()
        context.__enter__ = Mock(return_value=temporary)
        context.__exit__ = Mock(side_effect=OSError("private detail"))
        with patch.object(upstream_watch, "TemporaryDirectory", return_value=context, create=True):
            self.assert_git_fallback_incomplete()
        self.assertEqual(self.git.call_count, 3)
        context.__exit__.assert_called_once()

    def test_git_fallback_rejects_bad_repo_and_commit_before_git(self):
        self.prepare_incomplete_git_fallback()
        responses = self.responses
        for repo, base, head in (
            ("example/..", BASE, HEAD), ("example/-invalid", BASE, HEAD),
            ("example/a?b", BASE, HEAD), ("example/upstream", BASE, "bad-sha"),
            ("example/upstream", "-invalid", HEAD),
        ):
            with self.subTest(repo=repo, base=base, head=head):
                self.source["repo"] = repo
                self.source["reviewed"]["sha"] = base
                self.responses = {
                    url.replace(REPO, f"repos/{repo}").replace(BASE, base).replace(HEAD, head): payload
                    for url, payload in responses.items()
                }
                self.responses[f"repos/{repo}/commits/main"] = {
                    "sha": head, "commit": {"committer": {"date": DATE}},
                }
                self.assert_git_fallback_incomplete()
                self.git.assert_not_called()

    def test_git_fallback_accepts_empty_diff(self):
        self.responses[BASE_TREE] = {"truncated": True, "tree": []}
        self.responses[f"{TREES}/{BASE}"] = {"truncated": True, "tree": []}
        self.git.side_effect = [CompletedProcess(["git"], 0, stdout=b"")] * 3

        result = self.result()

        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(result["relevant_files"], [])
        self.assertEqual(result["reasons"], [])
        self.assertEqual(result["warnings"], [])
        self.assertTrue(result["truncated"])

    def test_git_fallback_skipped_for_empty_patterns_or_gist(self):
        del self.source["watch"]["paths"]
        result = self.result()
        self.assertEqual(result["reasons"], ["truncated", "relevant_files"])
        self.assertEqual(result["warnings"], [])
        self.assert_tree_requests()

        self.source.update(kind="gist", gist="3" * 20)
        self.responses[f"gists/{self.source['gist']}"] = {"history": [{"version": HEAD}], "files": {"note.md": {}}}
        result = self.result()
        self.assertEqual(result["reasons"], ["gist_updated"])
        self.assertEqual(result["relevant_files"], ["note.md"])
        self.git.assert_not_called()
