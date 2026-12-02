import importlib.util
import json
from pathlib import Path

import pytest

from ai_service import knowledge_retrieval
from ai_service.grounding import explicit_questions, support_spans
from ai_service.graph import KnowledgeGraph, cypher, fuzzy_alias_query, graph_evidence, normalize_alias
from ai_service.models import Base, utcnow
from ai_service.rag import retrieve, upsert_document
from ai_service.schemas import DocumentWrite
from sqlmodel import Session, create_engine


def test_knowledge_retrieval_keeps_valid_evidence_when_legacy_url_is_invalid():
    excerpt = "Camera rotation illustrates motion."

    class Graph:
        release_id = "release"

        def find(self, question, scope, eligible_sources):
            return [dict(graph_release="release", source_id=source_id, version="1", checksum="checksum",
                         block_index=0, page=7, excerpt=excerpt, concept_id="camera", predicate="motion",
                         qualifier="", status="verified", value=source_id, matched_aliases=[],
                         alias_method="exact", alias_score=1.0, claim_id=source_id)
                    for source_id in ("legacy", "valid")]

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for source_id in ("legacy", "valid"):
            doc = upsert_document(db, dict(source_id=source_id, title="Camera rotation", version="1",
                source_url="https://docs.example.test/book.pdf#old", effective_at=utcnow(), approved=True,
                provenance={"checksum": "checksum", "scope": "film_education"},
                blocks=[{"text": excerpt, "page_start": 7}]))
            if source_id == "legacy":
                doc.source_url = "javascript:"
                db.commit()
        lexical = retrieve(db, "camera rotation", limit=1, scope="film_education")
        graph, state = graph_evidence(db, Graph(), "camera rotation", "film_education", limit=1)
    assert state == "matched"
    for result in (lexical, graph):
        assert [(source["source_id"], source["url"]) for source in result] == [
            ("valid", "https://docs.example.test/book.pdf#page=7"),
        ]


def test_graph_ignores_invalid_exact_matches_before_near_alias_search():
    excerpt = "Camera rotation illustrates motion."
    expected = [{"release_id": "release", "source_id": "valid", "version": "1", "checksum": "checksum"}]

    class GraphSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def run(self, query, parameters=None, **kwargs):
            params = parameters if parameters is not None else kwargs
            assert params.get("eligible_sources") == expected
            assert "$eligible_sources" in query
            if query == cypher("aliases.cypher"):
                return self

            class Result:
                def data(self):
                    if not params["near_aliases"]:
                        return []
                    assert params["near_aliases"] == ["camera rotation"]
                    return [dict(graph_release="release", source_id="valid", version="1", checksum="checksum",
                                 block_index=0, page=7, excerpt=excerpt, concept_id="camera", predicate="motion",
                                 qualifier="", status="verified", value="motion", matched_aliases=["camera rotation"],
                                 claim_id="valid")]

            return Result()

        def value(self, key):
            assert key == "alias"
            return ["camera rotation"]

    class Driver:
        def session(self, **kwargs):
            return GraphSession()

    graph = KnowledgeGraph.__new__(KnowledgeGraph)
    graph.driver = Driver()
    graph.database = "neo4j"
    graph.release_id = "release"
    graph.query = cypher("retrieve.cypher")
    graph.alias_query = cypher("aliases.cypher")

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for source_id in ("legacy", "valid"):
            doc = upsert_document(db, dict(source_id=source_id, title="Camera rotation", version="1",
                source_url="/film", effective_at=utcnow(), approved=True,
                provenance={"checksum": "checksum", "scope": "film_education"},
                blocks=[{"text": excerpt, "page_start": 7}]))
            if source_id == "legacy":
                doc.source_url = "javascript:"
                db.commit()
        sources, state = graph_evidence(db, graph, "camera rotatoin", "film_education")
    assert state == "matched"
    assert [(source["source_id"], source["provenance"]["alias_method"]) for source in sources] == [
        ("valid", "near"),
    ]


def test_two_interrogative_clauses_split_but_comparison_stays_together():
    assert explicit_questions("Pan hoạt động thế nào, và dùng thiết bị nào?") == (
        "Pan hoạt động thế nào?", "dùng thiết bị nào?",
    )
    comparison = "Pan và tilt khác nhau thế nào?"
    assert explicit_questions(comparison) == (comparison,)


def test_each_part_gets_a_slot_within_the_shared_limit(monkeypatch):
    left = [{"id": "book"}, {"id": "second-book-chunk"}, {"id": "third-book-chunk"}]
    right = [{"id": "book"}, {"id": "summary"}]
    monkeypatch.setattr(knowledge_retrieval, "retrieve", lambda db, query, **options:
                        right if query.startswith("dùng") else left)

    sources, state, queries = knowledge_retrieval.retrieve_knowledge(
        None, "Lia máy hoạt động thế nào, và dùng thiết bị nào?", "film_education", limit=2)

    assert state == "disabled"
    assert queries == ["Lia máy hoạt động thế nào? pan", "dùng thiết bị nào?"]
    assert [source["id"] for source in sources] == ["book", "summary"]


