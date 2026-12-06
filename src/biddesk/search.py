"""Retrieval over public spec documents with Azure AI Search: hybrid (keyword + vector) queries.

Free tier has no Entra auth, so the admin key is fetched from Key Vault at startup with the
managed identity. It is held in memory only.
"""
from functools import lru_cache

from azure.core.credentials import AzureKeyCredential
from azure.identity import get_bearer_token_provider
from azure.keyvault.secrets import SecretClient
from azure.search.documents import SearchClient
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents.indexes.models import (
    HnswAlgorithmConfiguration, SearchableField, SearchField, SearchFieldDataType, SearchIndex,
    SimpleField, VectorSearch, VectorSearchProfile,
)
from azure.search.documents.models import VectorizedQuery
from openai import AzureOpenAI

from .config import credential, settings

DIMS = 1536

# Which state each source applies to. 'US' applies everywhere (federal MUTCD).
SOURCE_STATE = {"mutcd": "US", "iowa2527": "IA", "mndotguide": "MN"}


@lru_cache
def _search_key() -> AzureKeyCredential:
    secret = SecretClient(settings.key_vault_uri, credential()).get_secret("search-admin-key")
    return AzureKeyCredential(secret.value)


@lru_cache
def _openai() -> AzureOpenAI:
    tokens = get_bearer_token_provider(credential(), "https://cognitiveservices.azure.com/.default")
    return AzureOpenAI(azure_endpoint=settings.openai_endpoint, azure_ad_token_provider=tokens, api_version="2024-10-21")


def embed(texts: list[str]) -> list[list[float]]:
    out = _openai().embeddings.create(model=settings.embed_model, input=texts)
    return [d.embedding for d in out.data]


def client() -> SearchClient:
    return SearchClient(settings.search_endpoint, settings.search_index, _search_key())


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
    SearchIndexClient(settings.search_endpoint, _search_key()).create_or_update_index(
        SearchIndex(name=settings.search_index, fields=fields, vector_search=vs))


def search_specs(query: str, state: str | None = None, top: int = 4) -> list[dict]:
    """Hybrid search. Results are limited to federal MUTCD plus the given state's documents."""
    flt = "state eq 'US'" + (f" or state eq '{state.upper()}'" if state and state.isalpha() and len(state) == 2 else "")
    vec = VectorizedQuery(vector=embed([query])[0], k_nearest_neighbors=top * 2, fields="vector")
    hits = client().search(search_text=query, vector_queries=[vec], filter=flt, top=top,
                           select=["id", "source", "url", "state", "section", "title", "page", "text"])
    return [{k: h[k] for k in ("id", "source", "url", "state", "section", "title", "page")}
            | {"text": h["text"][:1200], "score": round(h["@search.score"], 4)} for h in hits]
