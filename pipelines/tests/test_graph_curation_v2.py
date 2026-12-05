"""Verify graph-curation.v2.json against tracked KB snapshots without external deps."""

from collections import defaultdict
import json
from pathlib import Path
import re
import unicodedata

ROOT = Path(__file__).resolve().parents[2]


def _normalize_alias(text: str) -> str:
    folded = "".join(
        c
        for c in unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
        if unicodedata.category(c) != "Mn"
    )
    return " ".join(re.findall(r"[a-z0-9]+", folded))


def _normalize_excerpt(text: str) -> str:
    return " ".join(text.split())


def _chunk_segments(paragraph: str, size: int = 1200):
    for offset in range(0, len(paragraph), size):
        yield paragraph[offset : offset + size]
        if offset + size >= len(paragraph):
            break


def test_graph_curation_v2_validates_against_tracked_snapshot():
    snapshot_dir = ROOT / "pipelines/knowledge/snapshot"
    docs = {
        (doc["source_id"], doc["version"]): doc
        for name in ("booking-guide.json", "cinematography-summary.json", "film-book.json")
        for doc in json.loads((snapshot_dir / name).read_text(encoding="utf-8"))
    }
    curation_v1 = json.loads((ROOT / "pipelines/knowledge/graph-curation.v1.json").read_text(encoding="utf-8"))
    curation_v2 = json.loads((ROOT / "pipelines/knowledge/graph-curation.v2.json").read_text(encoding="utf-8"))

    v2_keys = {
        (
            c["source_id"],
            c["version"],
            c["concept_id"],
            c["predicate"],
            c.get("qualifier", ""),
            c["value"],
            c["block_index"],
            _normalize_excerpt(c["excerpt"]),
        )
        for c in curation_v2["claims"]
    }
    for c in curation_v1["claims"]:
        assert (
            c["source_id"],
            c["version"],
            c["concept_id"],
            c["predicate"],
            c.get("qualifier", ""),
            c["value"],
            c["block_index"],
            _normalize_excerpt(c["excerpt"]),
        ) in v2_keys

    assert len(curation_v2["claims"]) >= 100
    alias_concepts = defaultdict(set)
    aliases_by_scope = defaultdict(set)
    claim_groups = defaultdict(set)

    for claim in curation_v2["claims"]:
        doc = docs[(claim["source_id"], claim["version"])]
        block = doc["blocks"][claim["block_index"]]
        assert claim.get("page") == block["page_start"]
        excerpt = _normalize_excerpt(claim["excerpt"])
        assert excerpt
        assert any(excerpt in _normalize_excerpt(seg) for seg in _chunk_segments(block["text"].strip()))

        scope = doc["provenance"]["scope"]
        claim_groups[(scope, claim["concept_id"], claim["predicate"], claim.get("qualifier", ""))].add(claim["value"])
        for labels in curation_v2["concepts"][claim["concept_id"]].values():
            for label in labels:
                norm = _normalize_alias(label)
                assert norm
                alias_concepts[norm].add(claim["concept_id"])
                aliases_by_scope[scope].add(norm)

    assert not {a: cs for a, cs in alias_concepts.items() if len(cs) > 1}
    assert not {k: vs for k, vs in claim_groups.items() if len(vs) > 1}
    for scope, aliases in aliases_by_scope.items():
        assert len(aliases) <= 450, f"Too many aliases in {scope}: {len(aliases)}"
