#!/usr/bin/env python3

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
TRACKER = REPO_ROOT / "session-summary" / "resolution-tracker.py"


class ResolutionTrackerPrepareTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.summary = self.root / "summary.md"
        self.state = self.root / "unresolved-items.json"
        self.manifest = self.root / "manifest.json"
        self.context = self.root / "context.txt"

    def write_summary(self, incomplete_lines: list[str]) -> None:
        body = "\n".join(incomplete_lines)
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            f"{body}\n",
            encoding="utf-8",
        )

    def run_prepare(
        self,
        prior_summary: Path | None = None,
        prepared_on: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command = [
            "python3",
            str(TRACKER),
            "prepare",
            "--summary",
            str(self.summary),
            "--state",
            str(self.state),
            "--manifest",
            str(self.manifest),
            "--context",
            str(self.context),
        ]
        if prior_summary is not None:
            command.extend(("--prior-summary", str(prior_summary)))
        if prepared_on is not None:
            command.extend(("--prepared-on", prepared_on))
        return subprocess.run(
            command,
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def read_manifest(self) -> dict:
        return json.loads(self.manifest.read_text(encoding="utf-8"))

    def test_prepare_imports_legacy_open_item_with_literal_identity(self) -> None:
        self.write_summary(["- [ ] bps 배열 길이 불일치 — gstApp — 중"])

        result = self.run_prepare()

        self.assertEqual(0, result.returncode, result.stderr)
        item = self.read_manifest()["items"][0]
        self.assertEqual("2026-05-09", item["opened_on"])
        self.assertEqual("unmapped:1", item["identity_repo_key"])
        self.assertEqual("unresolved-c0bf9d34ba97", item["id"])
        self.assertEqual("repo-unmapped", item["verification"])
        self.assertEqual([], item["candidates"])

    def test_prepare_is_deterministic_across_repeated_runs(self) -> None:
        self.write_summary(["- [ ] bps 배열 길이 불일치 — gstApp — 중"])
        first = self.run_prepare()
        self.assertEqual(0, first.returncode, first.stderr)
        first_manifest = self.manifest.read_bytes()
        first_context = self.context.read_bytes()

        second = self.run_prepare()

        self.assertEqual(0, second.returncode, second.stderr)
        self.assertEqual(first_manifest, self.manifest.read_bytes())
        self.assertEqual(first_context, self.context.read_bytes())

    def test_prepare_uses_explicit_run_date_and_rejects_invalid_date(self) -> None:
        self.write_summary(["- [ ] explicit date — unknown — 낮"])

        valid = self.run_prepare(prepared_on="2026-05-12")

        self.assertEqual(0, valid.returncode, valid.stderr)
        self.assertEqual("2026-05-12", self.read_manifest()["prepared_on"])
        manifest_before = self.manifest.read_bytes()
        context_before = self.context.read_bytes()

        invalid = self.run_prepare(prepared_on="2026-02-30")

        self.assertNotEqual(0, invalid.returncode)
        self.assertEqual(manifest_before, self.manifest.read_bytes())
        self.assertEqual(context_before, self.context.read_bytes())

    def test_prepare_distinguishes_identical_unmapped_occurrences(self) -> None:
        line = "- [ ] 동일한 미완료 — unknown — 낮"
        self.write_summary([line, line])

        result = self.run_prepare()

        self.assertEqual(0, result.returncode, result.stderr)
        items = self.read_manifest()["items"]
        self.assertEqual(["unmapped:1", "unmapped:2"], [i["identity_repo_key"] for i in items])
        self.assertEqual(2, len({i["id"] for i in items}))

    def test_prepare_preserves_valid_summary_marker(self) -> None:
        marker_id = "unresolved-123456789abc"
        self.write_summary(
            [
                "- [ ] marker 보존 — unknown — 높",
                f"<!-- unresolved-id:{marker_id} -->",
            ]
        )

        result = self.run_prepare()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(marker_id, self.read_manifest()["items"][0]["id"])

    def test_prepare_rejects_malformed_summary_marker(self) -> None:
        malformed = "unresolved-ABCDEFGHIJKL"
        self.write_summary(
            [
                "- [ ] marker 거부 — unknown — 높",
                f"<!-- unresolved-id:{malformed} -->",
            ]
        )

        result = self.run_prepare()

        self.assertEqual(0, result.returncode, result.stderr)
        item_id = self.read_manifest()["items"][0]["id"]
        self.assertNotEqual(malformed, item_id)
        self.assertRegex(item_id, r"^unresolved-[0-9a-f]{12}$")

    def test_prepare_recovers_marker_when_state_json_is_malformed(self) -> None:
        marker_id = "unresolved-222222222222"
        self.write_summary(
            [
                "- [ ] state 복구 — unknown — 중",
                f"<!-- unresolved-id:{marker_id} -->",
            ]
        )
        self.state.write_text("{broken", encoding="utf-8")

        result = self.run_prepare()

        self.assertEqual(0, result.returncode, result.stderr)
        item = self.read_manifest()["items"][0]
        self.assertEqual(marker_id, item["id"])
        self.assertEqual("repo-unmapped", item["verification"])

    def test_prepare_ignores_state_item_absent_from_summary(self) -> None:
        self.summary.write_text("# Claude 세션 요약\n", encoding="utf-8")
        self.state.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "items": [
                        {
                            "id": "unresolved-333333333333",
                            "text": "state only",
                            "project": "gstApp",
                            "priority": "중",
                            "opened_on": "2026-05-09",
                            "identity_repo_key": "unmapped:1",
                            "repo_path": None,
                            "baseline_head": None,
                            "status": "open",
                            "resolution": None,
                            "verification": "repo-unmapped",
                        }
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )

        result = self.run_prepare()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([], self.read_manifest()["items"])
        self.assertEqual(b"", self.context.read_bytes())

    def test_prepare_recovers_state_item_from_prior_summary_after_rotation(self) -> None:
        marker_id = "unresolved-333333333333"
        prior_summary = self.root / "archived-summary.md"
        prior_summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            "- [ ] state carryover — gstApp — 중\n"
            f"<!-- unresolved-id:{marker_id} -->\n",
            encoding="utf-8",
        )
        self.summary.write_text("# Claude 세션 요약\n", encoding="utf-8")
        self.state.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "items": [
                        {
                            "id": marker_id,
                            "text": "state carryover",
                            "project": "gstApp",
                            "priority": "중",
                            "opened_on": "2026-05-09",
                            "identity_repo_key": "unmapped:1",
                            "repo_path": None,
                            "baseline_head": None,
                            "status": "open",
                            "resolution": None,
                            "verification": "repo-unmapped",
                        }
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )

        result = self.run_prepare(prior_summary)

        self.assertEqual(0, result.returncode, result.stderr)
        items = self.read_manifest()["items"]
        self.assertEqual(1, len(items))
        self.assertEqual(marker_id, items[0]["id"])
        self.assertEqual("2026-05-09", items[0]["opened_on"])

    def test_prepare_coalesces_legacy_entry_with_later_marked_copy(self) -> None:
        marker_id = "unresolved-c0bf9d34ba97"
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{marker_id} -->\n",
            encoding="utf-8",
        )
        self.state.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "items": [
                        {
                            "id": marker_id,
                            "text": "bps 배열 길이 불일치",
                            "project": "gstApp",
                            "priority": "중",
                            "opened_on": "2026-05-09",
                            "identity_repo_key": "unmapped:1",
                            "repo_path": None,
                            "baseline_head": None,
                            "status": "open",
                            "resolution": None,
                            "verification": "repo-unmapped",
                        }
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )

        result = self.run_prepare()

        self.assertEqual(0, result.returncode, result.stderr)
        items = self.read_manifest()["items"]
        self.assertEqual(1, len(items))
        self.assertEqual(marker_id, items[0]["id"])
        self.assertEqual("2026-05-09", items[0]["opened_on"])

    def test_prepare_rejects_ambiguous_legacy_marker_history(self) -> None:
        first_marker = "unresolved-111111111111"
        second_marker = "unresolved-222222222222"
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            "- [ ] ambiguous carryover — unknown — 중\n\n"
            "## 2026-05-10 (2026-05-09 ~ 2026-05-10)\n\n"
            "### 미완료 항목\n"
            "- [ ] ambiguous carryover — unknown — 중\n"
            f"<!-- unresolved-id:{first_marker} -->\n\n"
            "## 2026-05-11 (2026-05-10 ~ 2026-05-11)\n\n"
            "### 미완료 항목\n"
            "- [ ] ambiguous carryover — unknown — 중\n"
            f"<!-- unresolved-id:{second_marker} -->\n",
            encoding="utf-8",
        )
        self.manifest.write_text("manifest sentinel\n", encoding="utf-8")
        self.context.write_text("context sentinel\n", encoding="utf-8")

        result = self.run_prepare()

        self.assertNotEqual(0, result.returncode)
        self.assertIn("ambiguous legacy summary match", result.stderr)
        self.assertEqual("manifest sentinel\n", self.manifest.read_text(encoding="utf-8"))
        self.assertEqual("context sentinel\n", self.context.read_text(encoding="utf-8"))

    def test_legacy_open_line_does_not_trust_resolved_state(self) -> None:
        marker_id = "unresolved-c0bf9d34ba97"
        self.write_summary(["- [ ] bps 배열 길이 불일치 — gstApp — 중"])
        self.state.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "items": [
                        {
                            "id": marker_id,
                            "text": "bps 배열 길이 불일치",
                            "project": "gstApp",
                            "priority": "중",
                            "opened_on": "2026-05-09",
                            "identity_repo_key": "unmapped:1",
                            "repo_path": None,
                            "baseline_head": None,
                            "status": "resolved",
                            "resolution": {
                                "commit": "f" * 40,
                                "resolved_on": "2026-05-10",
                            },
                            "verification": "repo-unmapped",
                        }
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )

        result = self.run_prepare()

        self.assertEqual(0, result.returncode, result.stderr)
        item = self.read_manifest()["items"][0]
        self.assertEqual("open", item["status"])
        self.assertIsNone(item["resolution"])

    def test_marked_open_line_does_not_trust_resolved_state(self) -> None:
        marker_id = "unresolved-444444444444"
        self.write_summary(
            [
                "- [ ] marked open state — unknown — 중",
                f"<!-- unresolved-id:{marker_id} -->",
            ]
        )
        self.state.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "items": [
                        {
                            "id": marker_id,
                            "text": "marked open state",
                            "project": "unknown",
                            "priority": "중",
                            "opened_on": "2026-05-09",
                            "identity_repo_key": "unmapped:1",
                            "repo_path": None,
                            "baseline_head": None,
                            "status": "resolved",
                            "resolution": {
                                "commit": "f" * 40,
                                "resolved_on": "2026-05-10",
                            },
                            "verification": "repo-unmapped",
                        }
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        carryover = self.root / "carryover.md"

        carryover_result = subprocess.run(
            [
                "python3",
                str(TRACKER),
                "carryover",
                "--summary",
                str(self.summary),
                "--state",
                str(self.state),
                "--output",
                str(carryover),
            ],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        prepare_result = self.run_prepare()

        self.assertEqual(0, carryover_result.returncode, carryover_result.stderr)
        self.assertIn(marker_id, carryover.read_text(encoding="utf-8"))
        self.assertEqual(0, prepare_result.returncode, prepare_result.stderr)
        item = self.read_manifest()["items"][0]
        self.assertEqual(marker_id, item["id"])
        self.assertEqual("open", item["status"])
        self.assertIsNone(item["resolution"])

    def test_prepare_accepts_exactly_one_hundred_open_items(self) -> None:
        self.write_summary(
            [f"- [ ] open item {index:03d} — unknown — 낮" for index in range(100)]
        )

        result = self.run_prepare()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(100, len(self.read_manifest()["items"]))
        self.assertTrue(self.context.read_text(encoding="utf-8").startswith("ITEM unresolved-"))

    def test_prepare_rejects_one_hundred_and_one_without_overwriting_outputs(self) -> None:
        self.write_summary(
            [f"- [ ] open item {index:03d} — unknown — 낮" for index in range(101)]
        )
        self.manifest.write_text("manifest sentinel\n", encoding="utf-8")
        self.context.write_text("context sentinel\n", encoding="utf-8")

        result = self.run_prepare()

        self.assertNotEqual(0, result.returncode)
        self.assertIn("open item limit exceeded", result.stderr)
        self.assertEqual("manifest sentinel\n", self.manifest.read_text(encoding="utf-8"))
        self.assertEqual("context sentinel\n", self.context.read_text(encoding="utf-8"))

    def test_carryover_caps_published_resolutions_before_open_limit(self) -> None:
        item_count = 301
        markers = [f"unresolved-{index:012x}" for index in range(item_count)]
        commits = [f"{index + 1:040x}" for index in range(item_count)]
        open_lines = []
        resolved_lines = []
        for index, (marker, commit) in enumerate(zip(markers, commits)):
            open_lines.extend(
                (
                    f"- [ ] resolved item {index:03d} — unknown — 낮",
                    f"<!-- unresolved-id:{marker} -->",
                )
            )
            resolved_lines.extend(
                (
                    f"- [x] resolved item {index:03d} — unknown "
                    f"[resolved by {commit[:7]}]",
                    f"<!-- unresolved-id:{marker} -->",
                )
            )
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-01 (주간 이월)\n\n"
            "### 미완료 항목\n"
            + "\n".join(open_lines)
            + "\n\n## 2026-05-10 (주간 이월)\n\n"
            "### 미완료 항목\n"
            + "\n".join(resolved_lines)
            + "\n",
            encoding="utf-8",
        )
        retained_items = []
        for index in range(item_count - 200, item_count):
            retained_items.append(
                {
                    "id": markers[index],
                    "text": f"resolved item {index:03d}",
                    "project": "unknown",
                    "priority": "낮",
                    "opened_on": "2026-05-01",
                    "identity_repo_key": f"unmapped:{index + 1}",
                    "repo_path": None,
                    "baseline_head": None,
                    "status": "resolved",
                    "resolution": {
                        "commit": commits[index],
                        "resolved_on": "2026-05-10",
                    },
                    "verification": "repo-unmapped",
                }
            )
        self.state.write_text(
            json.dumps(
                {"schema": 1, "items": retained_items}, ensure_ascii=False
            )
            + "\n",
            encoding="utf-8",
        )
        carryover = self.root / "carryover.md"

        result = subprocess.run(
            [
                "python3",
                str(TRACKER),
                "carryover",
                "--summary",
                str(self.summary),
                "--state",
                str(self.state),
                "--output",
                str(carryover),
            ],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(0, result.returncode, result.stderr)
        carried_text = carryover.read_text(encoding="utf-8")
        self.assertEqual(200, carried_text.count("[resolved by "))
        self.assertNotIn(markers[0], carried_text)
        self.assertIn(markers[-1], carried_text)

    def test_carryover_still_rejects_one_hundred_and_one_open_items(self) -> None:
        self.write_summary(
            [f"- [ ] open item {index:03d} — unknown — 낮" for index in range(101)]
        )
        carryover = self.root / "carryover.md"
        carryover.write_text("carryover sentinel\n", encoding="utf-8")

        result = subprocess.run(
            [
                "python3",
                str(TRACKER),
                "carryover",
                "--summary",
                str(self.summary),
                "--state",
                str(self.state),
                "--output",
                str(carryover),
            ],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("open item limit exceeded", result.stderr)
        self.assertEqual("carryover sentinel\n", carryover.read_text(encoding="utf-8"))

    def test_prepare_outputs_are_private(self) -> None:
        self.write_summary(["- [ ] private artifacts — unknown — 낮"])

        result = self.run_prepare()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(0o600, self.manifest.stat().st_mode & 0o777)
        self.assertEqual(0o600, self.context.stat().st_mode & 0o777)


class TrackerGitFixture:
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.summary = self.root / "summary.md"
        self.state = self.root / "unresolved-items.json"
        self.manifest = self.root / "manifest.json"
        self.context = self.root / "context.txt"

    def git(
        self,
        repo: Path,
        *args: str,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            text=True,
            capture_output=True,
            check=False,
            env=env,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        return result

    def init_repo(self, repo: Path) -> Path:
        repo.mkdir(parents=True)
        self.git(repo, "init", "-q")
        self.git(repo, "config", "user.name", "Resolution Test")
        self.git(repo, "config", "user.email", "resolution@example.test")
        return repo

    def create_repo(self, name: str = "gstApp") -> Path:
        return self.init_repo(self.root / name)

    def commit(
        self,
        repo: Path,
        message: str,
        content: str,
        when: str,
        relative_path: str = "src/config.c",
    ) -> str:
        target = repo / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self.git(repo, "add", relative_path)
        commit_env = {
            **os.environ,
            "GIT_AUTHOR_DATE": when,
            "GIT_COMMITTER_DATE": when,
        }
        self.git(repo, "commit", "-q", "-m", message, env=commit_env)
        return self.git(repo, "rev-parse", "HEAD").stdout.strip()

    def write_open_summary(self, text: str = "bps 배열 길이 불일치") -> None:
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            f"- [ ] {text} — gstApp — 중\n",
            encoding="utf-8",
        )

    def write_marked_summary(self, marker_id: str) -> None:
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{marker_id} -->\n",
            encoding="utf-8",
        )

    def write_state(self, marker_id: str, repo: Path, baseline: str) -> None:
        payload = {
            "schema": 1,
            "items": [
                {
                    "id": marker_id,
                    "text": "bps 배열 길이 불일치",
                    "project": "gstApp",
                    "priority": "중",
                    "opened_on": "2026-05-09",
                    "identity_repo_key": str(repo.resolve()),
                    "repo_path": str(repo.resolve()),
                    "baseline_head": baseline,
                    "status": "open",
                    "resolution": None,
                    "verification": "ready",
                }
            ],
        }
        self.state.write_text(
            json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    def run_prepare(
        self, *repos: Path, prepared_on: str = "2026-05-12", options: tuple[str, ...] = ()
    ) -> subprocess.CompletedProcess[str]:
        command = [
            "python3",
            str(TRACKER),
            "prepare",
            "--summary",
            str(self.summary),
            "--prepared-on",
            prepared_on,
            "--state",
            str(self.state),
            "--manifest",
            str(self.manifest),
            "--context",
            str(self.context),
            *options,
        ]
        for repo in repos:
            command.extend(("--repo", str(repo)))
        return subprocess.run(
            command,
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def write_manifest_items_as_state(self) -> None:
        state_fields = {
            "id",
            "text",
            "project",
            "priority",
            "opened_on",
            "identity_repo_key",
            "repo_path",
            "baseline_head",
            "status",
            "resolution",
            "verification",
        }
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload = {
            "schema": 1,
            "items": [
                {key: value for key, value in item.items() if key in state_fields}
                for item in manifest["items"]
            ],
        }
        self.state.write_text(json.dumps(payload) + "\n", encoding="utf-8")


class ResolutionTrackerGitTests(TrackerGitFixture, unittest.TestCase):
    def test_generic_subject_with_matching_patch_is_candidate(self) -> None:
        repo = self.create_repo()
        baseline = self.commit(
            repo,
            "feat: initial camera config",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        fix = self.commit(
            repo,
            "chore: build directory cleanup",
            "void configure(void) { arg.cam[i].bps = json_array_length(node); }\n",
            "2026-05-11T12:00:00+0900",
        )
        self.write_open_summary()

        result = self.run_prepare(repo)

        self.assertEqual(0, result.returncode, result.stderr)
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        item = manifest["items"][0]
        self.assertEqual(str(repo.resolve()), item["repo_path"])
        self.assertEqual(baseline, item["baseline_head"])
        self.assertEqual("ready", item["verification"])
        self.assertEqual([fix], [candidate["commit"] for candidate in item["candidates"]])
        candidate = item["candidates"][0]
        self.assertEqual(fix[:7], candidate["short"])
        self.assertEqual("chore: build directory cleanup", candidate["subject"])
        self.assertEqual(["bps"], candidate["matched_tokens"])
        self.assertEqual("src/config.c", candidate["path"])
        self.assertIn("arg.cam[i].bps", candidate["excerpt"])

    def test_relevant_subject_without_patch_token_is_not_candidate(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: initial camera config",
            "void configure(void) { arg.cam[i].bps = 4096; }\n"
            "void unrelated(void) { retries = 1; }\n",
            "2026-05-09T12:00:00+0900",
        )
        self.commit(
            repo,
            "fix: resolve bps array length",
            "void configure(void) { arg.cam[i].bps = 4096; }\n"
            "void unrelated(void) { retries = 3; }\n",
            "2026-05-11T12:00:00+0900",
        )
        self.write_open_summary()

        result = self.run_prepare(repo)

        self.assertEqual(0, result.returncode, result.stderr)
        item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.assertEqual([], item["candidates"])
        self.assertEqual("ready", item["verification"])

    def test_project_name_is_not_patch_evidence(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: initial camera config",
            "void configure(void) { arg.cam[i].bps = 4096; }\n"
            "// old product documentation\n",
            "2026-05-09T12:00:00+0900",
        )
        self.commit(
            repo,
            "docs: rename product comment",
            "void configure(void) { arg.cam[i].bps = 4096; }\n"
            "// gstApp project documentation changed\n",
            "2026-05-11T12:00:00+0900",
        )
        self.write_open_summary("gstApp bps 추적")

        result = self.run_prepare(repo)

        self.assertEqual(0, result.returncode, result.stderr)
        item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.assertEqual([], item["candidates"])

    def test_same_basename_repositories_remain_ambiguous(self) -> None:
        first = self.init_repo(self.root / "first" / "gstApp")
        second = self.init_repo(self.root / "second" / "gstApp")
        for repo in (first, second):
            self.commit(
                repo,
                "feat: baseline",
                "void configure(void) { arg.cam[i].bps = 4096; }\n",
                "2026-05-09T12:00:00+0900",
            )
        self.write_open_summary()

        result = self.run_prepare(first, second)

        self.assertEqual(0, result.returncode, result.stderr)
        item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.assertIsNone(item["repo_path"])
        self.assertIsNone(item["baseline_head"])
        self.assertEqual("repo-ambiguous", item["verification"])
        self.assertEqual([], item["candidates"])

    def test_legacy_unmapped_identity_survives_later_repository_mapping(self) -> None:
        repo = self.create_repo()
        baseline = self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        marker_id = "unresolved-c0bf9d34ba97"
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{marker_id} -->\n",
            encoding="utf-8",
        )
        self.state.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "items": [
                        {
                            "id": marker_id,
                            "text": "bps 배열 길이 불일치",
                            "project": "gstApp",
                            "priority": "중",
                            "opened_on": "2026-05-09",
                            "identity_repo_key": "unmapped:1",
                            "repo_path": None,
                            "baseline_head": None,
                            "status": "open",
                            "resolution": None,
                            "verification": "repo-unmapped",
                        }
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )

        result = self.run_prepare(repo)

        self.assertEqual(0, result.returncode, result.stderr)
        items = json.loads(self.manifest.read_text(encoding="utf-8"))["items"]
        self.assertEqual(1, len(items))
        self.assertEqual(marker_id, items[0]["id"])
        self.assertEqual("unmapped:1", items[0]["identity_repo_key"])
        self.assertEqual(str(repo.resolve()), items[0]["repo_path"])
        self.assertEqual(baseline, items[0]["baseline_head"])

    def test_legacy_and_marked_history_coalesce_without_valid_state(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        marker_id = "unresolved-c0bf9d34ba97"
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{marker_id} -->\n\n"
            "## 2026-05-13 (2026-05-12 ~ 2026-05-13)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{marker_id} -->\n",
            encoding="utf-8",
        )

        for state_contents in (None, "{broken"):
            with self.subTest(state=state_contents):
                if state_contents is None:
                    self.state.unlink(missing_ok=True)
                else:
                    self.state.write_text(state_contents, encoding="utf-8")

                result = self.run_prepare(repo)

                self.assertEqual(0, result.returncode, result.stderr)
                items = json.loads(self.manifest.read_text(encoding="utf-8"))["items"]
                self.assertEqual(1, len(items))
                self.assertEqual(marker_id, items[0]["id"])
                self.assertEqual("2026-05-09", items[0]["opened_on"])
                self.assertEqual(str(repo.resolve()), items[0]["repo_path"])

                self.write_manifest_items_as_state()
                repeated = self.run_prepare(repo)

                self.assertEqual(0, repeated.returncode, repeated.stderr)
                repeated_items = json.loads(
                    self.manifest.read_text(encoding="utf-8")
                )["items"]
                self.assertEqual(1, len(repeated_items))
                self.assertEqual(marker_id, repeated_items[0]["id"])
                self.assertEqual("2026-05-09", repeated_items[0]["opened_on"])

    def test_valid_marked_state_prevents_unrelated_legacy_date_override(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-01T12:00:00+0900",
        )
        pre_open_fix = self.commit(
            repo,
            "fix: earlier identical work",
            "void configure(void) { arg.cam[i].bps = json_array_length(node); }\n",
            "2026-05-05T12:00:00+0900",
        )
        identity = "\0".join(
            (
                "2026-05-10",
                "gstApp",
                "bps 배열 길이 불일치",
                str(repo.resolve()),
            )
        ).encode("utf-8")
        marker_id = f"unresolved-{hashlib.sha256(identity).hexdigest()[:12]}"
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-01 (2026-04-30 ~ 2026-05-01)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n\n"
            "## 2026-05-10 (2026-05-09 ~ 2026-05-10)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{marker_id} -->\n",
            encoding="utf-8",
        )
        self.write_state(marker_id, repo, pre_open_fix)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        state["items"][0]["opened_on"] = "2026-05-10"
        self.state.write_text(json.dumps(state) + "\n", encoding="utf-8")

        result = self.run_prepare(repo)

        self.assertEqual(0, result.returncode, result.stderr)
        items = json.loads(self.manifest.read_text(encoding="utf-8"))["items"]
        self.assertEqual(2, len(items))
        marked = next(item for item in items if item["id"] == marker_id)
        self.assertEqual("2026-05-10", marked["opened_on"])
        self.assertEqual([], marked["candidates"])

    def test_legacy_open_coalesces_with_first_marked_resolution(self) -> None:
        repo = self.create_repo()
        baseline = self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        fix = self.commit(
            repo,
            "fix: resolve bps length",
            "void configure(void) { arg.cam[i].bps = json_array_length(node); }\n",
            "2026-05-11T12:00:00+0900",
        )
        marker_id = "unresolved-555555555555"
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            f"- [x] bps 배열 길이 불일치 — gstApp [resolved by {fix[:7]}]\n"
            f"<!-- unresolved-id:{marker_id} -->\n",
            encoding="utf-8",
        )

        for state_kind in ("missing", "malformed", "stale-open"):
            with self.subTest(state=state_kind):
                if state_kind == "missing":
                    self.state.unlink(missing_ok=True)
                elif state_kind == "malformed":
                    self.state.write_text("{broken", encoding="utf-8")
                else:
                    self.write_state(marker_id, repo, baseline)

                result = self.run_prepare(repo)

                self.assertEqual(0, result.returncode, result.stderr)
                items = json.loads(self.manifest.read_text(encoding="utf-8"))["items"]
                self.assertEqual(1, len(items))
                self.assertEqual(marker_id, items[0]["id"])
                self.assertEqual("2026-05-09", items[0]["opened_on"])
                self.assertEqual("resolved", items[0]["status"])
                self.assertEqual(fix, items[0]["resolution"]["commit"])

    def test_same_day_legacy_and_marked_occurrences_coalesce_without_state(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        first_marker = "unresolved-111111111111"
        second_marker = "unresolved-222222222222"
        line = "- [ ] repeated same-day item — gstApp — 중\n"
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            f"{line}{line}{line}"
            f"<!-- unresolved-id:{first_marker} -->\n"
            f"{line}"
            f"<!-- unresolved-id:{second_marker} -->\n",
            encoding="utf-8",
        )

        for state_contents in (None, "{broken"):
            with self.subTest(state=state_contents):
                if state_contents is None:
                    self.state.unlink(missing_ok=True)
                else:
                    self.state.write_text(state_contents, encoding="utf-8")

                result = self.run_prepare(repo)

                self.assertEqual(0, result.returncode, result.stderr)
                items = json.loads(self.manifest.read_text(encoding="utf-8"))["items"]
                self.assertEqual(2, len(items))
                self.assertEqual(
                    {first_marker, second_marker}, {item["id"] for item in items}
                )
                self.assertTrue(
                    all(item["opened_on"] == "2026-05-09" for item in items)
                )

                self.write_manifest_items_as_state()
                repeated = self.run_prepare(repo)

                self.assertEqual(0, repeated.returncode, repeated.stderr)
                repeated_items = json.loads(
                    self.manifest.read_text(encoding="utf-8")
                )["items"]
                self.assertEqual(2, len(repeated_items))
                self.assertEqual(
                    {first_marker, second_marker},
                    {item["id"] for item in repeated_items},
                )

    def test_state_cannot_move_opened_on_before_summary_evidence(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-01T12:00:00+0900",
        )
        pre_open_fix = self.commit(
            repo,
            "fix: pre-open bps change",
            "void configure(void) { arg.cam[i].bps = json_array_length(node); }\n",
            "2026-05-05T12:00:00+0900",
        )
        marker_id = "unresolved-777777777777"
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-10 (2026-05-09 ~ 2026-05-10)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{marker_id} -->\n",
            encoding="utf-8",
        )
        self.write_state(marker_id, repo, "0" * 40)
        state = json.loads(self.state.read_text(encoding="utf-8"))
        state["items"][0]["opened_on"] = "2026-05-01"
        self.state.write_text(
            json.dumps(state, ensure_ascii=False) + "\n", encoding="utf-8"
        )

        result = self.run_prepare(repo)

        self.assertEqual(0, result.returncode, result.stderr)
        item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.assertEqual("2026-05-10", item["opened_on"])
        self.assertEqual(pre_open_fix, item["baseline_head"])
        self.assertEqual([], item["candidates"])

    def test_nested_or_unlisted_repository_is_not_mapped(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        nested = repo / "src"
        self.write_open_summary()

        result = self.run_prepare(nested)

        self.assertEqual(0, result.returncode, result.stderr)
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        self.assertEqual([], manifest["repositories"])
        self.assertEqual("repo-unmapped", manifest["items"][0]["verification"])

    def test_invalid_baseline_is_history_diverged(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        marker_id = "unresolved-444444444444"
        self.write_marked_summary(marker_id)
        self.write_state(marker_id, repo, "f" * 40)

        result = self.run_prepare(repo)

        self.assertEqual(0, result.returncode, result.stderr)
        item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.assertEqual("history-diverged", item["verification"])
        self.assertEqual([], item["candidates"])

    def test_transient_repository_absence_is_revalidated_when_repo_returns(self) -> None:
        repo = self.create_repo()
        baseline = self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        fix = self.commit(
            repo,
            "fix: restore repository evidence",
            "void configure(void) { arg.cam[i].bps = json_array_length(node); }\n",
            "2026-05-11T12:00:00+0900",
        )
        marker_id = "unresolved-666666666666"
        self.write_marked_summary(marker_id)
        self.write_state(marker_id, repo, baseline)

        absent = self.run_prepare()

        self.assertEqual(0, absent.returncode, absent.stderr)
        absent_item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.assertEqual("git-unavailable", absent_item["verification"])
        self.write_manifest_items_as_state()

        returned = self.run_prepare(repo)

        self.assertEqual(0, returned.returncode, returned.stderr)
        returned_item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.assertEqual("ready", returned_item["verification"])
        self.assertEqual([fix], [candidate["commit"] for candidate in returned_item["candidates"]])

    def test_more_than_two_hundred_later_commits_discards_history(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        commit_env = {
            **os.environ,
            "GIT_AUTHOR_DATE": "2026-05-11T12:00:00+0900",
            "GIT_COMMITTER_DATE": "2026-05-11T12:00:00+0900",
        }
        for index in range(201):
            self.git(
                repo,
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                f"chore: unrelated {index:03d}",
                env=commit_env,
            )
        self.write_open_summary()

        result = self.run_prepare(repo)

        self.assertEqual(0, result.returncode, result.stderr)
        item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.assertEqual([], item["candidates"])
        self.assertEqual("git-unavailable", item["verification"])

    def test_oversized_patch_discards_partial_candidate(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        self.commit(
            repo,
            "chore: large generated config",
            "bps " + ("x" * (1024 * 1024 + 100)) + "\n",
            "2026-05-11T12:00:00+0900",
        )
        self.write_open_summary()

        result = self.run_prepare(repo)

        self.assertEqual(0, result.returncode, result.stderr)
        item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.assertEqual([], item["candidates"])
        self.assertEqual("git-unavailable", item["verification"])

    def test_item_context_over_four_kib_discards_candidate(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        self.commit(
            repo,
            "chore: verbose config line",
            "bps " + ("x" * 5000) + "\n",
            "2026-05-11T12:00:00+0900",
        )
        self.write_open_summary()

        result = self.run_prepare(repo)

        self.assertEqual(0, result.returncode, result.stderr)
        item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.assertEqual([], item["candidates"])
        self.assertEqual("git-unavailable", item["verification"])
        self.assertLessEqual(len(self.context.read_bytes()), 4096)


class ResolutionTrackerReconcileTests(TrackerGitFixture, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.generated = self.root / "generated.md"
        self.validated = self.root / "validated.md"
        self.next_state = self.root / "next-state.json"

    def run_reconcile(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "python3",
                str(TRACKER),
                "reconcile",
                "--generated",
                str(self.generated),
                "--manifest",
                str(self.manifest),
                "--validated",
                str(self.validated),
                "--next-state",
                str(self.next_state),
            ],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def prepare_supported_candidate(self) -> tuple[dict, str]:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: initial camera config",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        fix = self.commit(
            repo,
            "chore: build directory cleanup",
            "void configure(void) { arg.cam[i].bps = json_array_length(node); }\n",
            "2026-05-11T12:00:00+0900",
        )
        self.write_open_summary()
        prepared = self.run_prepare(repo)
        self.assertEqual(0, prepared.returncode, prepared.stderr)
        item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        return item, fix

    def test_authorized_candidate_resolves_once(self) -> None:
        item, fix = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 작업 내역\n"
            "- **gstApp**: 설정 검증 수정\n\n"
            "### 미완료 항목\n"
            f"- [x] bps 배열 길이 불일치 — gstApp [resolved by {fix[:7]}]\n"
            f"<!-- unresolved-id:{item['id']} -->\n\n"
            "### 기술 메모\n"
            "배열 길이는 실제 배열에서 파생한다.\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        validated = self.validated.read_text(encoding="utf-8")
        resolved_line = (
            f"- [x] bps 배열 길이 불일치 — gstApp [resolved by {fix[:7]}]"
        )
        self.assertEqual(1, validated.count(resolved_line))
        self.assertEqual(1, validated.count(f"<!-- unresolved-id:{item['id']} -->"))
        state = json.loads(self.next_state.read_text(encoding="utf-8"))
        self.assertEqual(1, len(state["items"]))
        resolved = state["items"][0]
        self.assertEqual("resolved", resolved["status"])
        self.assertEqual(
            {"commit": fix, "resolved_on": "2026-05-12"},
            resolved["resolution"],
        )
        self.assertNotIn("candidates", resolved)

    def test_exact_unresolved_item_stays_open_without_verification_warning(self) -> None:
        item, _ = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        validated = self.validated.read_text(encoding="utf-8")
        self.assertIn("- [ ] bps 배열 길이 불일치 — gstApp — 중\n", validated)
        self.assertNotIn("[검증 필요]", validated)
        state = json.loads(self.next_state.read_text(encoding="utf-8"))
        self.assertEqual("open", state["items"][0]["status"])

    def test_markerless_or_wrong_marker_open_copy_does_not_duplicate_prior(self) -> None:
        item, _ = self.prepare_supported_candidate()
        for marker in ("", "<!-- unresolved-id:unresolved-999999999999 -->\n"):
            with self.subTest(marker=bool(marker)):
                self.generated.write_text(
                    "---\n\n"
                    "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
                    "### 미완료 항목\n"
                    "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
                    f"{marker}",
                    encoding="utf-8",
                )

                result = self.run_reconcile()

                self.assertEqual(0, result.returncode, result.stderr)
                validated = self.validated.read_text(encoding="utf-8")
                self.assertEqual(1, validated.count("bps 배열 길이 불일치"))
                self.assertIn(f"<!-- unresolved-id:{item['id']} -->", validated)
                state = json.loads(self.next_state.read_text(encoding="utf-8"))
                self.assertEqual(1, len(state["items"]))
                self.assertEqual(item["id"], state["items"][0]["id"])

    def test_markerless_identical_item_is_new_when_prior_marker_is_present(self) -> None:
        item, _ = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        state = json.loads(self.next_state.read_text(encoding="utf-8"))
        self.assertEqual(2, len(state["items"]))
        self.assertEqual(2, len({record["id"] for record in state["items"]}))
        self.assertIn(item["id"], {record["id"] for record in state["items"]})
        self.assertEqual(
            2,
            self.validated.read_text(encoding="utf-8").count(
                "bps 배열 길이 불일치"
            ),
        )

    def test_explanation_after_items_is_dropped_and_reported(self) -> None:
        # Shape captured from haiku on 2026-12-24: one sentence after the last item.
        item, _ = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 작업 내역\n"
            "- **gstApp**: 설정 검증 수정\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n\n"
            "해결 처리 없음: 후보 커밋이 항목의 요구를 다루지 않아 `[ ]`를 유지했습니다.\n\n"
            "### 기술 메모\n"
            "배열 길이는 실제 배열에서 파생한다.\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 작업 내역\n"
            "- **gstApp**: 설정 검증 수정\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n\n"
            "_(형식에 맞지 않는 1줄 제외, see logs/summary.log)_\n\n"
            "### 기술 메모\n"
            "배열 길이는 실제 배열에서 파생한다.\n",
            self.validated.read_text(encoding="utf-8"),
        )
        self.assertIn("line 12", result.stderr)
        self.assertIn("해결 처리 없음: 후보 커밋이", result.stderr)

    def test_indented_items_are_kept_and_other_list_lines_are_dropped(self) -> None:
        item, _ = self.prepare_supported_candidate()
        long_note = "  - 근거 " + "가" * 400 + " 끝"
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "  - [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"  <!-- unresolved-id:{item['id']} -->\n"
            "  - [ ] 들여쓴 새 할 일 — gstApp — 높\n"
            "  - [ ] 필드가 없는 세부 항목\n"
            "* [ ] 별표로 쓴 할 일 — gstApp — 낮\n"
            f"{long_note}\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        state = json.loads(self.next_state.read_text(encoding="utf-8"))
        self.assertEqual(
            [
                ("bps 배열 길이 불일치", "중", "open"),
                ("들여쓴 새 할 일", "높", "open"),
            ],
            [
                (record["text"], record["priority"], record["status"])
                for record in state["items"]
            ],
        )
        self.assertEqual(item["id"], state["items"][0]["id"])
        validated = self.validated.read_text(encoding="utf-8")
        self.assertNotIn("[검증 필요]", validated)
        self.assertIn("_(형식에 맞지 않는 3줄 제외, see logs/summary.log)_", validated)
        self.assertIn(long_note, result.stderr)

    def test_text_between_item_and_marker_cannot_resolve_or_duplicate(self) -> None:
        item, fix = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            f"- [x] bps 배열 길이 불일치 — gstApp [resolved by {fix[:7]}]\n"
            "후보 커밋이 항목을 해결합니다.\n"
            f"<!-- unresolved-id:{item['id']} -->\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        state = json.loads(self.next_state.read_text(encoding="utf-8"))
        self.assertEqual(
            [(item["id"], "open")],
            [(record["id"], record["status"]) for record in state["items"]],
        )
        self.assertIn(
            "- [ ] bps 배열 길이 불일치 — gstApp — 중 [검증 필요]",
            self.validated.read_text(encoding="utf-8"),
        )

    def test_reworded_item_with_detached_marker_is_not_stored_twice(self) -> None:
        item, _ = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이가 서로 다름 — gstApp — 중\n"
            "후보 커밋을 찾지 못했습니다.\n"
            f"<!-- unresolved-id:{item['id']} -->\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        state = json.loads(self.next_state.read_text(encoding="utf-8"))
        self.assertEqual(
            [(item["id"], "bps 배열 길이 불일치", "open")],
            [
                (record["id"], record["text"], record["status"])
                for record in state["items"]
            ],
        )
        validated = self.validated.read_text(encoding="utf-8")
        self.assertIn(
            "- [ ] bps 배열 길이 불일치 — gstApp — 중 [검증 필요]", validated
        )
        self.assertNotIn("서로 다름", validated)
        self.assertRegex(result.stderr, r"dropped line 6 .*서로 다름")

    def test_new_item_before_a_dropped_list_line_and_its_marker_is_kept(self) -> None:
        # The marker belongs to the dropped list line, not to the new item.
        item, _ = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [ ] 새 할 일 — gstApp — 높\n"
            "* [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        state = json.loads(self.next_state.read_text(encoding="utf-8"))
        self.assertEqual(
            ["bps 배열 길이 불일치", "새 할 일"],
            [record["text"] for record in state["items"]],
        )

    def test_date_heading_inside_incomplete_section_is_rejected(self) -> None:
        item, _ = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 작업 내역\n"
            "- **gstApp**: 작업함\n",
            encoding="utf-8",
        )
        self.validated.write_text("validated sentinel\n", encoding="utf-8")
        self.next_state.write_text("state sentinel\n", encoding="utf-8")

        result = self.run_reconcile()

        self.assertNotEqual(0, result.returncode)
        self.assertIn("one daily date heading", result.stderr)
        self.assertEqual("validated sentinel\n", self.validated.read_text(encoding="utf-8"))
        self.assertEqual("state sentinel\n", self.next_state.read_text(encoding="utf-8"))

    def test_fence_around_the_whole_output_is_removed(self) -> None:
        item, _ = self.prepare_supported_candidate()
        day = (
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 결과물\n"
            "```text\n커밋 1건\n```\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n"
        )
        memo = "\n### 기술 메모\n배열 길이는 실제 배열에서 파생한다.\n"
        cases = {
            "section last": ("```markdown\n" + day + "```\n", day),
            "section not last": ("```\n" + day + memo + "```\n", day + memo),
            "text around": (
                "요약입니다.\n\n```markdown\n" + day + memo + "```\n\n이상입니다.\n",
                "요약입니다.\n\n" + day + memo + "\n이상입니다.\n",
            ),
            "never closed": ("```markdown\n" + day, day),
            "example after": (
                "```markdown\n" + day + memo + "```\n\n예시:\n```bash\nls\n```\n",
                day + memo + "\n예시:\n```bash\nls\n```\n",
            ),
            "longer fence": (
                "````markdown\n" + day + memo + "```\nls\n```\n````\n",
                day + memo + "```\nls\n```\n",
            ),
        }
        for name, (generated, expected) in cases.items():
            with self.subTest(name):
                self.generated.write_text(generated, encoding="utf-8")

                result = self.run_reconcile()

                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(expected, self.validated.read_text(encoding="utf-8"))

    def test_outer_fence_without_a_clear_end_is_rejected(self) -> None:
        item, _ = self.prepare_supported_candidate()
        self.generated.write_text(
            "```markdown\n"
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n\n"
            "### 기술 메모\n"
            "```\n\n예시:\n```\nls\n```\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertNotEqual(0, result.returncode)
        self.assertIn("code fence", result.stderr)

    def test_half_of_a_fence_in_the_incomplete_section_is_rejected(self) -> None:
        item, _ = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n"
            "```\n"
            "### 기술 메모\n"
            "배열 길이는 실제 배열에서 파생한다.\n"
            "```\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertNotEqual(0, result.returncode)
        self.assertIn("code fence", result.stderr)

    def test_inline_code_line_in_the_incomplete_section_is_only_dropped(self) -> None:
        item, _ = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n"
            "```bps[4]``` 길이는 아직 확인하지 못했다.\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("bps[4]", self.validated.read_text(encoding="utf-8"))

    def test_generated_date_must_match_manifest_prepared_on(self) -> None:
        item, _ = self.prepare_supported_candidate()
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        manifest["prepared_on"] = "2026-05-12"
        self.manifest.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-13 (2026-05-12 ~ 2026-05-13)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n",
            encoding="utf-8",
        )
        self.validated.write_text("validated sentinel\n", encoding="utf-8")
        self.next_state.write_text("state sentinel\n", encoding="utf-8")

        result = self.run_reconcile()

        self.assertNotEqual(0, result.returncode)
        self.assertIn("generated date does not match prepared date", result.stderr)
        self.assertEqual("validated sentinel\n", self.validated.read_text(encoding="utf-8"))
        self.assertEqual("state sentinel\n", self.next_state.read_text(encoding="utf-8"))

    def test_missing_incomplete_section_reinserts_prior_item_open(self) -> None:
        item, _ = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 작업 내역\n"
            "- **gstApp**: 작업함\n\n"
            "### 기술 메모\n"
            "근거 없음\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        validated = self.validated.read_text(encoding="utf-8")
        incomplete_index = validated.index("### 미완료 항목")
        memo_index = validated.index("### 기술 메모")
        self.assertLess(incomplete_index, memo_index)
        self.assertIn(
            "- [ ] bps 배열 길이 불일치 — gstApp — 중 [검증 필요]",
            validated,
        )
        self.assertIn(f"<!-- unresolved-id:{item['id']} -->", validated)

    def test_new_open_item_is_mapped_and_assigned_prepared_head(self) -> None:
        repo = self.create_repo()
        head = self.commit(
            repo,
            "feat: baseline",
            "int retries = 3;\n",
            "2026-05-11T12:00:00+0900",
        )
        self.summary.write_text("# Claude 세션 요약\n", encoding="utf-8")
        prepared = self.run_prepare(repo)
        self.assertEqual(0, prepared.returncode, prepared.stderr)
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [ ] 재시도 정책 점검 — gstApp — 낮\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        state = json.loads(self.next_state.read_text(encoding="utf-8"))
        self.assertEqual(1, len(state["items"]))
        item = state["items"][0]
        self.assertEqual(str(repo.resolve()), item["repo_path"])
        self.assertEqual(head, item["baseline_head"])
        self.assertEqual("ready", item["verification"])
        self.assertRegex(item["id"], r"^unresolved-[0-9a-f]{12}$")
        validated = self.validated.read_text(encoding="utf-8")
        self.assertIn(f"<!-- unresolved-id:{item['id']} -->", validated)

    def test_unknown_resolved_item_with_priority_is_downgraded(self) -> None:
        self.summary.write_text("# Claude 세션 요약\n", encoding="utf-8")
        prepared = self.run_prepare()
        self.assertEqual(0, prepared.returncode, prepared.stderr)
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [x] 근거 없는 완료 — unknown — 중 [resolved by deadbee]\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        validated = self.validated.read_text(encoding="utf-8")
        self.assertIn("- [ ] 근거 없는 완료 — unknown — 중 [검증 필요]", validated)
        self.assertNotIn("[resolved by deadbee]", validated)
        state = json.loads(self.next_state.read_text(encoding="utf-8"))
        self.assertEqual("open", state["items"][0]["status"])

    def test_unparseable_unknown_resolved_item_fails_without_artifacts(self) -> None:
        self.summary.write_text("# Claude 세션 요약\n", encoding="utf-8")
        prepared = self.run_prepare()
        self.assertEqual(0, prepared.returncode, prepared.stderr)
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            "- [x] 필드가 부족한 완료 — unknown [resolved by deadbee]\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertNotEqual(0, result.returncode)
        self.assertFalse(self.validated.exists())
        self.assertFalse(self.next_state.exists())

    def test_changed_number_unit_and_symbol_cannot_resolve(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: baseline",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        fix = self.commit(
            repo,
            "chore: build directory cleanup",
            "void configure(void) { arg.cam[i].bps = json_array_length(node); }\n",
            "2026-05-11T12:00:00+0900",
        )
        self.write_open_summary("PASS 5/8, 실패 3건, bps 점검")
        prepared = self.run_prepare(repo)
        self.assertEqual(0, prepared.returncode, prepared.stderr)
        item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            f"- [x] PASS 10/11, 실패 3개, bitrate 점검 — gstApp [resolved by {fix[:7]}]\n"
            f"<!-- unresolved-id:{item['id']} -->\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        validated = self.validated.read_text(encoding="utf-8")
        self.assertIn(
            "- [ ] PASS 5/8, 실패 3건, bps 점검 — gstApp — 중 [검증 필요]",
            validated,
        )
        self.assertNotIn("10/11", validated)
        self.assertNotIn("3개", validated)
        self.assertNotIn("bitrate", validated)

    def test_resolved_marker_and_state_are_retained_by_next_prepare(self) -> None:
        item, _ = self.prepare_supported_candidate()
        candidate = item["candidates"][0]
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            f"- [x] bps 배열 길이 불일치 — gstApp [resolved by {candidate['short']}]\n"
            f"<!-- unresolved-id:{item['id']} -->\n",
            encoding="utf-8",
        )
        reconciled = self.run_reconcile()
        self.assertEqual(0, reconciled.returncode, reconciled.stderr)
        self.summary.write_bytes(self.validated.read_bytes())
        self.state.write_bytes(self.next_state.read_bytes())

        prepared_again = self.run_prepare(self.root / "gstApp")

        self.assertEqual(0, prepared_again.returncode, prepared_again.stderr)
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        self.assertEqual(1, len(manifest["items"]))
        self.assertEqual("resolved", manifest["items"][0]["status"])
        self.assertEqual(b"", self.context.read_bytes())

    def test_wrong_marker_cannot_resolve_or_duplicate_prior_item(self) -> None:
        item, fix = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            f"- [x] bps 배열 길이 불일치 — gstApp [resolved by {fix[:7]}]\n"
            "<!-- unresolved-id:unresolved-999999999999 -->\n",
            encoding="utf-8",
        )

        result = self.run_reconcile()

        self.assertEqual(0, result.returncode, result.stderr)
        validated = self.validated.read_text(encoding="utf-8")
        self.assertEqual(1, validated.count("bps 배열 길이 불일치"))
        self.assertIn(
            "- [ ] bps 배열 길이 불일치 — gstApp — 중 [검증 필요]",
            validated,
        )
        self.assertIn(f"<!-- unresolved-id:{item['id']} -->", validated)
        self.assertNotIn("unresolved-999999999999", validated)
        state = json.loads(self.next_state.read_text(encoding="utf-8"))
        self.assertEqual(1, len(state["items"]))
        self.assertEqual("open", state["items"][0]["status"])

    def test_missing_state_recovers_published_resolution_from_git_candidate(self) -> None:
        item, fix = self.prepare_supported_candidate()
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n\n"
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            f"- [x] bps 배열 길이 불일치 — gstApp [resolved by {fix[:7]}]\n"
            f"<!-- unresolved-id:{item['id']} -->\n",
            encoding="utf-8",
        )
        self.state.unlink(missing_ok=True)

        result = self.run_prepare(self.root / "gstApp")

        self.assertEqual(0, result.returncode, result.stderr)
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        self.assertEqual(1, len(manifest["items"]))
        recovered = manifest["items"][0]
        self.assertEqual("resolved", recovered["status"])
        self.assertEqual(
            {"commit": fix, "resolved_on": "2026-05-12"},
            recovered["resolution"],
        )
        self.assertEqual(b"", self.context.read_bytes())

        # An age limit does not remove the record of a finished item.
        aged = self.run_prepare(
            self.root / "gstApp", prepared_on="2026-05-20", options=("--max-age-days", "7")
        )
        self.assertEqual(0, aged.returncode, aged.stderr)
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        self.assertEqual([recovered], manifest["items"])

    def test_carryover_preserves_published_resolution_with_stale_open_state(self) -> None:
        item, fix = self.prepare_supported_candidate()
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            f"- [x] bps 배열 길이 불일치 — gstApp [resolved by {fix[:7]}]\n"
            f"<!-- unresolved-id:{item['id']} -->\n",
            encoding="utf-8",
        )
        self.write_manifest_items_as_state()
        carryover = self.root / "carryover.md"

        carried = subprocess.run(
            [
                "python3",
                str(TRACKER),
                "carryover",
                "--summary",
                str(self.summary),
                "--state",
                str(self.state),
                "--output",
                str(carryover),
            ],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertEqual(0, carried.returncode, carried.stderr)
        carried_text = carryover.read_text(encoding="utf-8")
        self.assertIn(f"[resolved by {fix[:7]}]", carried_text)
        self.summary.write_bytes(carryover.read_bytes())
        prepared = self.run_prepare(self.root / "gstApp")
        self.assertEqual(0, prepared.returncode, prepared.stderr)
        recovered = json.loads(self.manifest.read_text(encoding="utf-8"))["items"]
        self.assertEqual(1, len(recovered))
        self.assertEqual("resolved", recovered[0]["status"])

        self.summary.write_bytes(carryover.read_bytes())
        unavailable = self.run_prepare(prepared_on="2026-05-13")
        self.assertEqual(0, unavailable.returncode, unavailable.stderr)
        unavailable_item = json.loads(
            self.manifest.read_text(encoding="utf-8")
        )["items"][0]
        self.assertEqual("open", unavailable_item["status"])
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-13 (2026-05-12 ~ 2026-05-13)\n\n"
            "### 미완료 항목\n",
            encoding="utf-8",
        )
        reconciled = self.run_reconcile()
        self.assertEqual(0, reconciled.returncode, reconciled.stderr)
        with self.summary.open("a", encoding="utf-8") as handle:
            handle.write("\n" + self.validated.read_text(encoding="utf-8"))
        self.state.write_bytes(self.next_state.read_bytes())

        returned = self.run_prepare(
            self.root / "gstApp", prepared_on="2026-05-14"
        )

        self.assertEqual(0, returned.returncode, returned.stderr)
        returned_item = json.loads(
            self.manifest.read_text(encoding="utf-8")
        )["items"][0]
        self.assertEqual("resolved", returned_item["status"])
        self.assertEqual(fix, returned_item["resolution"]["commit"])

    def test_resolved_record_survives_repeated_carryovers(self) -> None:
        item, fix = self.prepare_supported_candidate()
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            f"- [x] bps 배열 길이 불일치 — gstApp [resolved by {fix[:7]}]\n"
            f"<!-- unresolved-id:{item['id']} -->\n",
            encoding="utf-8",
        )
        reconciled = self.run_reconcile()
        self.assertEqual(0, reconciled.returncode, reconciled.stderr)
        self.summary.write_bytes(self.validated.read_bytes())
        self.state.write_bytes(self.next_state.read_bytes())

        for index in range(2):
            carryover = self.root / f"carryover-{index}.md"
            carried = subprocess.run(
                [
                    "python3",
                    str(TRACKER),
                    "carryover",
                    "--summary",
                    str(self.summary),
                    "--state",
                    str(self.state),
                    "--output",
                    str(carryover),
                ],
                cwd=REPO_ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(0, carried.returncode, carried.stderr)
            self.assertIn(item["id"], carryover.read_text(encoding="utf-8"))
            self.assertIn(f"[resolved by {fix[:7]}]", carryover.read_text(encoding="utf-8"))
            self.summary.write_bytes(carryover.read_bytes())

    def test_state_resolution_must_match_published_short_sha(self) -> None:
        item, fix = self.prepare_supported_candidate()
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            "- [ ] bps 배열 길이 불일치 — gstApp — 중\n"
            f"<!-- unresolved-id:{item['id']} -->\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            f"- [x] bps 배열 길이 불일치 — gstApp [resolved by {fix[:7]}]\n"
            f"<!-- unresolved-id:{item['id']} -->\n",
            encoding="utf-8",
        )
        forged = {key: value for key, value in item.items() if key != "candidates"}
        forged["status"] = "resolved"
        forged["resolution"] = {
            "commit": "f" * 40,
            "resolved_on": "2026-05-12",
        }
        self.state.write_text(
            json.dumps({"schema": 1, "items": [forged]}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        result = self.run_prepare(self.root / "gstApp")

        self.assertEqual(0, result.returncode, result.stderr)
        recovered = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.assertEqual(fix, recovered["resolution"]["commit"])
        self.assertNotEqual("f" * 40, recovered["resolution"]["commit"])


class OpenItemLifetimeTests(unittest.TestCase):
    """Old and hand-closed items leave the list, and a day adds few new ones."""

    OLD_ID = "unresolved-0000000000aa"
    RECENT_ID = "unresolved-0000000000bb"

    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.summary = self.root / "summary.md"
        self.manifest = self.root / "manifest.json"
        self.context = self.root / "context.txt"
        self.closed = self.root / "closed-items.txt"
        self.summary.write_text(
            "# Claude 세션 요약\n\n"
            "## 2026-05-05 (2026-05-04 ~ 2026-05-05)\n\n"
            "### 미완료 항목\n"
            "- [ ] 오래된 일 — unknown — 중\n"
            f"<!-- unresolved-id:{self.OLD_ID} -->\n\n"
            "## 2026-05-09 (2026-05-08 ~ 2026-05-09)\n\n"
            "### 미완료 항목\n"
            "- [ ] 오래된 일 — unknown — 중\n"
            f"<!-- unresolved-id:{self.OLD_ID} -->\n"
            "- [ ] 최근 일 — unknown — 중\n"
            f"<!-- unresolved-id:{self.RECENT_ID} -->\n",
            encoding="utf-8",
        )

    def run_tracker(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["python3", str(TRACKER), *arguments],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        return result

    def prepared_ids(self, *options: str) -> list[str]:
        self.run_tracker(
            "prepare",
            "--summary", str(self.summary),
            "--state", str(self.root / "state.json"),
            "--manifest", str(self.manifest),
            "--context", str(self.context),
            *options,
        )
        items = json.loads(self.manifest.read_text(encoding="utf-8"))["items"]
        return [item["id"] for item in items]

    def carried_text(self, *options: str) -> str:
        output = self.root / "carryover.md"
        self.run_tracker(
            "carryover",
            "--summary", str(self.summary),
            "--state", str(self.root / "state.json"),
            "--output", str(output),
            *options,
        )
        return output.read_text(encoding="utf-8")

    def test_item_stays_for_max_age_days_counted_from_its_first_day(self) -> None:
        both = [self.OLD_ID, self.RECENT_ID]
        age = ("--max-age-days", "7")
        self.assertEqual(both, self.prepared_ids("--prepared-on", "2026-05-11", *age))
        self.assertEqual(
            [self.RECENT_ID], self.prepared_ids("--prepared-on", "2026-05-12", *age)
        )
        self.assertNotIn(self.OLD_ID, self.context.read_text(encoding="utf-8"))
        self.assertEqual(both, self.prepared_ids("--prepared-on", "2026-05-12"))

    def test_rotation_carries_only_items_within_max_age(self) -> None:
        text = self.carried_text("--prepared-on", "2026-05-12", "--max-age-days", "7")
        self.assertNotIn(self.OLD_ID, text)
        self.assertIn(self.RECENT_ID, text)

    def test_hand_closed_item_does_not_come_back_from_the_summary(self) -> None:
        options = ("--prepared-on", "2026-05-09", "--closed-items", str(self.closed))
        self.assertEqual([self.OLD_ID, self.RECENT_ID], self.prepared_ids(*options))
        self.closed.write_text(f"메모\n{self.RECENT_ID} 끝냄\n", encoding="utf-8")
        self.assertEqual([self.OLD_ID], self.prepared_ids(*options))
        self.assertNotIn(self.RECENT_ID, self.carried_text(*options))

    def test_resolved_record_is_kept_after_max_age(self) -> None:
        self.prepared_ids("--prepared-on", "2026-05-10")
        items = json.loads(self.manifest.read_text(encoding="utf-8"))["items"]
        for item in items:
            del item["candidates"]
            item.update(
                status="resolved",
                resolution={"commit": "a" * 40, "resolved_on": "2026-05-10"},
            )
        (self.root / "state.json").write_text(
            json.dumps({"schema": 1, "items": items[:1]}), encoding="utf-8"
        )
        with self.summary.open("a", encoding="utf-8") as summary:
            summary.write(
                "\n## 2026-05-10 (2026-05-09 ~ 2026-05-10)\n\n### 미완료 항목\n"
                "- [x] 오래된 일 — unknown [resolved by aaaaaaa]\n"
                f"<!-- unresolved-id:{self.OLD_ID} -->\n"
            )
        options = ("--prepared-on", "2026-05-20", "--max-age-days", "7")
        self.assertEqual([self.OLD_ID], self.prepared_ids(*options))
        self.assertIn("[resolved by aaaaaaa]", self.carried_text(*options))

    def test_published_resolution_without_state_is_kept_after_max_age(self) -> None:
        with self.summary.open("a", encoding="utf-8") as summary:
            summary.write(
                "\n## 2026-05-10 (2026-05-09 ~ 2026-05-10)\n\n### 미완료 항목\n"
                "- [x] 오래된 일 — unknown [resolved by aaaaaaa]\n"
                f"<!-- unresolved-id:{self.OLD_ID} -->\n"
            )
        options = ("--prepared-on", "2026-05-15", "--max-age-days", "7")
        self.assertIn("[resolved by aaaaaaa]", self.carried_text(*options))
        # prepare finds no commit for it, so it is an old open item again.
        self.assertEqual([self.RECENT_ID], self.prepared_ids(*options))

    def test_candidates_never_push_out_another_items_card(self) -> None:
        spec = importlib.util.spec_from_file_location("resolution_tracker", TRACKER)
        tracker = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = tracker
        self.addCleanup(sys.modules.pop, spec.name)
        spec.loader.exec_module(tracker)
        candidate = {
            "short": "abcdef1",
            "subject": "fix",
            "matched_tokens": ["bps"],
            "path": "src/config.c",
            "excerpt": "+" + "x" * 1500,
        }
        items = [
            {
                "id": f"unresolved-{index:012x}",
                "text": f"일 {index:02d} " + "가" * 60,
                "project": "gstApp",
                "priority": "중",
                "opened_on": "2026-05-09",
                "status": "open",
                "verification": "ready",
                "candidates": [dict(candidate)],
            }
            for index in range(40)
        ]

        tracker.apply_context_limits(items)

        context = tracker.render_context(items)
        self.assertTrue(all(item["id"] in context for item in items))
        self.assertLessEqual(len(context.encode("utf-8")), 16 * 1024)
        kept = [bool(item["candidates"]) for item in items]
        self.assertTrue(kept[0])
        self.assertFalse(kept[-1])
        self.assertEqual("git-unavailable", items[-1]["verification"])

    def reconcile(self, new_lines: list[str]) -> tuple[list[str], str, str]:
        """Publish a day with both prior items and new lines after them."""
        self.prepared_ids("--prepared-on", "2026-05-10")
        generated = self.root / "generated.md"
        generated.write_text(
            "---\n\n## 2026-05-10 (2026-05-09 ~ 2026-05-10)\n\n### 미완료 항목\n"
            "- [ ] 오래된 일 — unknown — 중\n"
            f"<!-- unresolved-id:{self.OLD_ID} -->\n"
            "- [ ] 최근 일 — unknown — 중\n"
            f"<!-- unresolved-id:{self.RECENT_ID} -->\n"
            + "".join(f"{line}\n" for line in new_lines),
            encoding="utf-8",
        )
        validated = self.root / "validated.md"
        next_state = self.root / "next-state.json"

        result = self.run_tracker(
            "reconcile",
            "--generated", str(generated),
            "--manifest", str(self.manifest),
            "--validated", str(validated),
            "--next-state", str(next_state),
        )

        texts = [
            item["text"]
            for item in json.loads(next_state.read_text(encoding="utf-8"))["items"]
        ]
        self.assertEqual(["오래된 일", "최근 일"], texts[:2])
        return texts[2:], validated.read_text(encoding="utf-8"), result.stderr

    def test_a_day_adds_five_new_items_and_keeps_the_most_important(self) -> None:
        priorities = ["낮", "중", "높", "중", "낮", "높", "중"]
        texts, published, log = self.reconcile(
            [
                f"- [ ] 새 일 {index} — unknown — {priority}"
                for index, priority in enumerate(priorities)
            ]
        )
        expected = ["새 일 2", "새 일 5", "새 일 1", "새 일 3", "새 일 6"]
        self.assertEqual(expected, texts)
        self.assertEqual(7, published.count("<!-- unresolved-id:"))
        self.assertIn("새 일 0", log)
        self.assertIn("새 일 4", log)
        self.assertNotIn("새 일 0", published)

    def test_a_badly_formed_new_item_does_not_lose_the_day(self) -> None:
        texts, published, log = self.reconcile(
            [
                "- [ ] 병합 승인 여부 — unknown — 높 (배포 뒤 다시 묻기로 함)",
                "- [ ] 프로젝트와 우선순위가 없는 줄",
                "- [ ] 정상인 일 — unknown — 중",
            ]
        )
        self.assertEqual(["병합 승인 여부", "정상인 일"], texts)
        self.assertIn("- [ ] 병합 승인 여부 — unknown — 높\n", published)
        self.assertNotIn("우선순위가 없는 줄", published)
        self.assertIn("형식에 맞지 않는 1줄 제외", published)
        self.assertIn("프로젝트와 우선순위가 없는 줄", log)


class ResolutionTrackerAcceptanceTests(TrackerGitFixture, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.generated = self.root / "generated.md"
        self.validated = self.root / "validated.md"
        self.next_state = self.root / "next-state.json"

    def reconcile(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "python3",
                str(TRACKER),
                "reconcile",
                "--generated",
                str(self.generated),
                "--manifest",
                str(self.manifest),
                "--validated",
                str(self.validated),
                "--next-state",
                str(self.next_state),
            ],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_generic_chore_symbol_fix_resolves_exactly_once(self) -> None:
        repo = self.create_repo()
        self.commit(
            repo,
            "feat: initial camera config",
            "void configure(void) { arg.cam[i].bps = 4096; }\n",
            "2026-05-09T12:00:00+0900",
        )
        fix = self.commit(
            repo,
            "chore: build directory cleanup",
            "void configure(void) { arg.cam[i].bps = json_array_length(node); }\n",
            "2026-05-11T12:00:00+0900",
        )
        self.write_open_summary()
        prepared = self.run_prepare(repo)
        self.assertEqual(0, prepared.returncode, prepared.stderr)
        item = json.loads(self.manifest.read_text(encoding="utf-8"))["items"][0]
        self.generated.write_text(
            "---\n\n"
            "## 2026-05-12 (2026-05-11 ~ 2026-05-12)\n\n"
            "### 미완료 항목\n"
            f"- [x] bps 배열 길이 불일치 — gstApp [resolved by {fix[:7]}]\n"
            f"<!-- unresolved-id:{item['id']} -->\n",
            encoding="utf-8",
        )
        first_reconcile = self.reconcile()
        self.assertEqual(0, first_reconcile.returncode, first_reconcile.stderr)
        first_daily = self.validated.read_text(encoding="utf-8")
        resolved_line = (
            f"- [x] bps 배열 길이 불일치 — gstApp [resolved by {fix[:7]}]"
        )
        self.assertEqual(1, first_daily.count(resolved_line))

        prior_open = self.summary.read_text(encoding="utf-8").rstrip()
        self.summary.write_text(
            f"{prior_open}\n<!-- unresolved-id:{item['id']} -->\n\n{first_daily}",
            encoding="utf-8",
        )
        self.state.write_bytes(self.next_state.read_bytes())
        second_prepare = self.run_prepare(repo, prepared_on="2026-05-13")
        self.assertEqual(0, second_prepare.returncode, second_prepare.stderr)
        second_manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        self.assertEqual("resolved", second_manifest["items"][0]["status"])
        self.assertEqual(b"", self.context.read_bytes())

        self.generated.write_text(
            "---\n\n"
            "## 2026-05-13 (2026-05-12 ~ 2026-05-13)\n\n"
            "### 미완료 항목\n",
            encoding="utf-8",
        )
        second_reconcile = self.reconcile()
        self.assertEqual(0, second_reconcile.returncode, second_reconcile.stderr)
        combined = first_daily + self.validated.read_text(encoding="utf-8")
        self.assertEqual(1, combined.count(resolved_line))
        final_state = json.loads(self.next_state.read_text(encoding="utf-8"))
        self.assertEqual(fix, final_state["items"][0]["resolution"]["commit"])


if __name__ == "__main__":
    unittest.main()
