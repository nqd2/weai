from __future__ import annotations

import asyncio
import logging
import operator
from typing import Any, Sequence

import numpy as np
from fastapi import HTTPException
from langchain_core.callbacks import Callbacks
from langchain_core.documents import BaseDocumentCompressor, Document

from weai.env import MPS_INFERENCE_LOCK, USE_SLIM
from weai.models.config import Config

log = logging.getLogger(__name__)


def cosine_similarity(query, documents) -> np.ndarray:
    """Score one query against documents without loading a model runtime."""
    if len(documents) == 0:
        return np.array([], dtype=float)
    query = np.asarray(query, dtype=float).reshape(-1)
    documents = np.asarray(documents, dtype=float)
    query = query / max(np.linalg.norm(query), 1e-12)
    documents = documents / np.maximum(np.linalg.norm(documents, axis=1, keepdims=True), 1e-12)
    return documents @ query


def get_reranking_function(reranking_engine, reranking_model, reranking_function, reranking_batch_size=32):
    if USE_SLIM and reranking_model and reranking_engine != 'external':

        def unavailable(query, documents, user=None):
            raise HTTPException(
                503, 'Configure an external reranker, or clear the reranking model to use cosine scoring.'
            )

        return unavailable
    if reranking_function is None:
        return None
    if reranking_engine == 'external':
        return lambda query, documents, user=None: reranking_function.predict(
            [(query, doc.page_content) for doc in documents], user=user
        )

    def predict(query, documents, user=None):
        with MPS_INFERENCE_LOCK:
            return reranking_function.predict(
                [(query, doc.page_content) for doc in documents], batch_size=int(reranking_batch_size)
            )

    return predict


class RerankCompressor(BaseDocumentCompressor):
    embedding_function: Any
    top_n: int
    reranking_function: Any
    r_score: float

    class Config:
        extra = 'forbid'
        arbitrary_types_allowed = True

    def compress_documents(
        self,
        documents: Sequence[Document],
        query: str,
        callbacks: Callbacks | None = None,
    ) -> Sequence[Document]:
        """Compress retrieved documents given the query context."""
        return []

    async def acompress_documents(
        self,
        documents: Sequence[Document],
        query: str,
        callbacks: Callbacks | None = None,
    ) -> Sequence[Document]:
        if not documents:
            return []
        reranking = self.reranking_function is not None

        scores = None
        if reranking:
            scores = await asyncio.to_thread(self.reranking_function, query, documents)
        else:
            query_embedding = await self.embedding_function(query, await Config.get('rag.embedding_query_prefix'))
            doc_texts = [doc.page_content for doc in documents]
            document_embedding = await self.embedding_function(
                doc_texts, await Config.get('rag.embedding_content_prefix')
            )
            scores = cosine_similarity(query_embedding, document_embedding)

        if scores is not None:
            docs_with_scores = list(
                zip(
                    documents,
                    scores.tolist() if not isinstance(scores, list) else scores,
                )
            )
            if self.r_score:
                docs_with_scores = [(d, s) for d, s in docs_with_scores if s >= self.r_score]

            result = sorted(docs_with_scores, key=operator.itemgetter(1), reverse=True)
            final_results = []
            for doc, doc_score in result[: self.top_n]:
                metadata = doc.metadata
                metadata['score'] = doc_score
                doc = Document(
                    page_content=doc.page_content,
                    metadata=metadata,
                )
                final_results.append(doc)
            return final_results

        log.warning('No valid scores found, check your reranking function. Returning original documents.')
        return documents
