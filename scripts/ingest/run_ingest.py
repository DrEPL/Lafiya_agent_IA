"""Orchestrateur principal du pipeline d'ingestion RAG Lafiya.

Exécution :
    .venv\\Scripts\\python.exe -m scripts.ingest.run_ingest [OPTIONS]

Étapes :
    1. Scraping des 11 sources web officielles (httpx + BeautifulSoup)
    2. Extraction du texte des PDF OMS du catalogue (pdfplumber → pypdf fallback)
    3. Découpage en chunks (512 tokens, overlap 64, préservation paragraphes)
    4. Embedding (Ollama nomic-embed-text en dev / Voyage AI voyage-4 en prod, ADR-016)
    5. Indexation dans Qdrant (local Docker en dev / Qdrant Cloud en prod)
    6. Traçabilité MongoDB : source_documents, ingestion_runs, logs (ADR-013)
    7. Recopie des statuts de source_documents dans Qdrant (ADR-027)

Le statut de validation de chaque document est lu dans source_documents avant
le chunking : MongoDB doit être joignable (sauf en --dry-run).

Options CLI :
    --web-only      Traite uniquement les sources web (pas les PDF)
    --pdf-only      Traite uniquement les PDF (pas les sources web)
    --skip-scrape   Charge scraped_docs.json existant (évite le re-scraping)
    --skip-extract  Charge extracted_docs.json existant (évite la re-extraction PDF)
    --dry-run       Arrête avant l'embedding (chunking uniquement, sans MongoDB)

Les fichiers scraped_docs.json et extracted_docs.json sont des caches de texte
extrait (options --skip-*), pas des journaux.

Conformité CDC §6.1, §6.3, §6.4 : contenus de prévention uniquement,
pas de génération de texte médical, sources officielles vérifiées.
"""

import argparse
import asyncio
import dataclasses
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

# --- Bootstrap : ajouter la racine du projet au PYTHONPATH ---
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import get_settings  # noqa: E402
from app.models.schemas import LogSource  # noqa: E402
from scripts.ingest.chunker import (  # noqa: E402
    KnownDocument,
    TextChunk,
    chunk_documents,
    chunk_pdf_documents,
)
from scripts.ingest.embedder import embed_chunks, get_embedding_model  # noqa: E402
from scripts.ingest.language import detect_language  # noqa: E402
from scripts.ingest.pdf_extractor import (  # noqa: E402
    ExtractedDocument,
    build_source_url,
    extract_all_pdfs,
)
from scripts.ingest.scraper import ScrapedDocument, scrape_sources  # noqa: E402
from scripts.ingest.sources import PDF_SOURCES, SOURCES  # noqa: E402
from scripts.ingest.tracking import (  # noqa: E402
    DocumentSummary,
    RunReport,
    load_known_documents,
    record_ingestion,
)
from scripts.ingest.upsert import upsert_embeddings  # noqa: E402
from scripts.sync_statuses import describe, reconcile  # noqa: E402

# Configuration du logger
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("lafiya.ingest")

SCRAPED_DOCS_PATH = PROJECT_ROOT / "scripts" / "ingest" / "scraped_docs.json"
EXTRACTED_DOCS_PATH = PROJECT_ROOT / "scripts" / "ingest" / "extracted_docs.json"


# ------------------------------------------------------------------ Helpers


def _load_scraped_docs() -> list[ScrapedDocument]:
    """Charge scraped_docs.json depuis le disque.

    Le catalogue fait foi : une source retirée n'est pas réintroduite par le
    cache, et le titre, le thème et la langue viennent du catalogue (ADR-023).
    """
    if not SCRAPED_DOCS_PATH.exists():
        logger.error("Fichier introuvable : %s — lancez sans --skip-scrape", SCRAPED_DOCS_PATH)
        sys.exit(1)
    raw = json.loads(SCRAPED_DOCS_PATH.read_text(encoding="utf-8"))
    catalog = {s.url: s for s in SOURCES}
    docs: list[ScrapedDocument] = []
    for item in raw:
        entry = catalog.get(item["url"])
        if entry is None:
            continue
        doc = ScrapedDocument(**item)
        docs.append(
            dataclasses.replace(
                doc,
                topic=entry.topic,
                language=entry.language,
                title=entry.forced_title or doc.title,
            )
        )
    return docs


