"""Retrieval over public spec documents with Azure AI Search (Foundry IQ).

Two paths, chosen by SEARCH_RETRIEVAL:
- "index": a direct hybrid query (keyword + vector) against the `specs` index.
- "knowledge_base": retrieval through a Foundry IQ knowledge base at minimal reasoning effort
  (keyword + semantic rerank; no LLM query planning, so no model cost and no outbound identity,
  which the Free tier doesn't have).
Either way the caller gets the same chunk dicts, so the citation check doesn't change.

Auth is Entra (RBAC) with the managed identity or az login: data-plane RBAC works on every tier,
Free included. This module reads no search key.
"""
from functools import lru_cache

from azure.identity import get_bearer_token_provider
from azure.search.documents import SearchClient
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents.indexes.models import (
    HnswAlgorithmConfiguration, KnowledgeBase, KnowledgeSourceReference, SearchableField, SearchField,
    SearchFieldDataType, SearchIndex, SearchIndexFieldReference, SearchIndexKnowledgeSource,
    SearchIndexKnowledgeSourceParameters, SemanticConfiguration, SemanticField, SemanticPrioritizedFields,
    SemanticSearch, SimpleField, VectorSearch, VectorSearchProfile,
)
from azure.search.documents.models import VectorizedQuery
from openai import AzureOpenAI

from .config import credential, settings

DIMS = 1536
SEMANTIC_CONFIG = "specs-semantic"
RESULT_FIELDS = ("id", "source", "url", "state", "section", "title", "page")

# Which state each source applies to. 'US' applies everywhere (federal MUTCD).
SOURCE_STATE = {"mutcd": "US", "iowa2527": "IA", "mndotguide": "MN"}


@lru_cache
def _cred():
    return credential()


@lru_cache
def _openai() -> AzureOpenAI:
    tokens = get_bearer_token_provider(credential(), "https://cognitiveservices.azure.com/.default")
    return AzureOpenAI(azure_endpoint=settings.openai_endpoint, azure_ad_token_provider=tokens, api_version="2024-10-21")


def embed(texts: list[str]) -> list[list[float]]:
    out = _openai().embeddings.create(model=settings.embed_model, input=texts)
    return [d.embedding for d in out.data]


def client() -> SearchClient:
    return SearchClient(settings.search_endpoint, settings.search_index, _cred())


def create_index() -> None:
    fields = [
        SimpleField(name="id", type=SearchFieldDataType.String, key=True),
        SimpleField(name="source", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="url", type=SearchFieldDataType.String),
        SimpleField(name="state", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="section", type=SearchFieldDataType.String),
        SearchableField(name="title", type=SearchFieldDataType.String),
        SimpleField(name="page", type=SearchFieldDataType.Int32),
        SearchableField(name="text", type=SearchFieldDataType.String, analyzer_name="en.microsoft"),
        SearchField(name="vector", type=SearchFieldDataType.Collection(SearchFieldDataType.Single), searchable=True,
                    vector_search_dimensions=DIMS, vector_search_profile_name="hnsw"),
    ]
    vs = VectorSearch(algorithms=[HnswAlgorithmConfiguration(name="hnsw-algo")],
                      profiles=[VectorSearchProfile(name="hnsw", algorithm_configuration_name="hnsw-algo")])
    # Semantic configuration: knowledge bases rerank with the semantic ranker, so they need one.
    # Adding it is an in-place index update; the documents stay.
    semantic = SemanticSearch(
        configurations=[SemanticConfiguration(name=SEMANTIC_CONFIG, prioritized_fields=SemanticPrioritizedFields(
            title_field=SemanticField(field_name="title"),
            content_fields=[SemanticField(field_name="text")],
            keywords_fields=[SemanticField(field_name="section")]))],
        default_configuration_name=SEMANTIC_CONFIG)
    SearchIndexClient(settings.search_endpoint, _cred()).create_or_update_index(
        SearchIndex(name=settings.search_index, fields=fields, vector_search=vs, semantic_search=semantic))


