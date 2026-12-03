import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

MAINTENANCE_DIR = Path(__file__).resolve().parents[1]
if str(MAINTENANCE_DIR) not in sys.path:
    sys.path.insert(0, str(MAINTENANCE_DIR))

from package_release import build_archives, write_checksums  # noqa: E402
from release_helper import (  # noqa: E402
    ensure_not_published,
    reconcile_draft_release,
    resolve_remote_tag_sha,
    validate_release_tag,
    verify_manifest,
)
from repo_checks import (  # noqa: E402
    check_i18n_entrypoints,
    check_shared_env_config,
    check_skill_metadata,
    local_link_target,
    matching_files,
    parse_frontmatter,
)
from run_tests import find_test_directories  # noqa: E402


class RepositoryCheckTests(unittest.TestCase):
    def test_matching_files_ignores_skip_names_above_repository_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "dist" / "repo"
            root.mkdir(parents=True)
            expected = root / "README.md"
            expected.write_text("content", encoding="utf-8")

            self.assertEqual(matching_files(root, "*.md"), [expected])

    def test_test_discovery_ignores_skip_names_above_repository_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / ".venv" / "repo"
            tests = root / "demo" / "tests"
            tests.mkdir(parents=True)
            (tests / "test_demo.py").write_text("", encoding="utf-8")

            self.assertEqual(find_test_directories(root), [tests])

    def test_frontmatter_parser_reads_required_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "SKILL.md"
            path.write_text(
                "---\nname: demo\ndescription: demo skill\n---\n\n# Demo\n",
                encoding="utf-8",
            )
            self.assertEqual(parse_frontmatter(path)["name"], "demo")

    def test_frontmatter_parser_reads_folded_description(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "SKILL.md"
            path.write_text(
                "---\nname: demo\ndescription: >-\n  first line\n  second line\n---\n",
                encoding="utf-8",
            )
            self.assertEqual(
                parse_frontmatter(path)["description"],
                "first line second line",
            )

    def test_skill_check_rejects_empty_folded_description(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill = root / "demo"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: demo\ndescription: >-\n---\n",
                encoding="utf-8",
            )
            self.assertIn(
                "demo\\SKILL.md: description must not be empty"
                if os.name == "nt"
                else "demo/SKILL.md: description must not be empty",
                check_skill_metadata(root),
            )

    def test_skill_check_ignores_similarly_named_markdown_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "NOT_SKILL.md").write_text("no frontmatter", encoding="utf-8")
            self.assertEqual(check_skill_metadata(root), [])

    def test_local_link_parser_ignores_urls_and_anchors(self) -> None:
        self.assertIsNone(local_link_target("https://example.com/doc"))
        self.assertIsNone(local_link_target("#section"))
        self.assertEqual(local_link_target("docs/guide.md#start"), "docs/guide.md")

    def test_i18n_check_does_not_match_skill_name_as_substring(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "can").mkdir()
            (root / "can" / "SKILL.md").write_text("", encoding="utf-8")
            (root / "docs").mkdir()
            (root / "README.md").write_text("scan", encoding="utf-8")
            (root / "README.en.md").write_text("scan", encoding="utf-8")
            (root / "docs" / "getting-started.md").write_text("", encoding="utf-8")
            (root / "docs" / "getting-started.en.md").write_text("", encoding="utf-8")
            errors = check_i18n_entrypoints(root)
            self.assertIn("README.md does not list skill: can", errors)
            self.assertIn("README.en.md does not list skill: can", errors)

    def test_shared_env_config_check_handles_matching_missing_and_drifted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("keil", "gcc"):
                (root / name / "scripts").mkdir(parents=True)
            (root / "keil" / "scripts" / "_env_config.py").write_bytes(b"a = 1\r\nb = 2\r\n")
            (root / "gcc" / "scripts" / "_env_config.py").write_bytes(b"a = 1\nb = 2\n")
            self.assertEqual(check_shared_env_config(root, ("keil", "gcc")), [])

            (root / "gcc" / "scripts" / "_env_config.py").write_text("a = 999\n", encoding="utf-8")
            drifted = check_shared_env_config(root, ("keil", "gcc"))
            self.assertEqual(len(drifted), 1)
            self.assertIn("differs from keil/scripts/_env_config.py", drifted[0])

            (root / "gcc" / "scripts" / "_env_config.py").unlink()
            missing = check_shared_env_config(root, ("keil", "gcc"))
            self.assertEqual(len(missing), 1)
            self.assertIn("missing shared environment config helper", missing[0])


