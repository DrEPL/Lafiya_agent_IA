"""Garde-fous du corpus (ADR-023) : choix du fichier IRIS, langue, caches, catalogue."""

import dataclasses
import json
from datetime import UTC, datetime

import pytest

from scripts.ingest import run_ingest
from scripts.ingest.language import detect_language
from scripts.ingest.pdf_extractor import ExtractedDocument, build_source_url
from scripts.ingest.scraper import ScrapedDocument, select_bitstream
from scripts.ingest.sources import PDF_SOURCES, SOURCES
from scripts.ingest.tracking import RunReport

FRENCH = (
    "Le diabète est une maladie chronique qui se déclare lorsque le pancréas ne produit pas "
    "suffisamment d'insuline. Les personnes qui sont atteintes doivent être suivies dans "
    "les centres de santé, avec des examens réguliers pour leur glycémie. "
) * 8
ENGLISH = (
    "Diabetes is a chronic disease that occurs when the pancreas does not produce enough "
    "insulin. People with diabetes are at higher risk, and the treatment of this condition "
    "is based on diet, physical activity and medicines from the health system. "
) * 8
SPANISH = (
    "La diabetes es una enfermedad crónica que aparece cuando el páncreas no produce "
    "insulina suficiente. Los pacientes y las familias necesitan apoyo para controlar sus "
    "niveles de glucosa, con más actividad física y una dieta sana por el bien de todos. "
) * 8
RUSSIAN = (
    "Сахарный диабет является хроническим заболеванием, которое возникает, когда "
    "поджелудочная железа не вырабатывает достаточно инсулина. "
) * 8

# Handles des 12 documents retirés le 2026-12-01 : ils ne doivent pas revenir
WITHDRAWN_HANDLES = {
    "10665/341696",
    "10665/327771",
    "10665/329868",
    "10665/329869",
    "10665/375525",
    "10665/348633",
    "10665/85224",
    "10665/341135",
    "10665/351348",
    "10665/119934",
    "10665/254425",
    "10665/334181",
}


def bitstream(name: str) -> dict:
    return {"name": name, "_links": {"content": {"href": f"https://iris.example/{name}"}}}


def report() -> RunReport:
    return RunReport(
        started_at=datetime.now(UTC),
        mode="full",
        embedding_provider="test",
        embedding_model="test",
        collection="test",
    )


# ------------------------------------------------------------------ Choix du fichier IRIS


def test_select_bitstream_prefers_declared_language() -> None:
    files = [bitstream("9789240014886-eng.pdf"), bitstream("9789240014862-fre.pdf")]
    assert select_bitstream(files, "fr")["name"] == "9789240014862-fre.pdf"
    assert select_bitstream(files, "en")["name"] == "9789240014886-eng.pdf"


@pytest.mark.parametrize(
    "names",
    [
        ["WHO_NMH_NHD_13.2_spa.pdf"],  # résumé sodium en espagnol, retenu à tort avant ADR-023
        ["9789240001367-eng.pdf"],  # anglais seulement
        ["9789240005525-ara.pdf", "9789240013452-rus.pdf"],
    ],
)
def test_select_bitstream_never_takes_another_language(names: list[str]) -> None:
    assert select_bitstream([bitstream(name) for name in names], "fr") is None


def test_select_bitstream_falls_back_to_unmarked_file() -> None:
    assert select_bitstream([bitstream("WHO_TRS_894.pdf")], "en")["name"] == "WHO_TRS_894.pdf"
    files = [bitstream("PMC2395681.pdf"), bitstream("AFR-RC-55-12-fre.pdf")]
    assert select_bitstream(files, "fr")["name"] == "AFR-RC-55-12-fre.pdf"


def test_select_bitstream_ignores_non_pdf_files() -> None:
    files = [bitstream("annexe-fre.docx"), bitstream("rapport-fre.pdf")]
    assert select_bitstream(files, "fr")["name"] == "rapport-fre.pdf"


