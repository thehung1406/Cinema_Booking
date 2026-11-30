import pytest

from ai_service import knowledge_retrieval
from ai_service.grounding import explicit_questions, support_spans
from ai_service.graph import KnowledgeGraph, cypher, graph_evidence
from ai_service.models import Base, utcnow
from ai_service.rag import retrieve, upsert_document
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