class ReleasePackageTests(unittest.TestCase):
    def test_release_archives_exclude_tests_and_are_reproducible(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            skill = root / "demo"
            (skill / "tests").mkdir(parents=True)
            (skill / "SKILL.md").write_text("demo", encoding="utf-8")
            (skill / "config.example.json").write_text("{}\n", encoding="utf-8")
            (skill / "config.json").write_text('{"exe": "local"}\n', encoding="utf-8")
            (skill / "nested").mkdir()
            (skill / "nested" / "CONFIG.JSON").write_text('{"exe": "local"}\n', encoding="utf-8")
            (skill / "script.py").write_text("print('ok')\n", encoding="utf-8")
            (skill / "tests" / "test_demo.py").write_text("", encoding="utf-8")
            (root / "LICENSE").write_text("MIT", encoding="utf-8")

            first = root / "first"
            second = root / "second"
            first_archives = build_archives(root, first, "1.0.0")
            second_archives = build_archives(root, second, "1.0.0")

            self.assertEqual(
                [path.read_bytes() for path in first_archives],
                [path.read_bytes() for path in second_archives],
            )
            with zipfile.ZipFile(first / "embeddedskills-demo-1.0.0.zip") as archive:
                self.assertIn("demo/SKILL.md", archive.namelist())
                self.assertIn("demo/config.example.json", archive.namelist())
                self.assertNotIn("demo/config.json", archive.namelist())
                self.assertNotIn("demo/nested/CONFIG.JSON", archive.namelist())
                self.assertNotIn("demo/tests/test_demo.py", archive.namelist())

            checksum_file = write_checksums(first, first_archives)
            self.assertIn("embeddedskills-demo-1.0.0.zip", checksum_file.read_text())

    def test_release_output_cannot_be_repository_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(ValueError):
                build_archives(root, root, "1.0.0")

    def test_invalid_version_does_not_delete_existing_archives(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            skill = root / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("demo", encoding="utf-8")
            (root / "LICENSE").write_text("MIT", encoding="utf-8")
            output = root / "dist"
            output.mkdir()
            existing = output / "embeddedskills-demo-1.0.0.zip"
            existing.write_bytes(b"existing")

            with self.assertRaises(ValueError):
                build_archives(root, output, "*")

            self.assertEqual(existing.read_bytes(), b"existing")

    def test_rebuild_preserves_unrelated_output_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            skill = root / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("demo", encoding="utf-8")
            (root / "LICENSE").write_text("MIT", encoding="utf-8")
            output = root / "dist"
            output.mkdir()
            unrelated = output / "keep.txt"
            unrelated.write_text("keep", encoding="utf-8")
            previous_version = output / "embeddedskills-demo-0.9.0.zip"
            previous_version.write_bytes(b"previous")
            retired_skill = output / "embeddedskills-retired-1.0.0.zip"
            retired_skill.write_bytes(b"stale")

            build_archives(root, output, "1.0.0")
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "keep")
            self.assertEqual(previous_version.read_bytes(), b"previous")
            self.assertFalse(retired_skill.exists())

    def test_custom_output_does_not_package_existing_dist_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            skill = root / "demo"
            dist = skill / "dist"
            dist.mkdir(parents=True)
            (skill / "SKILL.md").write_text("demo", encoding="utf-8")
            (dist / "previous-build.zip").write_bytes(b"previous")
            (root / "LICENSE").write_text("MIT", encoding="utf-8")
            output = Path(directory) / "custom-output"

            archives = build_archives(root, output, "1.0.0")

            with zipfile.ZipFile(archives[0]) as archive:
                self.assertFalse(
                    any(name.startswith("demo/dist/") for name in archive.namelist())
                )

    def test_output_can_be_an_ancestor_of_the_repository(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            root = output / "repo"
            skill = root / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("demo", encoding="utf-8")
            (root / "LICENSE").write_text("MIT", encoding="utf-8")

            archives = build_archives(root, output, "1.0.0")

            with zipfile.ZipFile(archives[0]) as archive:
                self.assertIn("demo/SKILL.md", archive.namelist())

    def test_output_directory_is_not_discovered_as_a_skill(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            skill = root / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("demo", encoding="utf-8")
            (root / "LICENSE").write_text("MIT", encoding="utf-8")
            output = root / "dist"
            output.mkdir()
            (output / "SKILL.md").write_text("stale", encoding="utf-8")

            archives = build_archives(root, output, "1.0.0")

            self.assertEqual(
                [path.name for path in archives],
                ["embeddedskills-1.0.0.zip", "embeddedskills-demo-1.0.0.zip"],
            )

    def test_output_inside_skill_is_not_packaged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            skill = root / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("demo", encoding="utf-8")
            (root / "LICENSE").write_text("MIT", encoding="utf-8")
            output = skill / "release-output"
            output.mkdir()
            (output / "private.txt").write_text("not packaged", encoding="utf-8")

            archives = build_archives(root, output, "1.0.0")

            with zipfile.ZipFile(archives[0]) as archive:
                self.assertFalse(
                    any(
                        name.startswith("demo/release-output/")
                        for name in archive.namelist()
                    )
                )

    def test_output_inside_skill_does_not_validate_its_symbolic_links(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            skill = root / "demo"
            output = skill / "release-output"
            output.mkdir(parents=True)
            (skill / "SKILL.md").write_text("demo", encoding="utf-8")
            (root / "LICENSE").write_text("MIT", encoding="utf-8")
            outside = Path(directory) / "private.txt"
            outside.write_text("private", encoding="utf-8")
            try:
                os.symlink(outside, output / "private-link.txt")
            except OSError:
                self.skipTest("symbolic links are unavailable")

            archives = build_archives(root, output, "1.0.0")

            with zipfile.ZipFile(archives[0]) as archive:
                self.assertFalse(
                    any(
                        name.startswith("demo/release-output/")
                        for name in archive.namelist()
                    )
                )

    def test_release_rejects_symbolic_link_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repo"
            skill = root / "demo"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("demo", encoding="utf-8")
            (root / "LICENSE").write_text("MIT", encoding="utf-8")
            outside = Path(directory) / "private.txt"
            outside.write_text("private", encoding="utf-8")
            link = skill / "private-link.txt"
            try:
                os.symlink(outside, link)
            except OSError:
                self.skipTest("symbolic links are unavailable")

            with self.assertRaises(ValueError):
                build_archives(root, root / "dist", "1.0.0")


class ReleaseHelperTests(unittest.TestCase):
    def _build_fixture(self, base: Path, version: str = "0.3.0") -> tuple[Path, Path]:
        root = base / "repo"
        for name in ("alpha", "beta"):
            skill = root / name
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
        (root / "LICENSE").write_text("MIT\n", encoding="utf-8")
        dist_dir = base / "dist"
        archives = build_archives(root, dist_dir, version)
        write_checksums(dist_dir, archives)
        return root, dist_dir

    def test_validate_release_tag_requires_strict_semver(self) -> None:
        self.assertEqual(validate_release_tag("v0.3.0"), "0.3.0")
        self.assertEqual(validate_release_tag("v12.0.1"), "12.0.1")
        for bad in ("v", "0.3.0", "v0.3", "v01.0.0", "v0.3.0-rc1", "v0.3.0 "):
            with self.subTest(tag=bad):
                with self.assertRaises(ValueError):
                    validate_release_tag(bad)

    def test_resolve_remote_tag_sha_dereferences_annotated_tag(self) -> None:
        responses = {
            ("api", "repos/o/r/git/ref/tags/v0.3.0"): subprocess.CompletedProcess(
                ["gh"], 0, json.dumps({"object": {"type": "tag", "sha": "tag111"}}), ""
            ),
            ("api", "repos/o/r/git/tags/tag111"): subprocess.CompletedProcess(
                ["gh"], 0, json.dumps({"object": {"type": "commit", "sha": "commit222"}}), ""
            ),
        }

        def runner(args, *, check=True):
            return responses[tuple(args)]

        self.assertEqual(resolve_remote_tag_sha("o/r", "v0.3.0", runner=runner), "commit222")

    def test_ensure_not_published_distinguishes_404_published_and_errors(self) -> None:
        def ok_published(args, *, check=True):
            return subprocess.CompletedProcess(["gh"], 0, "HTTP/2.0 200 OK\n{}", "")

        def missing_404(args, *, check=True):
            return subprocess.CompletedProcess(
                ["gh"], 1, "HTTP/2.0 404 Not Found\n{}", "gh: Not Found (HTTP 404)"
            )

        def auth_error(args, *, check=True):
            return subprocess.CompletedProcess(
                ["gh"], 1, "HTTP/2.0 403 Forbidden\n{}", "gh: Forbidden (HTTP 403)"
            )

        ensure_not_published("o/r", "v0.3.0", runner=missing_404)
        with self.assertRaisesRegex(RuntimeError, "already published"):
            ensure_not_published("o/r", "v0.3.0", runner=ok_published)
        with self.assertRaisesRegex(RuntimeError, "403"):
            ensure_not_published("o/r", "v0.3.0", runner=auth_error)

    def test_verify_manifest_accepts_exact_set_and_rejects_extra_or_tampered_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, dist_dir = self._build_fixture(Path(directory), "0.3.0")
            verified = verify_manifest(root, dist_dir, "0.3.0")
            self.assertEqual(
                sorted(verified),
                [
                    "SHA256SUMS",
                    "embeddedskills-0.3.0.zip",
                    "embeddedskills-alpha-0.3.0.zip",
                    "embeddedskills-beta-0.3.0.zip",
                ],
            )

            extra = dist_dir / "stray.txt"
            extra.write_text("oops", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "do not match expected release files"):
                verify_manifest(root, dist_dir, "0.3.0")
            extra.unlink()

            (dist_dir / "embeddedskills-alpha-0.3.0.zip").write_bytes(b"corrupted")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                verify_manifest(root, dist_dir, "0.3.0")

    def test_reconcile_draft_release_handles_create_backfill_idempotent_and_rejects_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, dist_dir = self._build_fixture(Path(directory), "0.3.0")
            verified = verify_manifest(root, dist_dir, "0.3.0")
            sha = "abc123"
            calls: list[list[str]] = []

            def make_runner(releases_payload, *, remote_sha=sha):
                def runner(args, *, check=True):
                    calls.append(list(args))
                    if args[:2] == ["api", "repos/o/r/git/ref/tags/v0.3.0"]:
                        return subprocess.CompletedProcess(
                            ["gh"],
                            0,
                            json.dumps({"object": {"type": "commit", "sha": remote_sha}}),
                            "",
                        )
                    if args[:3] == ["api", "--paginate", "--slurp"]:
                        return subprocess.CompletedProcess(
                            ["gh"], 0, json.dumps([releases_payload]), ""
                        )
                    return subprocess.CompletedProcess(["gh"], 0, "", "")

                return runner

            # 1. Create new draft when none exists
            calls.clear()
            msg = reconcile_draft_release(
                repo="o/r", tag="v0.3.0", expected_sha=sha, root=root, dist_dir=dist_dir,
                runner=make_runner([]),
            )
            self.assertIn("created draft release v0.3.0", msg)
            create_cmd = calls[-1]
            self.assertEqual(create_cmd[:3], ["release", "create", "v0.3.0"])
            self.assertIn("--draft", create_cmd)
            self.assertIn("--verify-tag", create_cmd)
            self.assertNotIn("--clobber", create_cmd)

            # 2. Existing draft missing one asset -> upload only missing without --clobber
            calls.clear()
            partial_assets = [
                {"name": name, "digest": f"sha256:{digest}"}
                for name, (_, digest) in verified.items()
                if name != "SHA256SUMS"
            ]
            msg = reconcile_draft_release(
                repo="o/r", tag="v0.3.0", expected_sha=sha, root=root, dist_dir=dist_dir,
                runner=make_runner([{"tag_name": "v0.3.0", "draft": True, "assets": partial_assets}]),
            )
            self.assertIn("uploaded 1 missing", msg)
            upload_cmd = calls[-1]
            self.assertEqual(upload_cmd[:3], ["release", "upload", "v0.3.0"])
            self.assertIn(str((dist_dir / "SHA256SUMS").resolve()), upload_cmd)
            self.assertNotIn("--clobber", upload_cmd)

            # 3. Existing draft already complete -> idempotent no-op
            calls.clear()
            all_assets = [
                {"name": name, "digest": f"sha256:{digest}"}
                for name, (_, digest) in verified.items()
            ]
            msg = reconcile_draft_release(
                repo="o/r", tag="v0.3.0", expected_sha=sha, root=root, dist_dir=dist_dir,
                runner=make_runner([{"tag_name": "v0.3.0", "draft": True, "assets": all_assets}]),
            )
            self.assertIn("no upload needed", msg)
            self.assertEqual(len(calls), 2)

            # 4. Existing draft asset digest mismatch -> refuse
            bad_assets = [
                {"name": name, "digest": "sha256:0000" if name == "SHA256SUMS" else f"sha256:{digest}"}
                for name, (_, digest) in verified.items()
            ]
            with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
                reconcile_draft_release(
                    repo="o/r", tag="v0.3.0", expected_sha=sha, root=root, dist_dir=dist_dir,
                    runner=make_runner([{"tag_name": "v0.3.0", "draft": True, "assets": bad_assets}]),
                )

            # 5. Published release -> refuse overwrite
            with self.assertRaisesRegex(RuntimeError, "already published"):
                reconcile_draft_release(
                    repo="o/r", tag="v0.3.0", expected_sha=sha, root=root, dist_dir=dist_dir,
                    runner=make_runner([{"tag_name": "v0.3.0", "draft": False, "assets": all_assets}]),
                )

            # 6. Tag moved -> refuse
            with self.assertRaisesRegex(RuntimeError, "moved during workflow"):
                reconcile_draft_release(
                    repo="o/r", tag="v0.3.0", expected_sha=sha, root=root, dist_dir=dist_dir,
                    runner=make_runner([], remote_sha="other999"),
                )


if __name__ == "__main__":
    unittest.main()
