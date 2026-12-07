"""Comptes des validateurs du corpus (ADR-027), réservé au responsable du projet.

La clé d'accès est affichée une seule fois, à la création ou au remplacement :
la remettre au validateur par un canal sûr. Seul son SHA-256 est stocké. Ne
pas la coller dans un ticket, un commit ou une conversation.

Usage :
    .venv\\Scripts\\python.exe -m scripts.reviewers list
    .venv\\Scripts\\python.exe -m scripts.reviewers add --name "Dr A" --role medical_referent
    .venv\\Scripts\\python.exe -m scripts.reviewers rotate --id <identifiant>
    .venv\\Scripts\\python.exe -m scripts.reviewers disable --id <identifiant>

Rôles : medical_referent (référent médical), project_lead (responsable du
projet, dont les validations restent à relire par le référent).
Chaque modification consigne un événement dans logs, sans la clé.
"""

import argparse
import asyncio

from beanie import PydanticObjectId, init_beanie
from pymongo import AsyncMongoClient

from app.core.config import get_settings
from app.models.schemas import LogEntry, LogSource, Reviewer, ReviewerRole
from app.services.review_auth import generate_key, hash_key


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Comptes des validateurs du corpus")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="lister les comptes")
    add = commands.add_parser("add", help="créer un compte et afficher sa clé")
    add.add_argument("--name", required=True, help="nom affiché dans l'interface")
    add.add_argument("--role", required=True, choices=[r.value for r in ReviewerRole])
    for name, text in (("rotate", "remplacer la clé"), ("disable", "désactiver le compte")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--id", required=True, help="identifiant donné par list")
    return parser.parse_args()


def show_key(key: str) -> None:
    print("Clé d'accès, affichée une seule fois :")
    print(f"    {key}")
    print("La remettre au validateur par un canal sûr ; elle ne pourra pas être relue.")


async def find(reviewer_id: str) -> Reviewer:
    reviewer = await Reviewer.get(PydanticObjectId(reviewer_id))
    if reviewer is None:
        raise SystemExit(f"Aucun compte {reviewer_id}.")
    return reviewer


async def log(event: str, reviewer: Reviewer) -> None:
    await LogEntry(
        source=LogSource.REVIEW,
        event=event,
        detail={"reviewer_id": str(reviewer.id), "role": reviewer.role.value},
    ).insert()


async def main(args: argparse.Namespace) -> None:
    settings = get_settings()
    client: AsyncMongoClient = AsyncMongoClient(settings.MONGODB_URI)
    try:
        await init_beanie(
            database=client[settings.MONGODB_DB], document_models=[Reviewer, LogEntry]
        )
        if args.command == "list":
            reviewers = await Reviewer.find_all().to_list()
            if not reviewers:
                print("Aucun compte.")
            for r in reviewers:
                state = "actif" if r.active else "désactivé"
                last = r.last_login_at.isoformat() if r.last_login_at else "jamais"
                print(f"{r.id}  {r.display_name}  {r.role.value}  {state}  connexion : {last}")
        elif args.command == "add":
            key = generate_key()
            reviewer = Reviewer(
                display_name=args.name.strip(), role=ReviewerRole(args.role), key_hash=hash_key(key)
            )
            await reviewer.insert()
            await log("reviewer_created", reviewer)
            print(f"Compte créé : {reviewer.id} ({reviewer.display_name}, {reviewer.role.value}).")
            show_key(key)
        elif args.command == "rotate":
            reviewer = await find(args.id)
            key = generate_key()
            reviewer.key_hash = hash_key(key)
            await reviewer.save()
            await log("reviewer_key_rotated", reviewer)
            print(f"Clé remplacée pour {reviewer.display_name} ; l'ancienne ne fonctionne plus.")
            show_key(key)
        elif args.command == "disable":
            reviewer = await find(args.id)
            reviewer.active = False
            await reviewer.save()
            await log("reviewer_disabled", reviewer)
            print(f"Compte désactivé : {reviewer.display_name} ; ses sessions sont refusées.")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