def test_support_preserves_the_antecedent_with_its_following_claim():
    spans = support_spans({"id": "doc:1", "text":
        "The example is Example Film. This movie illustrates lighting from below."})
    assert spans[1]["text"] == "The example is Example Film. This movie illustrates lighting from below."


@pytest.mark.parametrize("blocked", ["ambiguous", "conflict", "uncertain"])
def test_graph_can_block_a_combined_answer(monkeypatch, blocked):
    monkeypatch.setattr(knowledge_retrieval, "retrieve", lambda *args, **kwargs: [{"id": "text"}])
    monkeypatch.setattr(knowledge_retrieval, "graph_evidence", lambda db, graph, part, *args, **kwargs:
                        ([], blocked if part.startswith("Góc") else "no_match"))
    sources, state, _ = knowledge_retrieval.retrieve_knowledge(
        None, "Pan hoạt động thế nào? Góc máy đó dùng làm gì?", "film_education", graph=object())
    assert sources == [] and state == blocked


def test_graph_expands_one_hop_relations_without_false_ambiguity():
    direct_excerpt = "Việc tra cứu trong trợ lý chưa giữ ghế."
    neighbor_excerpt = "Trợ lý không được tự xác nhận giao dịch."
    pending_excerpt = "Chính sách hoàn tiền đang chờ duyệt."

    class Graph:
        release_id = "release"

        def find(self, question, scope, eligible_sources):
            return [
                dict(graph_release="release", matched_concept_id="seat-selection", concept_id="seat-selection",
                     hop=0, relation="", matched_aliases=["chọn ghế"], claim_id="c1", predicate="holds-seat",
                     qualifier="", value="no", status="verified", source_id="guide-a", version="1",
                     checksum="checksum", block_index=0, page=None, excerpt=direct_excerpt,
                     alias_method="exact", alias_score=1.0),
                dict(graph_release="release", matched_concept_id="seat-selection", concept_id="payment-policy",
                     hop=1, relation="leads_to", matched_aliases=["chọn ghế"], claim_id="c2", predicate="limit",
                     qualifier="", value="no-confirm", status="verified", source_id="guide-b", version="1",
                     checksum="checksum", block_index=0, page=None, excerpt=neighbor_excerpt,
                     alias_method="exact", alias_score=1.0),
                dict(graph_release="release", matched_concept_id="seat-selection", concept_id="refund-policy",
                     hop=1, relation="clarified_by", matched_aliases=["chọn ghế"], claim_id="c3", predicate="coverage",
                     qualifier="", value="pending", status="needs_review", source_id="guide-c", version="1",
                     checksum="checksum", block_index=0, page=None, excerpt=pending_excerpt,
                     alias_method="exact", alias_score=1.0),
            ]

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for source_id, excerpt in (("guide-a", direct_excerpt), ("guide-b", neighbor_excerpt), ("guide-c", pending_excerpt)):
            upsert_document(db, dict(
                source_id=source_id, title=source_id, version="1", source_url="/ticket-booking",
                effective_at=utcnow(), approved=True, provenance={"checksum": "checksum", "scope": "policy"},
                blocks=[{"text": excerpt}],
            ))
        sources, state = graph_evidence(db, Graph(), "chọn ghế", "policy", limit=3)

    assert state == "matched"
    assert [(s["source_id"], s["provenance"]["graph_hop"], s["provenance"].get("graph_relation")) for s in sources] == [
        ("guide-a", 0, None),
        ("guide-b", 1, "leads_to"),
    ]


def test_fuzzy_alias_query_filters_short_tokens_and_deduplicates():
    assert fuzzy_alias_query(" pan  cinematograhpy  cinematograhpy ") == "cinematograhpy~1"


def test_curated_graph_has_unique_normalized_aliases_and_valid_spans():
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("build_knowledge_graph", root / "scripts/ai/build_knowledge_graph.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)

    curation = json.loads((root / "pipelines/knowledge/graph-curation.v1.json").read_text(encoding="utf-8"))
    documents = [
        DocumentWrite.model_validate({k: v for k, v in item.items() if k != "approved"})
        for name in ("film-book.json", "cinematography-summary.json", "booking-guide.json")
        for item in json.loads((root / "pipelines/knowledge/snapshot" / name).read_text(encoding="utf-8"))
    ]
    _, rows = builder.compile_release(curation, documents)
    relations = builder.compile_relations(curation, rows)

    seen_aliases = {}
    for concept_id, langs in curation["concepts"].items():
        for labels in langs.values():
            for label in labels:
                normalized = normalize_alias(label)
                assert normalized
                assert seen_aliases.get(normalized, concept_id) == concept_id, f"Duplicate alias {normalized!r}"
                seen_aliases[normalized] = concept_id

    assert len(curation["concepts"]) >= 65
    assert len(rows) >= 95
    assert len(relations) >= 60
