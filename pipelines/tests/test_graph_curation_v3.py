"""Verify graph-curation.v3.json against tracked snapshots and new policy Markdown docs."""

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


def _clean_md_blocks(md_path: Path) -> list[dict]:
    text = unicodedata.normalize("NFC", md_path.read_text(encoding="utf-8"))
    cleaned = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()).strip()
    return [dict(text=p, page_start=None) for p in cleaned.split("\n\n") if p.strip()]


def test_graph_curation_v3_validates_against_all_seven_sources():
    snapshot_dir = ROOT / "pipelines/knowledge/snapshot"
    docs = {
        (doc["source_id"], doc["version"]): doc
        for name in ("booking-guide.json", "cinematography-summary.json", "film-book.json")
        for doc in json.loads((snapshot_dir / name).read_text(encoding="utf-8"))
    }
    sources_cfg = json.loads((ROOT / "pipelines/knowledge/sources.json").read_text(encoding="utf-8"))["sources"]
    for src in sources_cfg:
        if (src["source_id"], src["version"]) not in docs:
            docs[(src["source_id"], src["version"])] = {
                "source_id": src["source_id"],
                "version": src["version"],
                "provenance": {"scope": src["scope"]},
                "blocks": _clean_md_blocks(ROOT / src["input"]),
            }

    # The frozen pilot and the current booking guide are two versions of one source.
    assert len({source_id for source_id, _ in docs}) == 8
    assert len(docs) == 9
    curation_v2 = json.loads((ROOT / "pipelines/knowledge/graph-curation.v2.json").read_text(encoding="utf-8"))
    curation_v3 = json.loads((ROOT / "pipelines/knowledge/graph-curation.v3.json").read_text(encoding="utf-8"))

    v3_keys = {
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
        for c in curation_v3["claims"]
    }
    for c in curation_v2["claims"]:
        assert (
            c["source_id"],
            c["version"],
            c["concept_id"],
            c["predicate"],
            c.get("qualifier", ""),
            c["value"],
            c["block_index"],
            _normalize_excerpt(c["excerpt"]),
        ) in v3_keys

    assert len(curation_v3["claims"]) >= 145
    alias_concepts = defaultdict(set)
    aliases_by_scope = defaultdict(set)
    claim_groups = defaultdict(set)
    seen_sources = set()

    for claim in curation_v3["claims"]:
        doc = docs[(claim["source_id"], claim["version"])]
        seen_sources.add(claim["source_id"])
        block = doc["blocks"][claim["block_index"]]
        assert claim.get("page") == block["page_start"]
        excerpt = _normalize_excerpt(claim["excerpt"])
        assert excerpt
        assert any(excerpt in _normalize_excerpt(seg) for seg in _chunk_segments(block["text"].strip()))

        scope = doc["provenance"]["scope"]
        claim_groups[(scope, claim["concept_id"], claim["predicate"], claim.get("qualifier", ""))].add(claim["value"])
        for labels in curation_v3["concepts"][claim["concept_id"]].values():
            for label in labels:
                norm = _normalize_alias(label)
                assert norm
                alias_concepts[norm].add(claim["concept_id"])
                aliases_by_scope[scope].add(norm)

    assert len(seen_sources) == 8
    current = {(src["source_id"], src["version"]) for src in sources_cfg}
    assert current <= {(c["source_id"], c["version"]) for c in curation_v3["claims"]}
    holds = [c for c in curation_v3["claims"] if c["concept_id"] == "seat-hold-duration"
             and (c["source_id"], c["version"]) in current]
    assert len(holds) == 1
    assert holds[0]["value"] == "600" and "10 phút (600 giây)" in holds[0]["excerpt"]
    assert alias_concepts["giu cho"] == alias_concepts["thoi gian giu ghe"] == {"seat-hold-duration"}
    assert not {a: cs for a, cs in alias_concepts.items() if len(cs) > 1}
    assert not {k: vs for k, vs in claim_groups.items() if len(vs) > 1}
    for scope, aliases in aliases_by_scope.items():
        assert len(aliases) <= 450, f"Too many aliases in {scope}: {len(aliases)}"
