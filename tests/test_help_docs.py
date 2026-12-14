"""Structure checks for the 12 help documents in data/help_docs/ (SPEC section 5).

These tests check the shape of each file (names, front matter, length, headings),
not whether the wording is correct.
"""

from pathlib import Path

import pytest

HELP_DOCS_DIR = Path(__file__).resolve().parent.parent / "data" / "help_docs"

EXPECTED_FILES = {
    "refunds-late-delivery.md",
    "refunds-missing-items.md",
    "refunds-wrong-items.md",
    "refund-methods-and-timelines.md",
    "cancellation-policy-food.md",
    "cancellation-policy-instamart.md",
    "delivery-charges-and-fees.md",
    "food-quality-complaints.md",
    "payments-and-cod.md",
    "swaad-premium-benefits.md",
    "instamart-returns.md",
    "account-and-privacy.md",
}

ALLOWED_SERVICES = {"food", "instamart", "all"}
ALLOWED_TOPICS = {"refunds", "cancellation", "delivery", "payments", "account", "quality"}

MIN_WORDS = 150
MAX_WORDS = 400


def split_front_matter(path: Path) -> tuple[dict[str, str], str]:
    """Return (front matter as a dict, body text) for one help doc.

    The file must start with a '---' line, then 'key: value' lines,
    then another '---' line. Everything after that is the body.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines and lines[0].strip() == "---", f"{path.name}: must start with '---'"

    # Find the closing '---' (search from line 1, skipping the opening one)
    closing = next(
        (i for i in range(1, len(lines)) if lines[i].strip() == "---"), None
    )
    assert closing is not None, f"{path.name}: front matter has no closing '---'"

    front_matter: dict[str, str] = {}
    for line in lines[1:closing]:
        if not line.strip():
            continue  # allow blank lines inside the front matter
        key, sep, value = line.partition(":")  # split on the first ':' only
        assert sep, f"{path.name}: front matter line is not 'key: value': {line!r}"
        front_matter[key.strip()] = value.strip()

    body = "\n".join(lines[closing + 1 :])
    return front_matter, body


def test_exactly_the_twelve_docs() -> None:
    """data/help_docs/ holds exactly the 12 markdown files named in SPEC section 5."""
    found = {p.name for p in HELP_DOCS_DIR.glob("*.md")}  # .gitkeep is ignored
    assert found == EXPECTED_FILES


@pytest.mark.parametrize("filename", sorted(EXPECTED_FILES))
def test_front_matter(filename: str) -> None:
    """Front matter has exactly title, service and topic, with allowed values."""
    front_matter, _ = split_front_matter(HELP_DOCS_DIR / filename)

    assert set(front_matter) == {"title", "service", "topic"}
    assert front_matter["title"], "title must not be empty"
    assert front_matter["service"] in ALLOWED_SERVICES
    assert front_matter["topic"] in ALLOWED_TOPICS


@pytest.mark.parametrize("filename", sorted(EXPECTED_FILES))
def test_body_length_and_headings(filename: str) -> None:
    """Body (after the front matter) is 150-400 words and has '## ' headings."""
    _, body = split_front_matter(HELP_DOCS_DIR / filename)

    word_count = len(body.split())  # words = pieces of text between spaces/newlines
    assert MIN_WORDS <= word_count <= MAX_WORDS, f"{filename}: {word_count} words"

    has_heading = any(line.startswith("## ") for line in body.splitlines())
    assert has_heading, f"{filename}: needs at least one '## ' heading"