def create_knowledge_base() -> None:
    """Knowledge source over the specs index, and a knowledge base that retrieves from it.

    Minimal reasoning effort and extractive output: no LLM, so nothing is billed beyond the free
    retrieval allowance, and the Free tier's lack of an outbound managed identity doesn't matter.
    """
    idx = SearchIndexClient(settings.search_endpoint, _cred())
    idx.create_or_update_knowledge_source(SearchIndexKnowledgeSource(
        name=settings.search_knowledge_source,
        description="Public pavement-marking specs: federal MUTCD plus Iowa and Minnesota documents.",
        search_index_parameters=SearchIndexKnowledgeSourceParameters(
            search_index_name=settings.search_index, semantic_configuration_name=SEMANTIC_CONFIG,
            source_data_fields=[SearchIndexFieldReference(name=f) for f in (*RESULT_FIELDS, "text")])))
    idx.create_or_update_knowledge_base(KnowledgeBase(
        name=settings.search_knowledge_base,
        description="Spec retrieval for Bid Desk, called by our search_specs tool (not by the model).",
        knowledge_sources=[KnowledgeSourceReference(name=settings.search_knowledge_source)],
        retrieval_reasoning_effort={"kind": "minimal"}, output_mode="extractiveData"))


def state_filter(state: str | None) -> str:
    """Federal MUTCD plus the job's state. Built by code: the model never writes a filter."""
    return "state eq 'US'" + (f" or state eq '{state.upper()}'" if state and state.isalpha() and len(state) == 2 else "")


def search_specs(query: str, state: str | None = None, top: int = 4) -> list[dict]:
    """Results are limited to federal MUTCD plus the given state's documents."""
    if settings.search_retrieval == "knowledge_base":
        return search_specs_kb(query, state, top)
    vec = VectorizedQuery(vector=embed([query])[0], k_nearest_neighbors=top * 2, fields="vector")
    hits = client().search(search_text=query, vector_queries=[vec], filter=state_filter(state), top=top,
                           select=[*RESULT_FIELDS, "text"])
    return [{k: h[k] for k in RESULT_FIELDS}
            | {"text": h["text"][:1200], "score": round(h["@search.score"], 4)} for h in hits]


def search_specs_kb(query: str, state: str | None = None, top: int = 4) -> list[dict]:
    """Retrieve through the Foundry IQ knowledge base. Same output shape as the index path.

    The state filter is applied per request (filterAddOn on the knowledge source), so it's still our
    code, not the model, that decides which documents are eligible.
    """
    from azure.search.documents.knowledgebases import KnowledgeBaseRetrievalClient
    from azure.search.documents.knowledgebases.models import (
        KnowledgeBaseRetrievalRequest, KnowledgeRetrievalSemanticIntent, SearchIndexKnowledgeSourceParams,
    )
    kb = KnowledgeBaseRetrievalClient(settings.search_endpoint, _cred(), knowledge_base_name=settings.search_knowledge_base)
    resp = kb.retrieve(KnowledgeBaseRetrievalRequest(
        intents=[KnowledgeRetrievalSemanticIntent(search=query)],
        knowledge_source_params=[SearchIndexKnowledgeSourceParams(
            knowledge_source_name=settings.search_knowledge_source, filter_add_on=state_filter(state),
            include_references=True, include_reference_source_data=True)],  # max_output_documents must be 50-200
        include_activity=True))
    hits = []
    # The service won't return fewer than 50 documents, so the top-N cut is ours, by semantic rerank score.
    refs = sorted(resp.references or [], key=lambda r: -(r.reranker_score or 0))
    for ref in refs:
        if len(hits) == top:
            break
        src = dict(ref.source_data or {})
        doc_id = src.get("id") or getattr(ref, "doc_key", None)
        if not doc_id:
            continue
        hits.append({k: src.get(k) for k in RESULT_FIELDS}
                    | {"id": doc_id, "text": (src.get("text") or "")[:1200],
                       "score": round(float(ref.reranker_score or 0), 4)})
    return hits
