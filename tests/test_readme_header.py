"""The README's header and links, as GitHub and PyPI show them: the logo and
badges at the top, and links to the repository's files by full URL."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "docs" / "assets"
README = (ROOT / "README.md").read_text("utf-8")
RAW_ASSETS = "https://raw.githubusercontent.com/siftech/remmi/main/docs/assets/"
BLOB = "https://github.com/siftech/remmi/blob/main/"


def test_the_readme_header_images_are_in_the_repository():
    # The header links its images by full URL, so PyPI can show them away
    # from the repository; each must name a file that's actually here, or
    # the header breaks on GitHub and PyPI alike, silently.
    linked = re.findall(re.escape(RAW_ASSETS) + r"([\w.-]+)", README)
    assert {"remmi-logo-light.png", "remmi-logo-dark.png"} <= set(linked)
    for name in linked:
        assert (ASSETS / name).is_file(), name


def test_the_logo_needs_no_font():
    # Letters are outlined, so the logo looks the same wherever it's shown.
    for name in (
        "remmi-logo-light.svg",
        "remmi-logo-dark.svg",
        "remmi-logo-mono.svg",
        "remmi-mark.svg",
    ):
        svg = (ASSETS / name).read_text("utf-8")
        assert "<text" not in svg and "font-family" not in svg, name


def test_the_check_badge_names_a_workflow_that_exists():
    # A badge for a renamed or deleted workflow shows "no status" forever.
    workflows = re.findall(r"actions/workflows/([\w.-]+\.yml)/badge", README)
    assert workflows
    for workflow in workflows:
        assert (ROOT / ".github" / "workflows" / workflow).is_file(), workflow


def test_links_to_the_repositorys_files_are_full_and_lead_somewhere():
    # A relative link works on GitHub but leads nowhere on PyPI, and a full
    # one to a renamed guide breaks on both.
    relative = re.findall(r"\]\((?!https?://|#)([^)]+)\)", README)
    assert relative == []
    for linked in re.findall(re.escape(BLOB) + r"([^)#\s\"]+)", README):
        assert (ROOT / linked).is_file(), linked
