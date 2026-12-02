"""Catalogue complet des sources de données de Lafiya (Pages Web et Guides PDF).

Sources cibles : CDC §7.2 (OMS, WHO IRIS, OMS AFRO). Les 4 fiches IDF ont été
ajoutées par ADR-010 et ne figurent pas dans la liste du CDC ; leur maintien
est acté par ADR-017.
Contient 11 pages web officielles et 24 guides cliniques complets en PDF
(4 PDF retirés le 2026-11-19, voir ADR-015 ; 12 retirés et 10 ajoutés le
2026-12-01, voir ADR-023).

Le statut de validation médicale n'est pas porté par ce catalogue : il vit
dans la collection MongoDB source_documents (CDC §7.6, §8.2, ADR-013).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class SourceEntry:
    """Définition d'une URL web à scraper."""

    url: str
    source: str
    topic: str
    language: str = "fr"
    content_selector: str = ""
    forced_title: str = ""


@dataclass(frozen=True)
class PdfSourceEntry:
    """Définition d'un guide officiel PDF à télécharger."""

    filename: str
    description: str
    topic: str
    language: str
    handle: str = ""
    direct_url: str = ""


# ------------------------------------------------------------------ Pages Web (11 sources validées)
SOURCES: list[SourceEntry] = [
    # OMS Global
    SourceEntry(
        url="https://www.who.int/fr/news-room/fact-sheets/detail/diabetes",
        source="who",
        topic="diabete",
        content_selector="div.sf-detail-body-wrapper",
        forced_title="Diabète — Aide-mémoire OMS",
    ),
    SourceEntry(
        url="https://www.who.int/fr/news-room/fact-sheets/detail/hypertension",
        source="who",
        topic="hta",
        content_selector="div.sf-detail-body-wrapper",
        forced_title="Hypertension artérielle — Aide-mémoire OMS",
    ),
    SourceEntry(
        url="https://www.who.int/fr/news-room/fact-sheets/detail/obesity-and-overweight",
        source="who",
        topic="general",
        content_selector="div.sf-detail-body-wrapper",
        forced_title="Obésité et surpoids — Aide-mémoire OMS",
    ),
    SourceEntry(
        url="https://www.who.int/fr/news-room/fact-sheets/detail/cardiovascular-diseases-(cvds)",
        source="who",
        topic="hta",
        content_selector="div.sf-detail-body-wrapper",
        forced_title="Maladies cardiovasculaires — Aide-mémoire OMS",
    ),
    # OMS AFRO
    SourceEntry(
        url="https://www.afro.who.int/fr/health-topics/diabetes",
        source="who_afro",
        topic="diabete",
        # Texte servi en anglais malgré l'URL /fr/ (ADR-023)
        language="en",
        forced_title="Diabète — OMS Afrique",
    ),
    SourceEntry(
        url="https://www.afro.who.int/fr/health-topics/cardiovascular-diseases",
        source="who_afro",
        topic="hta",
        # Texte servi en anglais malgré l'URL /fr/ (ADR-023)
        language="en",
        forced_title="Maladies cardiovasculaires — OMS Afrique",
    ),
    SourceEntry(
        url="https://www.afro.who.int/fr/health-topics/noncommunicable-diseases",
        source="who_afro",
        topic="general",
        # Texte servi en anglais malgré l'URL /fr/ (ADR-023)
        language="en",
        forced_title="Maladies non transmissibles — OMS Afrique",
    ),
    # IDF (Fédération Internationale du Diabète)
    SourceEntry(
        url="https://idf.org/about-diabetes/what-is-diabetes/",
        source="idf",
        topic="diabete",
        language="en",
        forced_title="What is diabetes — IDF",
    ),
    SourceEntry(
        url="https://idf.org/about-diabetes/diabetes-complications/",
        source="idf",
        topic="diabete",
        language="en",
        forced_title="Diabetes complications — IDF",
    ),
    SourceEntry(
        url="https://idf.org/about-diabetes/type-2-diabetes/",
        source="idf",
        topic="diabete",
        language="en",
        forced_title="Type 2 diabetes — IDF",
    ),
    SourceEntry(
        url="https://idf.org/about-diabetes/diabetes-prevention/",
        source="idf",
        topic="diabete",
        language="en",
        forced_title="Diabetes prevention — IDF",
    ),
]

