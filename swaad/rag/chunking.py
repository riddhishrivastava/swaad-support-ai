"""Split one help document into chunks (pure Python: no model, no database)."""

import re

from pydantic import BaseModel

MAX_TOKENS = 300  # target maximum size of one chunk
OVERLAP_TOKENS = 40  # words repeated between two pieces of a long section
TOKENS_PER_WORD = 1.3  # rough estimate, so we don't need a tokenizer here
MAX_WORDS = int(MAX_TOKENS / TOKENS_PER_WORD)  # 230 words
OVERLAP_WORDS = int(OVERLAP_TOKENS / TOKENS_PER_WORD)  # 30 words

REQUIRED_KEYS = ("title", "service", "topic")


class ChunkMetadata(BaseModel):
    """Facts about a chunk that are stored next to its text in Chroma."""

    title: str
    service: str
    topic: str
    source: str  # filename, e.g. refunds-missing-items.md
    heading: str  # the "##" heading the chunk came from


class Chunk(BaseModel):
    """One piece of a help document, ready to embed and store."""

    id: str  # "<filename>::<heading-slug>"
    text: str
    metadata: ChunkMetadata


def parse_front_matter(raw: str) -> tuple[dict[str, str], str]:
    """Split a markdown file into (front matter dict, body text).

    Front matter is the block between two '---' lines at the top of the file,
    written as 'key: value' lines. Raises ValueError if it is missing or if
    title, service or topic is absent.
    """
    lines = raw.lstrip("﻿").splitlines()  # ﻿ = invisible BOM some editors add
    if not lines or lines[0].strip() != "---":
        raise ValueError("File must start with a '---' front matter block")

    try:
        end = lines.index("---", 1)  # position of the closing '---'
    except ValueError:
        raise ValueError("Front matter block is not closed with '---'") from None

    meta: dict[str, str] = {}
    for line in lines[1:end]:
        if ":" not in line:
            continue  # skip blank or odd lines
        key, value = line.split(":", 1)  # split on the FIRST colon only
        value = re.sub(r"\s+#.*$", "", value).strip()  # drop trailing "# comment"
        meta[key.strip()] = value

    missing = [key for key in REQUIRED_KEYS if not meta.get(key)]
    if missing:
        raise ValueError(f"Front matter is missing: {', '.join(missing)}")

    body = "\n".join(lines[end + 1 :])
    return meta, body


def slugify(heading: str) -> str:
    """Turn a heading into a safe id part: 'Missing-item refund?' -> 'missing-item-refund'."""
    slug = re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")
    return slug or "section"  # a heading with only symbols still needs an id


def split_sections(body: str) -> list[tuple[str, str]]:
    """Return (heading, body) for every '## ' section.

    Text before the first '## ' (the '# ' title line) is dropped, because the
    title is already stored as metadata.
    """
    sections: list[tuple[str, list[str]]] = []
    for line in body.splitlines():
        if line.startswith("## "):  # '## ' with a space, so '###' does not match
            sections.append((line[3:].strip(), []))
        elif sections:
            sections[-1][1].append(line)
    return [(heading, "\n".join(lines).strip()) for heading, lines in sections]


def split_long_text(text: str) -> list[str]:
    """Cut text into windows of at most MAX_WORDS words, overlapping by OVERLAP_WORDS.

    Short text comes back unchanged (keeps its line breaks and bullets).
    Long text is rejoined with single spaces, which is fine for embedding.
    """
    words = text.split()
    if len(words) <= MAX_WORDS:
        return [text]

    pieces: list[str] = []
    step = MAX_WORDS - OVERLAP_WORDS  # how far the window moves each time
    start = 0
    while start < len(words):
        pieces.append(" ".join(words[start : start + MAX_WORDS]))
        if start + MAX_WORDS >= len(words):
            break  # this window already reached the end
        start += step
    return pieces


def unique_id(base: str, used: set[str]) -> str:
    """Return base, or base-2, base-3 ... if it is already taken in this document."""
    candidate = base
    number = 2
    while candidate in used:
        candidate = f"{base}-{number}"
        number += 1
    used.add(candidate)
    return candidate


def chunk_document(filename: str, raw_text: str) -> list[Chunk]:
    """Split one help document into chunks, one per '##' section.

    A section longer than MAX_TOKENS is split into overlapping pieces.
    Chunk text starts with the heading line, then the body.
    """
    meta, body = parse_front_matter(raw_text)
    used_ids: set[str] = set()
    chunks: list[Chunk] = []

    for heading, section_body in split_sections(body):
        if not section_body:
            continue  # nothing to embed under an empty heading
        base_id = f"{filename}::{slugify(heading)}"
        for piece in split_long_text(section_body):
            chunks.append(
                Chunk(
                    id=unique_id(base_id, used_ids),
                    text=f"## {heading}\n\n{piece}",
                    metadata=ChunkMetadata(
                        title=meta["title"],
                        service=meta["service"],
                        topic=meta["topic"],
                        source=filename,
                        heading=heading,
                    ),
                )
            )
    return chunks
