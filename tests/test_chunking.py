"""Tests for swaad/rag/chunking.py. No model, no database, no Chroma needed."""

import re
from pathlib import Path

import pytest

from swaad.rag.chunking import (
    MAX_WORDS,
    OVERLAP_WORDS,
    chunk_document,
    parse_front_matter,
    slugify,
)

DOCS_DIR = Path(__file__).resolve().parent.parent / "data" / "help_docs"
DOC_PATHS = sorted(DOCS_DIR.glob("*.md"))

FRONT = "---\ntitle: Test doc\nservice: food\ntopic: refunds\n---\n"


def all_chunks() -> list:
    """Chunk every real help doc."""
    chunks = []
    for path in DOC_PATHS:
        chunks.extend(chunk_document(path.name, path.read_text(encoding="utf-8")))
    return chunks


# ---------- real help docs ----------


def test_there_are_12_docs() -> None:
    assert len(DOC_PATHS) == 12


@pytest.mark.parametrize("path", DOC_PATHS, ids=lambda p: p.name)
def test_every_doc_gives_at_least_one_chunk(path: Path) -> None:
    assert len(chunk_document(path.name, path.read_text(encoding="utf-8"))) >= 1


@pytest.mark.parametrize("path", DOC_PATHS, ids=lambda p: p.name)
def test_one_chunk_per_heading(path: Path) -> None:
    raw = path.read_text(encoding="utf-8")
    headings = re.findall(r"^## (.+)$", raw, flags=re.MULTILINE)
    chunks = chunk_document(path.name, raw)
    # Help doc sections are short, so each "##" section is exactly one chunk.
    assert [c.metadata.heading for c in chunks] == [h.strip() for h in headings]


def test_chunk_ids_are_unique_across_all_docs() -> None:
    ids = [c.id for c in all_chunks()]
    assert len(ids) == len(set(ids))


def test_chunk_metadata_is_present() -> None:
    for chunk in all_chunks():
        meta = chunk.metadata
        assert meta.title and meta.heading
        assert meta.service in {"food", "instamart", "all"}
        assert meta.topic in {"refunds", "cancellation", "delivery", "payments", "account", "quality"}
        assert meta.source.endswith(".md")
        assert chunk.id.startswith(f"{meta.source}::")
        assert chunk.text.startswith(f"## {meta.heading}")


def test_title_line_is_not_a_chunk() -> None:
    # The "# Title" line is dropped; it is already metadata.
    for chunk in all_chunks():
        assert not re.search(r"^# ", chunk.text, flags=re.MULTILINE)


# ---------- worked example from the plan ----------


def test_missing_items_doc_example() -> None:
    path = DOCS_DIR / "refunds-missing-items.md"
    chunks = chunk_document(path.name, path.read_text(encoding="utf-8"))
    assert [c.id for c in chunks] == [
        "refunds-missing-items.md::when-swaad-refunds-a-missing-item",
        "refunds-missing-items.md::how-swaad-calculates-a-missing-item-refund",
        "refunds-missing-items.md::limits-on-swaad-missing-item-refunds",
        "refunds-missing-items.md::missing-items-compared-with-wrong-items-on-swaad-orders",
    ]
    assert chunks[0].metadata.title == "Refunds for missing items"
    assert chunks[0].metadata.service == "all"
    assert chunks[0].metadata.topic == "refunds"


# ---------- synthetic inputs ----------


def test_headings_are_split_and_title_dropped() -> None:
    raw = FRONT + "\n# Title\n\n## One\n\nfirst body\n\n## Two\n\nsecond body\n"
    chunks = chunk_document("t.md", raw)
    assert [c.id for c in chunks] == ["t.md::one", "t.md::two"]
    assert chunks[0].text == "## One\n\nfirst body"
    assert chunks[1].text == "## Two\n\nsecond body"


def test_triple_hash_does_not_start_a_new_chunk() -> None:
    raw = FRONT + "\n## One\n\nbody\n\n### Sub\n\nmore\n"
    chunks = chunk_document("t.md", raw)
    assert len(chunks) == 1
    assert "### Sub" in chunks[0].text


def test_repeated_heading_gets_unique_ids() -> None:
    raw = FRONT + "\n## Same\n\na\n\n## Same\n\nb\n"
    ids = [c.id for c in chunk_document("t.md", raw)]
    assert ids == ["t.md::same", "t.md::same-2"]


def test_empty_section_is_skipped() -> None:
    raw = FRONT + "\n## Empty\n\n## Full\n\nbody\n"
    assert [c.metadata.heading for c in chunk_document("t.md", raw)] == ["Full"]


def test_long_section_is_split_with_overlap() -> None:
    words = [f"w{i}" for i in range(600)]  # 600 words > MAX_WORDS
    raw = FRONT + "\n## Long\n\n" + " ".join(words) + "\n"
    chunks = chunk_document("t.md", raw)

    assert len(chunks) > 1
    assert len({c.id for c in chunks}) == len(chunks)  # ids unique
    assert chunks[0].id == "t.md::long"
    assert chunks[1].id == "t.md::long-2"

    # Remove the heading line, then compare the word lists of neighbours.
    bodies = [c.text.split("\n\n", 1)[1].split() for c in chunks]
    assert all(len(b) <= MAX_WORDS for b in bodies)
    for before, after in zip(bodies, bodies[1:]):
        assert before[-OVERLAP_WORDS:] == after[:OVERLAP_WORDS]  # shared words
    assert bodies[-1][-1] == "w599"  # nothing lost at the end
    assert all(c.metadata.heading == "Long" for c in chunks)


def test_missing_front_matter_raises() -> None:
    with pytest.raises(ValueError):
        chunk_document("t.md", "## One\n\nbody\n")


def test_missing_required_key_raises() -> None:
    with pytest.raises(ValueError, match="topic"):
        parse_front_matter("---\ntitle: x\nservice: all\n---\nbody")


def test_unclosed_front_matter_raises() -> None:
    with pytest.raises(ValueError):
        parse_front_matter("---\ntitle: x\nservice: all\ntopic: refunds\nbody")


def test_front_matter_comment_is_stripped() -> None:
    meta, _ = parse_front_matter("---\ntitle: x\nservice: food   # food | all\ntopic: refunds\n---\n")
    assert meta["service"] == "food"


@pytest.mark.parametrize(
    ("heading", "slug"),
    [
        ("When Swaad refunds a missing item", "when-swaad-refunds-a-missing-item"),
        ("How Swaad calculates a missing-item refund", "how-swaad-calculates-a-missing-item-refund"),
        ("Refund of ₹50?", "refund-of-50"),
        ("???", "section"),
    ],
)
def test_slugify(heading: str, slug: str) -> None:
    assert slugify(heading) == slug
