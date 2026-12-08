"""Comptes des validateurs du corpus (ADR-027), réservé au responsable du projet.

Connexion par identifiant et mot de passe. Le mot de passe est demandé deux
fois, sans s'afficher ; il n'apparaît ni dans la commande, ni dans
l'historique du terminal, ni dans les logs. Seule son empreinte scrypt est
stockée.

Usage, avec le Python du projet (.venv\\Scripts\\python.exe sous PowerShell,
.venv/Scripts/python.exe sous bash) :
    python -m scripts.reviewers list
    python -m scripts.reviewers add --username drdiop --name "Dr Diop" --role medical_referent
    python -m scripts.reviewers password --username drdiop
    python -m scripts.reviewers disable --username drdiop

Un compte créé avec l'ancienne clé d'accès se convertit en lui donnant un
identifiant : password --id <identifiant donné par list> --new-username <login>.

Rôles : medical_referent (référent médical), project_lead (responsable du
projet, dont les validations restent à relire par le référent).
Chaque modification consigne un événement dans logs, sans le mot de passe.
"""

import argparse
import asyncio
import getpass
import re

from beanie import PydanticObjectId, init_beanie
from bson.errors import InvalidId
from pymongo import AsyncMongoClient

from app.core.config import get_settings
from app.models.schemas import LogEntry, LogSource, Reviewer, ReviewerRole
from app.services.review_auth import hash_password, normalize_username, password_problem

USERNAME_PATTERN = re.compile(r"^[a-z0-9._-]{3,50}$")
LEGACY_KEY_INDEX = "key_hash_1"


def username_arg(value: str) -> str:
    username = normalize_username(value)
    if not USERNAME_PATTERN.fullmatch(username):
        raise argparse.ArgumentTypeError(
            "3 à 50 caractères : lettres minuscules, chiffres, point, tiret ou souligné"
        )
    return username


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Comptes des validateurs du corpus")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="lister les comptes")
    add = commands.add_parser("add", help="créer un compte et choisir son mot de passe")
    add.add_argument("--username", required=True, type=username_arg, help="identifiant")
    add.add_argument("--name", required=True, help="nom affiché dans l'interface")
    add.add_argument("--role", required=True, choices=[r.value for r in ReviewerRole])
    for name, text in (("password", "changer le mot de passe"), ("disable", "désactiver")):
        command = commands.add_parser(name, help=text)
        target = command.add_mutually_exclusive_group(required=True)
        target.add_argument("--username", type=username_arg, help="identifiant du compte")
        target.add_argument("--id", help="identifiant technique donné par list")
        if name == "password":
            command.add_argument(
                "--new-username",
                type=username_arg,
                help="identifiant à donner au compte (ancien compte à clé d'accès)",
            )
    return parser.parse_args()


def ask_password() -> str:
    """Mot de passe saisi deux fois, sans écho ; redemandé tant qu'il ne convient pas."""
    while True:
        password = getpass.getpass("Mot de passe : ")
        problem = password_problem(password)
        if problem:
            print(problem)
            continue
        if getpass.getpass("Confirmez le mot de passe : ") != password:
            print("Les deux saisies diffèrent.")
            continue
        return password


async def find(args: argparse.Namespace) -> Reviewer:
    if args.id:
        try:
            reviewer = await Reviewer.get(PydanticObjectId(args.id))
        except InvalidId:
            reviewer = None
    else:
        reviewer = await Reviewer.find_one(Reviewer.username == args.username)
    if reviewer is None:
        raise SystemExit("Aucun compte correspondant.")
    return reviewer


async def username_taken(username: str, reviewer: Reviewer | None = None) -> bool:
    other = await Reviewer.find_one(Reviewer.username == username)
    return other is not None and (reviewer is None or other.id != reviewer.id)


async def retire_access_keys() -> None:
    """Retire l'ancien système de clés d'accès : index unique et empreintes.

    Sans cela, l'index unique sur key_hash refuserait un deuxième compte sans clé.
    """
    collection = Reviewer.get_pymongo_collection()
    if LEGACY_KEY_INDEX in await collection.index_information():
        await collection.drop_index(LEGACY_KEY_INDEX)
        print("Ancien index des clés d'accès supprimé.")
    result = await collection.update_many(
        {"key_hash": {"$exists": True}}, {"$unset": {"key_hash": ""}}
    )
    if result.modified_count:
        print(f"Anciennes clés d'accès effacées : {result.modified_count} compte(s).")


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
        await retire_access_keys()
        if args.command == "list":
            reviewers = await Reviewer.find_all().to_list()
            if not reviewers:
                print("Aucun compte.")
            for r in reviewers:
                state = "actif" if r.active else "désactivé"
                if r.password_hash is None:
                    state += ", sans mot de passe"
                last = r.last_login_at.isoformat() if r.last_login_at else "jamais"
                login = r.username or "(sans identifiant)"
                print(
                    f"{r.id}  {login}  {r.display_name}  {r.role.value}  {state}  "
                    f"connexion : {last}"
                )
        elif args.command == "add":
            if await username_taken(args.username):
                raise SystemExit(f"L'identifiant {args.username} est déjà pris.")
            password = ask_password()
            reviewer = Reviewer(
                username=args.username,
                display_name=args.name.strip(),
                role=ReviewerRole(args.role),
                password_hash=hash_password(password),
            )
            await reviewer.insert()
            await log("reviewer_created", reviewer)
            print(
                f"Compte créé : {reviewer.username} ({reviewer.display_name}, "
                f"{reviewer.role.value})."
            )
        elif args.command == "password":
            reviewer = await find(args)
            if args.new_username:
                if await username_taken(args.new_username, reviewer):
                    raise SystemExit(f"L'identifiant {args.new_username} est déjà pris.")
                reviewer.username = args.new_username
            if reviewer.username is None:
                raise SystemExit("Ce compte n'a pas d'identifiant : ajoutez --new-username.")
            reviewer.password_hash = hash_password(ask_password())
            await reviewer.save()
            await log("reviewer_password_changed", reviewer)
            print(f"Mot de passe changé pour {reviewer.username}.")
        elif args.command == "disable":
            reviewer = await find(args)
            reviewer.active = False
            await reviewer.save()
            await log("reviewer_disabled", reviewer)
            print(f"Compte désactivé : {reviewer.display_name} ; ses sessions sont refusées.")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
