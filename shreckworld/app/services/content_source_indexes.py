"""Reproject imported SQL embeddings into the destination Qdrant collection."""
from datetime import datetime, timezone
from sqlalchemy import select
from app.models.document import ShreckWorldDocument
from app.models.shreckworld import ShreckWorldLibraryItem, ShreckWorldDocumentChunk
from app.repositories.source_scope import OntologyScope
from app.services.embedding import get_embedder
from app.repositories.documents import BOOK_MAP_EMBEDDING_VERSION
from shreckdoc.pipeline import EMBEDDING_VERSION
from app.services.retrieval_index import upsert_item_chunks


def restore(session, job, progress):
    report=dict(job.report or {})
    indexed = [row for kind in ("narrative","books") for row in report.get(kind,[])
               if row.get("index_documents")]
    if not indexed:
        return
    progress(94, "Restoring book search indexes")
    try:
        embedder=get_embedder()
        configured=str(embedder.ensure_ready()["fingerprint"])
    except Exception:
        configured=None
    results=[]
    for record in indexed:
        item=session.get(ShreckWorldLibraryItem,record["destination_id"])
        if item is None or item.ontology_id != job.ontology_id:
            raise ValueError("Imported source disappeared before index restoration")
        for document_id in record["index_documents"]:
            doc=session.get(ShreckWorldDocument,document_id)
            if doc is None or doc.library_item_id!=item.id or not doc.is_active or doc.source_sha256!=item.source_sha256:
                raise ValueError("Imported document changed before index restoration")
            base={"source":record["label"],"document_id":doc.id}
            if configured is None:
                item.index_status="unindexed"
                item.index_error="Imported embeddings preserved; destination encoder unavailable. Retry indexing."
                results.append({**base,"status":"encoder unavailable"})
                continue
            if doc.embedding_fingerprint!=configured or doc.embedding_dimension!=embedder.settings.embedding_dimension or doc.embedding_version not in (
                    BOOK_MAP_EMBEDDING_VERSION, EMBEDDING_VERSION, "pymupdf-e5-context-v2"):
                item.index_status="unindexed"
                item.index_error="Imported embeddings use a different model or recipe; reindex required."
                # New indexing job is created only once by the normal lifecycle.
                if not item.authored and item.embedding_status not in ("queued","embedding"):
                    from app.api.routers.shreckworlds import start_indexing
                    try:
                        indexing=start_indexing(OntologyScope(job.ontology_id,""),item.id,session)
                        results.append({**base,"status":"reindex queued","indexing_job_id":indexing.id})
                    except Exception:
                        session.rollback()
                        results.append({**base,"status":"reindex required"})
                else:
                    results.append({**base,"status":"reindex queued" if item.embedding_status in ("queued","embedding") else "reindex required"})
                continue
            chunks=list(session.scalars(select(ShreckWorldDocumentChunk).where(
                ShreckWorldDocumentChunk.document_id==doc.id, ShreckWorldDocumentChunk.library_item_id==item.id,
                ShreckWorldDocumentChunk.chunk_role=="child")))
            if not chunks:
                results.append({**base,"status":"reindex required"})
                continue
            # This operation is idempotent by newly mapped chunk IDs.
            upsert_item_chunks(item,chunks,document=doc)
            item.embedding_status,item.index_status="ready","ready"
            item.embedded_at=datetime.now(timezone.utc)
            item.embedding_error=item.index_error=None
            item.indexing_provenance={"strategy":"portable_import","embedding_version":doc.embedding_version,
                "embedding_model":doc.embedding_model,"parser_name":doc.parser_name,"parser_version":doc.parser_version}
            results.append({**base,"status":"restored","chunks":len(chunks)})
            session.commit()
    report["indexing"]=results
    job.report=report
    session.commit()
