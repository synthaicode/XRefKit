import json
from pathlib import Path
import subprocess
import sys

import pytest

from tools.site_release_metadata import render_release, select_core_release


REPO = "synthaicode/XRefKit"
ROOT = Path(__file__).resolve().parents[1]
PAGES = ("index.html", "common/index.html")


def release(tag_name="v1.2.3", **changes):
    return {
        "tag_name": tag_name, "draft": False, "prerelease": False,
        "published_at": "2026-11-02T03:04:05Z",
        "html_url": f"https://github.com/{REPO}/releases/tag/{tag_name}",
        **changes,
    }


@pytest.fixture
def site(tmp_path):
    for name in PAGES:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / "site/sources" / name).read_bytes())
    return tmp_path


def snapshot(site):
    return [(site / name).read_bytes() for name in PAGES]


@pytest.mark.parametrize("latest", ["skills-v99.0.0", "v1.9.0"])
def test_version_beats_publication_order(latest):
    winner = release("v1.10.0")
    newer = release(latest, published_at="2026-12-01T00:00:00Z")
    assert select_core_release([[newer, winner]]) is winner


@pytest.mark.parametrize("winner_first", [False, True])
def test_numeric_ranking_across_pages(winner_first):
    winner = release("v2.10.10")
    pages = [
        [release("v2.9.9")],
        [release("xrefkit-skills-project-management-v0.1.15")],
        [winner, release("v2.10.9")],
    ]
    if winner_first:
        pages.reverse()
    assert select_core_release(pages) is winner


def test_numeric_major_version():
    winner = release("v10.0.0")
    assert select_core_release([[release("v9.99.99"), winner]]) is winner


def test_filter_before_ranking():
    excluded = [
        release("v9.0.0", draft=True), release("v8.0.0", prerelease=True),
        release("v7.0.0-rc1"), release("skills-v6.0.0"), release("v5.0"),
        release("xrefkit-skills-project-management-v0.1.15"),
    ]
    for flag in ("draft", "prerelease"):
        missing = release("v4.0.0")
        del missing[flag]
        excluded.extend([missing, release("v3.0.0", **{flag: None})])
    winner = release()
    assert select_core_release([excluded, [winner]]) is winner
    with pytest.raises(ValueError):
        select_core_release([excluded])


@pytest.mark.parametrize("pages", [[], [[]]])
def test_empty_pages_fail(pages):
    with pytest.raises(ValueError):
        select_core_release(pages)


def run_cli(site, *, pages=None, legacy=None):
    args = [
        sys.executable, str(ROOT / "tools/site_release_metadata.py"),
        "--site", str(site), "--repository", REPO,
    ]
    for option, data in (("--release-pages-json", pages), ("--release-json", legacy)):
        if data is None:
            continue
        path = site / f"{option}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        args.extend([option, str(path)])
    return subprocess.run(args, capture_output=True, text=True)


@pytest.mark.parametrize("mode", ["renderer", "legacy", "pages"])
def test_renders_actual_pages_and_is_idempotent(site, mode):
    def render():
        if mode == "renderer":
            return render_release(site, release(), REPO)
        if mode == "legacy":
            result = run_cli(site, legacy=release())
        else:
            result = run_cli(site, pages=[[release("v1.2.2")], [release(), release("v1.0.0")]])
        assert result.returncode == 0, result.stderr

    render()
    index = (site / "index.html").read_text(encoding="utf-8")
    assert '/releases/tag/v1.2.3">v1.2.3</a>' in index
    assert '<time datetime="2026-11-02">November 2, 2026</time>' in index
    assert f'https://github.com/{REPO}/tree/v1.2.3' in (site / "common/index.html").read_text(encoding="utf-8")
    before = snapshot(site)
    render()
    assert snapshot(site) == before


@pytest.mark.parametrize("changes", [
    {"html_url": "https://example.com/releases/tag/v1.2.3"},
    {"published_at": "2026-11-02T03:04:05"},
])
def test_cli_does_not_fall_back_from_invalid_winner(site, changes):
    pages = [[release("v1.2.2")], [release(**changes)]]
    before = snapshot(site)
    assert run_cli(site, pages=pages).returncode != 0
    assert snapshot(site) == before


def test_cli_requires_exactly_one_input(site):
    before = snapshot(site)
    assert run_cli(site).returncode != 0
    assert run_cli(site, legacy=release(), pages=[[release()]]).returncode != 0
    assert snapshot(site) == before


@pytest.mark.parametrize("changes", [
    {"draft": True}, {"prerelease": True}, {"prerelease": None},
    {"tag_name": "v1.2.3-rc1"}, {"tag_name": 'v1.2.3"><script>'},
    {"tag_name": "skills-v1.2.3"}, {"published_at": None},
    {"published_at": "invalid"}, {"published_at": "2026-11-02"},
    {"html_url": "https://example.com/releases/tag/v1.2.3"},
])
def test_invalid_metadata_does_not_change_pages(site, changes):
    before = snapshot(site)
    with pytest.raises(ValueError):
        render_release(site, release(**changes), REPO)
    assert snapshot(site) == before


@pytest.mark.parametrize("name", PAGES)
@pytest.mark.parametrize("copies", [0, 2])
def test_invalid_marker_count_does_not_partially_update(site, name, copies):
    path = site / name
    path.write_bytes(path.read_bytes() * copies)
    before = snapshot(site)
    with pytest.raises(ValueError, match="exactly one"):
        render_release(site, release(), REPO)
    assert snapshot(site) == before


def test_utc_publication_date(site):
    render_release(site, release(published_at="2026-11-02T00:30:00+09:00"), REPO)
    assert 'datetime="2026-11-01"' in (site / "index.html").read_text(encoding="utf-8")