# ------------------------------------------------------------------ Langue


@pytest.mark.parametrize(
    ("text", "expected"),
    [(FRENCH, "fr"), (ENGLISH, "en"), (SPANISH, "es"), (RUSSIAN, "other")],
)
def test_detect_language(text: str, expected: str) -> None:
    assert detect_language(text) == expected


def test_detect_language_undetermined_on_short_text() -> None:
    assert detect_language("Diabète et hypertension.") is None


def test_keep_declared_language_drops_mismatch() -> None:
    run = report()
    docs = [
        ExtractedDocument("a.pdf", "A", "u/a", "hta", "fr", "pdf", FRENCH, len(FRENCH), "x"),
        ExtractedDocument("b.pdf", "B", "u/b", "hta", "fr", "pdf", SPANISH, len(SPANISH), "x"),
        ExtractedDocument("c.pdf", "C", "u/c", "hta", "fr", "pdf", "Court.", 6, "x"),
    ]
    kept = run_ingest._keep_declared_language(docs, run)
    assert [doc.filename for doc in kept] == ["a.pdf", "c.pdf"]
    assert run.failures == ["b.pdf : langue détectée es, déclarée fr (non indexé)"]


# ------------------------------------------------------------------ Caches


def test_extracted_cache_takes_metadata_from_catalog(tmp_path, monkeypatch) -> None:
    entry = next(p for p in PDF_SOURCES if p.handle == "10665/204871")  # rapport mondial
    current = ExtractedDocument(
        filename=entry.filename,
        title="Ancien titre",
        source_url=build_source_url(entry),
        topic="ancien",
        language="fr",
        doc_type="pdf",
        text=ENGLISH,
        char_count=len(ENGLISH),
        extraction_method="pdfplumber",
    )
    stale = dataclasses.replace(
        current,
        filename=next(p for p in PDF_SOURCES if p.handle == "10665/85223").filename,
        source_url="https://iris.who.int/handle/10665/85224",  # ancien handle
    )
    removed = dataclasses.replace(current, filename="OMS_HEARTS_Medicaments_Essentiels_HTA_FR.pdf")
    cache = tmp_path / "extracted_docs.json"
    cache.write_text(
        json.dumps([dataclasses.asdict(d) for d in (current, stale, removed)]), encoding="utf-8"
    )
    monkeypatch.setattr(run_ingest, "EXTRACTED_DOCS_PATH", cache)

    docs = run_ingest._load_extracted_docs()

    assert len(docs) == 1
    assert (docs[0].title, docs[0].topic, docs[0].language) == (
        entry.description,
        entry.topic,
        "en",
    )


def test_scraped_cache_takes_language_from_catalog(tmp_path, monkeypatch) -> None:
    entry = next(s for s in SOURCES if s.url.endswith("afro.who.int/fr/health-topics/diabetes"))
    cached = ScrapedDocument(
        url=entry.url,
        source="who_afro",
        topic="diabete",
        language="fr",
        title="Diabetes | WHO Africa",
        text=ENGLISH,
        scraped_at="2026-11-18",
    )
    cache = tmp_path / "scraped_docs.json"
    cache.write_text(json.dumps([dataclasses.asdict(cached)]), encoding="utf-8")
    monkeypatch.setattr(run_ingest, "SCRAPED_DOCS_PATH", cache)

    [doc] = run_ingest._load_scraped_docs()

    assert (doc.language, doc.title) == ("en", entry.forced_title)


# ------------------------------------------------------------------ Catalogue


def test_catalog_is_consistent() -> None:
    filenames = [p.filename for p in PDF_SOURCES]
    handles = [p.handle for p in PDF_SOURCES if p.handle]
    assert len(set(filenames)) == len(filenames)
    assert len(set(handles)) == len(handles)
    assert {p.language for p in PDF_SOURCES} | {s.language for s in SOURCES} <= {"fr", "en"}
    assert not WITHDRAWN_HANDLES & set(handles)