# ---------------------------------------------------------------- Guides Officiels PDF (24 guides)
# Handles vérifiés le 2026-12-01 contre le titre IRIS et le contenu du fichier
# (ADR-023). language est la langue réelle du texte, pas celle du titre.
PDF_SOURCES: list[PdfSourceEntry] = [
    # 1. Prise en charge & Diagnostic HTA / MCV (HEARTS & OMS)
    PdfSourceEntry(
        filename="OMS_Lignes_directrices_traitement_hypertension_adulte_2021_FR.pdf",
        description="Lignes directrices OMS pour le traitement pharmacologique de l'hypertension",
        topic="hta",
        language="fr",
        handle="10665/364487",
    ),
    PdfSourceEntry(
        filename="WHO_Guideline_Pharmacological_Treatment_Hypertension_Adults.pdf",
        description="WHO Global Guideline: Pharmacological treatment of hypertension in adults",
        topic="hta",
        language="en",
        handle="10665/344424",
    ),
    PdfSourceEntry(
        filename="OMS_HEARTS_Paquet_Technique_2016.pdf",
        description=(
            "HEARTS : paquet technique pour la prise en charge des maladies "
            "cardiovasculaires en soins de santé primaires"
        ),
        topic="hta",
        language="en",
        handle="10665/252661",
    ),
    PdfSourceEntry(
        filename="OMS_HEARTS_Prise_En_Charge_MCV_Evaluation_Risque.pdf",
        description="HEARTS : Prise en charge des maladies cardiovasculaires fondée sur le risque",
        topic="hta",
        language="en",
        handle="10665/333221",
    ),
    PdfSourceEntry(
        filename="OMS_HEARTS_Protocoles_Traitement_Donnees_Probantes.pdf",
        description="HEARTS : Protocoles de traitement fondés sur des données probantes",
        topic="hta",
        language="en",
        handle="10665/260421",
    ),
    PdfSourceEntry(
        filename="OMS_HEARTS_Acces_Medicaments_Technologies_FR.pdf",
        description=(
            "HEARTS : accès aux médicaments essentiels et aux technologies de santé de base"
        ),
        topic="hta",
        language="fr",
        handle="10665/311255",
    ),
    PdfSourceEntry(
        filename="OMS_HEARTS_Conseils_Mode_De_Vie_Sain.pdf",
        description="HEARTS : conseils pour un mode de vie sain",
        topic="hta",
        language="en",
        handle="10665/260422",
    ),
    PdfSourceEntry(
        filename="OMS_HEARTS_Systemes_Suivi_Clinique.pdf",
        description="HEARTS : Systèmes de suivi clinique pour les soins primaires",
        topic="hta",
        language="en",
        handle="10665/260423",
    ),
    PdfSourceEntry(
        filename="OMS_HEARTS_Soins_Dispenses_En_Equipe.pdf",
        description="HEARTS : Soins cardiovasculaires dispensés en équipe",
        topic="hta",
        language="en",
        handle="10665/260424",
    ),
    # 2. Diabète & Soins de santé primaires
    PdfSourceEntry(
        filename="OMS_Rapport_Mondial_Diabete.pdf",
        description="Rapport mondial de référence sur le diabète de l'OMS",
        topic="diabete",
        language="en",
        handle="10665/204871",
    ),
    PdfSourceEntry(
        filename="OMS_HEARTS_D_Protocoles_Cliniques_Diabete_FR.pdf",
        description="HEARTS-D : Protocoles cliniques pour le diabète en soins primaires",
        topic="diabete",
        language="en",
        handle="10665/331710",
    ),
    PdfSourceEntry(
        filename="OMS_Suivi_Mondial_Diabete_Orientations_2024.pdf",
        description=(
            "Orientations OMS sur le suivi mondial de la prévention et de la lutte "
            "contre le diabète"
        ),
        topic="diabete",
        language="en",
        handle="10665/379529",
    ),
    PdfSourceEntry(
        filename="OMS_AFRO_Cadre_Pacte_Mondial_Diabete_2024.pdf",
        description=(
            "Cadre de mise en œuvre du Pacte mondial contre le diabète dans la Région "
            "africaine (OMS AFRO)"
        ),
        topic="diabete",
        language="en",
        handle="10665/378845",
    ),
    # 3. Nutrition, Sel & Lipides
    PdfSourceEntry(
        filename="OMS_Directives_Apport_Sodium_Resume_FR.pdf",
        description=(
            "Directives OMS : apport en sodium chez l'adulte et chez l'enfant "
            "(résumé d'orientation)"
        ),
        topic="hta",
        language="fr",
        handle="10665/85223",
    ),
    PdfSourceEntry(
        filename="OMS_Apport_Graisses_Totales_Resume_FR.pdf",
        description=(
            "Apport en graisses totales pour la prévention de la prise de poids excessive "
            "chez l'adulte et l'enfant (résumé de la ligne directrice OMS)"
        ),
        topic="general",
        language="fr",
        handle="10665/375576",
    ),
    # 4. Activité physique & Sédentarité
    PdfSourceEntry(
        filename="OMS_Lignes_directrices_Activite_Physique_Sedentarite_FR.pdf",
        description=(
            "Lignes directrices OMS sur l'activité physique et la sédentarité : "
            "en un coup d'œil (version anglaise)"
        ),
        topic="general",
        language="en",
        handle="10665/337001",
    ),
    PdfSourceEntry(
        filename="OMS_Lignes_Directrices_Activite_Physique_Coup_Oeil.pdf",
        description="Lignes directrices OMS sur l'activité physique : en un coup d'œil",
        topic="general",
        language="fr",
        handle="10665/337003",
    ),
    PdfSourceEntry(
        filename="OMS_Promouvoir_Activite_Physique_Soins_Primaires_Boite_Outils.pdf",
        description=(
            "Promouvoir l'activité physique dans les soins de santé primaires : boîte à outils"
        ),
        topic="general",
        language="en",
        handle="10665/350835",
    ),
    # 5. Obésité & Surpoids
    PdfSourceEntry(
        filename="OMS_Rapport_Technique_Prevention_Prise_En_Charge_Obesite.pdf",
        description="Rapport technique OMS : Prévention et prise en charge de l'obésité",
        topic="general",
        language="en",
        handle="10665/42330",
    ),
    PdfSourceEntry(
        filename="OMS_Rapport_Commission_Mettre_Fin_Obesite_Enfant.pdf",
        description="Rapport de la Commission pour mettre fin à l'obésité de l'enfant",
        topic="general",
        language="en",
        handle="10665/204176",
    ),
    # 6. Spécificités Afrique & Soins primaires en ressources limitées
    PdfSourceEntry(
        filename="OMS_AFRO_Maladies_Cardiovasculaires_Region_Africaine_2005_FR.pdf",
        description=(
            "Les maladies cardiovasculaires dans la Région africaine : situation actuelle "
            "et perspectives (OMS AFRO, 2005)"
        ),
        topic="hta",
        language="fr",
        handle="10665/77952",
    ),
    PdfSourceEntry(
        filename="OMS_AFRO_Evaluation_Prise_En_Charge_Hypertension_FR.pdf",
        description=(
            "Les effets de la COVID-19 sur les personnes atteintes d'hypertension (OMS AFRO, 2021)"
        ),
        topic="hta",
        language="fr",
        handle="10665/340308",
    ),
    PdfSourceEntry(
        filename="OMS_Bulletin_Hypertension_Afrique_Noire_1978_FR.pdf",
        description="L'hypertension artérielle en Afrique noire (Bulletin de l'OMS, 1978)",
        topic="hta",
        language="fr",
        handle="10665/261798",
    ),
    PdfSourceEntry(
        filename="WHO_PEN_Interventions_Essentielles_2020.pdf",
        description=(
            "WHO PEN : interventions essentielles contre les maladies non transmissibles "
            "en soins de santé primaires (2020)"
        ),
        topic="general",
        language="en",
        handle="10665/334186",
    ),
]
