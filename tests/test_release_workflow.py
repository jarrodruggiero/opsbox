"""The release and dev workflows' wiring, which no script's own test can see.

A workflow can't run here, so these read its text. They fail when a step or a
check this depends on is dropped, which nothing else would notice until a
release went wrong, or a merge published a version.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE = (WORKFLOWS / "release.yml").read_text()
DEV = (WORKFLOWS / "dev.yml").read_text()
CI = (WORKFLOWS / "ci.yml").read_text()


def code(text: str) -> str:
    """The text with comment lines left out."""
    return re.sub(r"(?m)^\s*#.*\n", "", text)


def triggers(text: str) -> str:
    """The `on:` block."""
    return code(text).split("\non:\n", 1)[1].split("\npermissions:", 1)[0]


def job(text: str, name: str) -> str:
    """One job's text, up to the next job."""
    after = code(text).split(f"\n  {name}:\n", 1)[1]
    return re.split(r"\n  [a-z]+:\n", after, maxsplit=1)[0]


def planner_calls(text: str) -> list[str]:
    """Each call of plan-release.sh."""
    return re.findall(r"^.*scripts/plan-release\.sh.*$", code(text), re.MULTILINE)


def test_only_a_release_tag_releases() -> None:
    """No merge and no schedule releases anything: a release is a tag someone pushed."""
    on = triggers(RELEASE)
    assert re.search(r'^  push:\n    tags: \["v\*"\]\n', on, re.MULTILINE)
    assert "branches" not in on and "schedule" not in on
    assert "workflow_dispatch:" in on


def test_the_tag_is_checked_before_anything_is_built() -> None:
    """A release tag, the newest one, on main: or nothing is built or tagged."""
    check = job(RELEASE, "check")
    assert "^v[0-9]+\\.[0-9]+\\.[0-9]+$" in check
    assert "sort -V | tail -n 1" in check and '[ "$TAG" != "$newest" ]' in check
    assert 'git merge-base --is-ancestor "$TAG^{commit}" origin/main' in check
    assert check.count("exit 1") == 3
    assert "    needs: check\n" in job(RELEASE, "build")
    assert "    needs: [check, build]\n" in job(RELEASE, "publish")


def test_the_release_is_built_from_the_tag() -> None:
    for name in ("build", "publish"):
        assert "ref: ${{ needs.check.outputs.version }}" in job(RELEASE, name), name


def test_the_notes_compare_with_the_release_before_the_tag() -> None:
    """Without --for, the newest tag is this one, whose image doesn't exist yet."""
    calls = planner_calls(RELEASE)
    assert len(calls) == 1
    assert '--for "$VERSION"' in calls[0]


def test_dev_never_publishes_a_version_or_latest() -> None:
    """Only :dev and :sha-<commit>: versions and latest come from release tags alone."""
    assert "publish-image.sh" not in DEV
    assert "type=semver" not in DEV
    assert re.findall(r'--tag "\$image:([^"]+)"', DEV) == ["dev", "sha-${GITHUB_SHA::7}"]
    assert "latest" not in code(DEV)


def test_dev_builds_on_merges_and_weekly() -> None:
    """The floating tools only reach :dev, and then a release, through a build."""
    on = triggers(DEV)
    assert re.search(r"^  push:\n    branches: \[main\]\n", on, re.MULTILINE)
    assert re.search(r"^  schedule:\n    - cron: ", on, re.MULTILINE)


def test_both_test_the_pushed_image_before_tagging_it() -> None:
    for text in (RELEASE, DEV):
        build = job(text, "build")
        assert "push-by-digest=true" in build
        assert build.index("name: Build and push by digest") < build.index("name: Test the pushed image")
        assert "name: Test the pushed image" not in job(text, "publish")


def test_the_dev_preview_never_fails_the_run() -> None:
    preview = job(DEV, "publish").split("name: What a release now would be", 1)[1]
    assert re.match(r"\n\s+continue-on-error: true\n", preview)
    calls = planner_calls(DEV)
    assert len(calls) == 1 and "--for" not in calls[0]


def test_the_pull_request_preview_is_a_preview() -> None:
    calls = planner_calls(CI)
    assert len(calls) == 1
    assert "--for" not in calls[0]


def test_releases_wait_for_each_other() -> None:
    """Two at once would tag latest in either order."""
    assert "\nconcurrency:\n  group: release\n  cancel-in-progress: false\n" in RELEASE