def _save_scraped_docs(docs: list[ScrapedDocument]) -> None:
    SCRAPED_DOCS_PATH.write_text(
        json.dumps([dataclasses.asdict(d) for d in docs], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    logger.info("Documents web sauvegardés : %s", SCRAPED_DOCS_PATH)


def _save_extracted_docs(docs: list[ExtractedDocument]) -> None:
    EXTRACTED_DOCS_PATH.write_text(
        json.dumps([dataclasses.asdict(d) for d in docs], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    logger.info("Documents PDF sauvegardés : %s", EXTRACTED_DOCS_PATH)


def _load_extracted_docs() -> list[ExtractedDocument]:
    """Charge extracted_docs.json depuis le disque.

    Le catalogue fait foi : un PDF retiré n'est pas réintroduit par le cache, le
    titre, le thème et la langue viennent du catalogue, et une entrée dont le
    handle a changé est ignorée, son texte étant celui de l'ancien fichier (ADR-023).
    """
    if not EXTRACTED_DOCS_PATH.exists():
        logger.error("Fichier introuvable : %s — lancez sans --skip-extract", EXTRACTED_DOCS_PATH)
        sys.exit(1)
    raw = json.loads(EXTRACTED_DOCS_PATH.read_text(encoding="utf-8"))
    catalog = {p.filename: p for p in PDF_SOURCES}
    docs: list[ExtractedDocument] = []
    for item in raw:
        entry = catalog.get(item["filename"])
        if entry is None:
            continue
        doc = ExtractedDocument(**item)
        if doc.source_url != build_source_url(entry):
            logger.warning(
                "Cache périmé pour %s (source modifiée) : relancer sans --skip-extract",
                doc.filename,
            )
            continue
        docs.append(
            dataclasses.replace(
                doc, title=entry.description, topic=entry.topic, language=entry.language
            )
        )
    return docs


def _keep_declared_language[D: (ScrapedDocument, ExtractedDocument)](
    docs: list[D], report: RunReport
) -> list[D]:
    """Écarte les documents dont la langue détectée diffère de la langue déclarée.

    Un tel écart révèle une erreur de source (ADR-023) : le document n'est ni
    découpé ni indexé, et l'écart est consigné dans le rapport d'exécution.
    """
    kept: list[D] = []
    for doc in docs:
        detected = detect_language(doc.text)
        if detected is not None and detected != doc.language:
            key = doc.url if isinstance(doc, ScrapedDocument) else doc.filename
            logger.error(
                "Langue détectée %s au lieu de %s : %s écarté", detected, doc.language, key
            )
            report.failures.append(
                f"{key} : langue détectée {detected}, déclarée {doc.language} (non indexé)"
            )
            continue
        kept.append(doc)
    return kept


def _reconcile_statuses() -> None:
    """Recopie les statuts de source_documents dans Qdrant (ADR-027).

    Couvre une décision prise pendant l'exécution, que les chunks écrits avec
    les statuts lus au départ ne reflètent pas. Un échec est journalisé sans
    interrompre le pipeline : scripts.sync_statuses permet de relancer.
    """
    try:
        sync = asyncio.run(reconcile(LogSource.SCRAPER))
    except Exception as exc:
        logger.error("Réconciliation des statuts impossible : %s: %s", type(exc).__name__, exc)
        return
    if sync.failed:
        logger.error("%s Relancer : python -m scripts.sync_statuses", describe(sync))
    else:
        logger.info(describe(sync))


# ------------------------------------------------------------------ Main


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Pipeline d'ingestion RAG Lafiya (web + PDF → Qdrant)"
    )
    parser.add_argument("--web-only", action="store_true", help="Traite uniquement les sources web")
    parser.add_argument("--pdf-only", action="store_true", help="Traite uniquement les PDF")
    parser.add_argument(
        "--skip-scrape",
        action="store_true",
        help="Charge scraped_docs.json existant sans re-scraper",
    )
    parser.add_argument(
        "--skip-extract",
        action="store_true",
        help="Charge extracted_docs.json existant sans re-extraire les PDF",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Arrête avant l'embedding (chunking uniquement)",
    )
    return parser.parse_args()


def _summarize(
    all_chunks: list[TextChunk],
    indexed_ids: set[str],
    report: RunReport,
) -> list[DocumentSummary]:
    """Regroupe les chunks par document et consigne les chunks non indexés."""
    by_document: dict[str, list[TextChunk]] = {}
    for chunk in all_chunks:
        by_document.setdefault(chunk.document_id, []).append(chunk)

    summaries: list[DocumentSummary] = []
    for document_id, chunks in by_document.items():
        indexed = sum(1 for c in chunks if c.chunk_id in indexed_ids)
        if indexed < len(chunks):
            report.failures.append(
                f"{document_id} : {len(chunks) - indexed}/{len(chunks)} chunks non indexés"
            )
        first = chunks[0]
        summaries.append(
            DocumentSummary(
                source_url=document_id,
                title=first.title,
                language=first.language,
                document_hash=first.document_hash,
                chunk_count=indexed,
            )
        )
    return summaries


def main() -> None:
    args = parse_args()
    started_at = datetime.now(UTC)

    # Configuration lue dans .env via pydantic-settings (comme l'application)
    settings = get_settings()
    embedding_provider = settings.EMBEDDING_PROVIDER
    qdrant_url = settings.QDRANT_LOCAL_URL or settings.QDRANT_URL
    qdrant_api_key = settings.QDRANT_API_KEY
    qdrant_collection = settings.QDRANT_COLLECTION

    logger.info("=== Démarrage du pipeline d'ingestion RAG Lafiya ===")
    logger.info("Provider embedding : %s", embedding_provider)
    logger.info("Qdrant             : %s", qdrant_url)
    logger.info("Collection cible   : %s", qdrant_collection)

    # Statuts de validation (MongoDB source_documents) : vérifie aussi la
    # connexion avant les étapes longues
    known_documents: dict[str, KnownDocument] = {}
    if not args.dry_run:
        known_documents = load_known_documents()
        logger.info("Documents connus dans source_documents : %d", len(known_documents))

    report = RunReport(
        started_at=started_at,
        mode="full",
        embedding_provider=embedding_provider,
        embedding_model=get_embedding_model(),
        collection=qdrant_collection,
    )
    all_chunks: list[TextChunk] = []
    indexed_ids: set[str] = set()
    scraped_count = 0
    pdf_count = 0
    now_iso = started_at.isoformat()

    try:
        # ------------------------------------------------------------ Étape 1 : Web
        if not args.pdf_only:
            logger.info("\n--- Étape 1 : Sources web ---")
            if args.skip_scrape:
                logger.info("Chargement depuis %s (--skip-scrape actif)", SCRAPED_DOCS_PATH)
                web_docs = _load_scraped_docs()
            else:
                web_docs = scrape_sources(SOURCES, delay_seconds=1.5)
                _save_scraped_docs(web_docs)

            scraped_count = len(web_docs)
            logger.info("Documents web : %d/%d", scraped_count, len(SOURCES))
            scraped_urls = {d.url for d in web_docs}
            report.failures.extend(
                f"{s.url} : page non récupérée" for s in SOURCES if s.url not in scraped_urls
            )
            web_docs = _keep_declared_language(web_docs, report)

            if web_docs:
                logger.info("\n--- Étape 2a : Chunking web ---")
                web_chunks = chunk_documents(web_docs, known_documents)
                all_chunks.extend(web_chunks)
                logger.info("Chunks web : %d", len(web_chunks))

        # ------------------------------------------------------------ Étape 2 : PDF
        if not args.web_only:
            logger.info("\n--- Étape 1b : Extraction PDF ---")
            if args.skip_extract:
                logger.info("Chargement depuis %s (--skip-extract actif)", EXTRACTED_DOCS_PATH)
                pdf_docs = _load_extracted_docs()
            else:
                pdf_docs = extract_all_pdfs(save_to_disk=True)
                _save_extracted_docs(pdf_docs)

            pdf_count = len(pdf_docs)
            logger.info("PDFs extraits : %d/%d", pdf_count, len(PDF_SOURCES))
            extracted_files = {d.filename for d in pdf_docs}
            report.failures.extend(
                f"{p.filename} : extraction PDF absente ou insuffisante"
                for p in PDF_SOURCES
                if p.filename not in extracted_files
            )
            pdf_docs = _keep_declared_language(pdf_docs, report)

            if pdf_docs:
                logger.info("\n--- Étape 2b : Chunking PDF ---")
                pdf_chunks = chunk_pdf_documents(
                    pdf_docs, scraped_at=now_iso, known_documents=known_documents
                )
                all_chunks.extend(pdf_chunks)
                logger.info("Chunks PDF : %d", len(pdf_chunks))

        # ------------------------------------------------------------ Bilan chunking
        logger.info("\n--- Bilan chunking ---")
        logger.info("Total chunks : %d (web + PDF)", len(all_chunks))

        if not all_chunks:
            report.failures.append("Aucun chunk produit")
            logger.error("Aucun chunk produit. Pipeline interrompu.")
            sys.exit(1)

        if args.dry_run:
            logger.info("--dry-run actif : arrêt avant l'embedding.")
            return

        # ------------------------------------------------------------ Étape 3 : Embedding
        logger.info("\n--- Étape 3 : Embedding ---")
        embedded = embed_chunks(all_chunks)
        logger.info("Vecteurs générés : %d/%d", len(embedded), len(all_chunks))

        if not embedded:
            report.failures.append("Aucun vecteur généré")
            logger.error("Aucun vecteur généré. Pipeline interrompu.")
            sys.exit(1)

        # ------------------------------------------------------------ Étape 4 : Qdrant
        logger.info("\n--- Étape 4 : Indexation Qdrant ---")
        report.chunks_added = upsert_embeddings(
            embedded,
            qdrant_url=qdrant_url,
            qdrant_api_key=qdrant_api_key,
            collection_name=qdrant_collection,
            replace_document_ids={chunk.document_id for chunk in all_chunks},
        )
        indexed_ids = {chunk.chunk_id for chunk, _ in embedded}

    except Exception as exc:
        report.failures.append(f"Erreur pipeline : {type(exc).__name__}: {exc}")
        raise

    finally:
        # ------------------------------------------------------------ Étape 5 : Traçabilité
        if not args.dry_run:
            summaries = _summarize(all_chunks, indexed_ids, report)
            report.documents_processed = len(summaries)
            report.chunks_total = len(all_chunks)
            new_documents = record_ingestion(report, summaries)
            _reconcile_statuses()

            elapsed = (datetime.now(UTC) - started_at).total_seconds()
            logger.info("\n=== Pipeline terminé en %.1f secondes ===", elapsed)
            logger.info("Documents web    : %d", scraped_count)
            logger.info("Documents PDF    : %d", pdf_count)
            logger.info("Nouveaux docs    : %d", new_documents)
            logger.info("Chunks totaux    : %d", len(all_chunks))
            logger.info("Points Qdrant    : %d", report.chunks_added)
            logger.info("Échecs           : %d", len(report.failures))
            logger.info("Rapport          : MongoDB, collection ingestion_runs")


if __name__ == "__main__":
    main()
