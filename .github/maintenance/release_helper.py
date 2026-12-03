#!/usr/bin/env python3
"""Release workflow helper for tag validation, manifest verification, and draft reconciliation."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import package_release

SEMVER_TAG_RE = re.compile(r"^v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$")
CHECKSUM_LINE_RE = re.compile(r"^([0-9a-f]{64})  ([^\r\n/\\]+)$")


def validate_release_tag(tag: str) -> str:
    if not SEMVER_TAG_RE.fullmatch(tag):
        raise ValueError(
            f"release tag must match vX.Y.Z (for example v0.3.0), got: {tag!r}"
        )
    return tag.removeprefix("v")


def _run_gh(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        text=True,
        capture_output=True,
        check=check,
    )


def resolve_remote_tag_sha(repo: str, tag: str, runner=_run_gh) -> str:
    proc = runner(["api", f"repos/{repo}/git/ref/tags/{tag}"], check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"remote tag {tag!r} not found or inaccessible: {detail}")
    ref_obj = json.loads(proc.stdout)["object"]
    obj_type = ref_obj["type"]
    obj_sha = ref_obj["sha"]
    hops = 0
    while obj_type == "tag":
        hops += 1
        if hops > 8:
            raise RuntimeError(f"annotated tag chain too deep for {tag!r}")
        tag_proc = runner(["api", f"repos/{repo}/git/tags/{obj_sha}"], check=False)
        if tag_proc.returncode != 0:
            detail = (tag_proc.stderr or tag_proc.stdout).strip()
            raise RuntimeError(
                f"failed to dereference annotated tag {tag!r} ({obj_sha}): {detail}"
            )
        ref_obj = json.loads(tag_proc.stdout)["object"]
        obj_type = ref_obj["type"]
        obj_sha = ref_obj["sha"]
    if obj_type != "commit":
        raise RuntimeError(f"tag {tag!r} points to {obj_type!r}, expected 'commit'")
    return obj_sha


def ensure_not_published(repo: str, tag: str, runner=_run_gh) -> None:
    proc = runner(
        ["api", f"repos/{repo}/releases/tags/{tag}", "--include"],
        check=False,
    )
    if proc.returncode == 0:
        raise RuntimeError(
            f"release {tag!r} is already published; refusing to overwrite published release"
        )
    if re.search(r"^HTTP/[0-9.]+ 404\b", proc.stdout, re.MULTILINE) or (
        "Not Found (HTTP 404)" in proc.stderr
    ):
        return
    combined = f"{proc.stdout}\n{proc.stderr}"
    raise RuntimeError(
        f"failed to check published release status for {tag!r}: {combined.strip()}"
    )


def _discover_skill_names(root: Path, output_directory: Path) -> list[str]:
    names: list[str] = []
    for path in root.iterdir():
        if package_release.is_output_path(path, root, output_directory):
            continue
        if (
            path.is_dir()
            and not path.is_symlink()
            and package_release.included(path, root, output_directory)
            and (path / "SKILL.md").is_file()
        ):
            names.append(path.name)
    return sorted(names)


def verify_manifest(
    root: Path,
    dist_dir: Path,
    version: str,
) -> dict[str, tuple[Path, str]]:
    root = root.resolve()
    dist_dir = dist_dir.resolve()
    package_release.validate_version(version)

    skill_names = _discover_skill_names(root, dist_dir)
    if not skill_names:
        raise ValueError("no skill directories discovered in repository root")

    expected_archives = sorted(
        [
            f"embeddedskills-{version}.zip",
            *(f"embeddedskills-{name}-{version}.zip" for name in skill_names),
        ]
    )
    checksum_path = dist_dir / "SHA256SUMS"
    if not checksum_path.is_file():
        raise ValueError(f"missing checksum file: {checksum_path}")

    checksum_entries: dict[str, str] = {}
    for line in checksum_path.read_text(encoding="utf-8").splitlines():
        match = CHECKSUM_LINE_RE.fullmatch(line)
        if not match:
            raise ValueError(f"malformed SHA256SUMS line: {line!r}")
        digest, filename = match.groups()
        if filename in checksum_entries:
            raise ValueError(f"duplicate SHA256SUMS entry: {filename!r}")
        checksum_entries[filename] = digest

    if sorted(checksum_entries) != expected_archives:
        raise ValueError(
            "SHA256SUMS entries do not match expected archives: "
            f"expected={expected_archives}, actual={sorted(checksum_entries)}"
        )

    actual_entries = sorted(dist_dir.iterdir(), key=lambda p: p.name)
    actual_files = [path.name for path in actual_entries]
    expected_files = sorted([*expected_archives, "SHA256SUMS"])
    if actual_files != expected_files or any(
        not path.is_file() or path.is_symlink() for path in actual_entries
    ):
        raise ValueError(
            "dist directory entries do not match expected release files: "
            f"expected={expected_files}, actual={actual_files}"
        )

    verified: dict[str, tuple[Path, str]] = {}
    for filename in expected_files:
        path = dist_dir / filename
        actual_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        if filename in checksum_entries and checksum_entries[filename] != actual_sha:
            raise ValueError(
                f"checksum mismatch for {filename}: "
                f"expected={checksum_entries[filename]}, actual={actual_sha}"
            )
        verified[filename] = (path, actual_sha)
    return verified


def list_all_releases(repo: str, runner=_run_gh) -> list[dict[str, Any]]:
    proc = runner(
        ["api", "--paginate", "--slurp", f"repos/{repo}/releases"],
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"failed to list releases for {repo}: {detail}")
    pages = json.loads(proc.stdout or "[]")
    releases: list[dict[str, Any]] = []
    for page in pages:
        if isinstance(page, list):
            releases.extend(page)
        elif isinstance(page, dict):
            releases.append(page)
    return releases


def reconcile_draft_release(
    *,
    repo: str,
    tag: str,
    expected_sha: str,
    root: Path,
    dist_dir: Path,
    runner=_run_gh,
) -> str:
    version = validate_release_tag(tag)
    current_sha = resolve_remote_tag_sha(repo, tag, runner=runner)
    if current_sha != expected_sha:
        raise RuntimeError(
            f"remote tag {tag!r} moved during workflow: expected {expected_sha}, got {current_sha}"
        )

    expected_files = verify_manifest(root, dist_dir, version)
    releases = list_all_releases(repo, runner=runner)
    matches = [item for item in releases if item.get("tag_name") == tag]
    published = [item for item in matches if not item.get("draft")]
    drafts = [item for item in matches if item.get("draft")]

    if published:
        raise RuntimeError(
            f"release {tag!r} is already published; refusing to overwrite published assets"
        )
    if len(drafts) > 1:
        raise RuntimeError(
            f"found {len(drafts)} draft releases for {tag!r}; please delete duplicates manually"
        )

    ordered_paths = [str(expected_files[name][0]) for name in sorted(expected_files)]
    if not drafts:
        proc = runner(
            [
                "release",
                "create",
                tag,
                *ordered_paths,
                "--repo",
                repo,
                "--verify-tag",
                "--draft",
                "--generate-notes",
            ],
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            raise RuntimeError(f"failed to create draft release {tag!r}: {detail}")
        return f"created draft release {tag} with {len(ordered_paths)} verified assets"

    draft = drafts[0]
    existing_assets = {asset["name"]: asset for asset in draft.get("assets", [])}
    extras = sorted(set(existing_assets) - set(expected_files))
    if extras:
        raise RuntimeError(
            f"existing draft release {tag!r} contains unexpected assets: {extras}"
        )

    missing_paths: list[str] = []
    for name in sorted(expected_files):
        path, local_sha = expected_files[name]
        if name not in existing_assets:
            missing_paths.append(str(path))
            continue
        remote_digest = existing_assets[name].get("digest")
        expected_digest = f"sha256:{local_sha}"
        if remote_digest != expected_digest:
            raise RuntimeError(
                f"existing draft asset {name!r} digest mismatch "
                f"(remote={remote_digest!r}, local={expected_digest!r}); "
                "delete the stale draft or asset before retrying"
            )

    if not missing_paths:
        return (
            f"draft release {tag} already has all {len(expected_files)} verified assets; "
            "no upload needed"
        )

    proc = runner(
        ["release", "upload", tag, *missing_paths, "--repo", repo],
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(
            f"failed to upload missing assets to draft release {tag!r}: {detail}"
        )
    return (
        f"uploaded {len(missing_paths)} missing verified assets to existing draft release {tag}"
    )


def _write_github_output(outputs: dict[str, str]) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not output_path:
        for key, value in outputs.items():
            print(f"{key}={value}")
        return
    with Path(output_path).open("a", encoding="utf-8", newline="\n") as handle:
        for key, value in outputs.items():
            if "\n" in value or "\r" in value:
                raise ValueError(f"output {key!r} must be single-line")
            handle.write(f"{key}={value}\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Release workflow helper")
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare_parser = subparsers.add_parser("prepare")
    prepare_parser.add_argument("--repo", required=True)
    prepare_parser.add_argument("--tag", required=True)
    prepare_parser.add_argument("--expected-sha")

    manifest_parser = subparsers.add_parser("verify-manifest")
    manifest_parser.add_argument("--root", type=Path, default=package_release.repository_root())
    manifest_parser.add_argument("--dist", type=Path, required=True)
    manifest_parser.add_argument("--version", required=True)

    publish_parser = subparsers.add_parser("publish-draft")
    publish_parser.add_argument("--repo", required=True)
    publish_parser.add_argument("--tag", required=True)
    publish_parser.add_argument("--expected-sha", required=True)
    publish_parser.add_argument("--root", type=Path, default=package_release.repository_root())
    publish_parser.add_argument("--dist", type=Path, required=True)

    args = parser.parse_args()
    try:
        if args.command == "prepare":
            version = validate_release_tag(args.tag)
            sha = resolve_remote_tag_sha(args.repo, args.tag)
            if args.expected_sha and sha != args.expected_sha:
                raise RuntimeError(
                    f"remote tag {args.tag!r} points to {sha}, expected {args.expected_sha}"
                )
            ensure_not_published(args.repo, args.tag)
            _write_github_output({"tag": args.tag, "version": version, "sha": sha})
            print(f"Prepared release {args.tag} (version={version}, sha={sha})")
            return 0

        if args.command == "verify-manifest":
            verified = verify_manifest(args.root, args.dist, args.version)
            print(f"Verified {len(verified)} release files for version {args.version}")
            return 0

        if args.command == "publish-draft":
            summary = reconcile_draft_release(
                repo=args.repo,
                tag=args.tag,
                expected_sha=args.expected_sha,
                root=args.root,
                dist_dir=args.dist,
            )
            print(summary)
            return 0
    except (ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
