"""Knowledge base retrieval, offline: our code builds the filter and picks the top results."""
from types import SimpleNamespace as NS

import pytest

from biddesk import search


def test_state_filter_is_built_by_code_and_rejects_odd_input():
    assert search.state_filter("ia") == "state eq 'US' or state eq 'IA'"
    assert search.state_filter(None) == "state eq 'US'"
    assert search.state_filter("IA' or 1 eq 1") == "state eq 'US'"  # not two letters: federal only


class FakeKB:
    sent = None

    def __init__(self, endpoint, credential, knowledge_base_name):
        self.name = knowledge_base_name

    def retrieve(self, request):
        FakeKB.sent = request
        refs = [NS(source_data={"id": f"mutcd-{i}", "source": "mutcd", "state": "US", "text": "x" * 2000},
                   doc_key=f"mutcd-{i}", reranker_score=s) for i, s in enumerate([1.0, 3.0, 2.0, 0.5])]
        refs.append(NS(source_data={}, doc_key=None, reranker_score=9.0))  # unusable reference: skipped
        return NS(references=refs)


@pytest.fixture
def fake_kb(monkeypatch):
    import azure.search.documents.knowledgebases as kb
    monkeypatch.setattr(kb, "KnowledgeBaseRetrievalClient", FakeKB)
    monkeypatch.setattr(search, "_cred", lambda: None)


def test_kb_results_are_ranked_trimmed_and_shaped_like_the_index_path(fake_kb):
    hits = search.search_specs_kb("retroreflectivity", "MN", top=2)
    assert [h["id"] for h in hits] == ["mutcd-1", "mutcd-2"]  # by reranker score, top 2 only
    assert set(hits[0]) == {*search.RESULT_FIELDS, "text", "score"}
    assert len(hits[0]["text"]) == 1200
    params = FakeKB.sent.knowledge_source_params[0]
    assert params.filter_add_on == "state eq 'US' or state eq 'MN'"  # the state filter is ours, per request
