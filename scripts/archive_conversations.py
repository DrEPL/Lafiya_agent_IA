"""Archivage de l'historique des conversations plus ancien que CONVERSATION_ARCHIVE_DAYS (ADR-024).

Rien n'est supprimé : les messages passent à l'état « archived », restent en
base et ne sont plus relus par l'agent. L'archivage demande la confirmation
d'un administrateur.
- Sans --apply : compte les messages actifs et les utilisateurs concernés,
  sans rien modifier.
- Avec --apply : l'administrateur retape le nombre de messages annoncé ;
  l'archivage a lieu seulement s'il correspond, puis un événement
  conversation_archived (sans texte) est consigné dans logs.

Usage :
    .venv\\Scripts\\python.exe -m scripts.archive_conversations
    .venv\\Scripts\\python.exe -m scripts.archive_conversations --apply
Option : --days N (par défaut CONVERSATION_ARCHIVE_DAYS).
"""

import argparse
import asyncio
from datetime import timedelta

from beanie import init_beanie
from pymongo import AsyncMongoClient

from app.core.config import get_settings
from app.models.schemas import (
    ArchiveReason,
    ConversationTurn,
    LogEntry,
    LogLevel,
    LogSource,
    TurnState,
    utcnow,
)


def parse_args() -> argparse.Namespace:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Archivage de l'historique des conversations")
    parser.add_argument(
        "--days",
        type=int,
        default=settings.CONVERSATION_ARCHIVE_DAYS,
        help="âge minimal, en jours, des messages à archiver",
    )
    parser.add_argument("--apply", action="store_true", help="archiver après confirmation")
    args = parser.parse_args()
    if args.days < 1:
        parser.error("--days doit valoir au moins 1")
    return args


async def main(days: int, apply: bool) -> None:
    settings = get_settings()
    client: AsyncMongoClient = AsyncMongoClient(settings.MONGODB_URI)
    try:
        await init_beanie(
            database=client[settings.MONGODB_DB], document_models=[ConversationTurn, LogEntry]
        )
        cutoff = utcnow() - timedelta(days=days)
        query = ConversationTurn.find(
            ConversationTurn.created_at < cutoff,
            ConversationTurn.state != TurnState.ARCHIVED,
        )
        count = await query.count()
        users = len(
            await ConversationTurn.get_pymongo_collection().distinct(
                "user_hash",
                {"created_at": {"$lt": cutoff}, "state": {"$ne": TurnState.ARCHIVED.value}},
            )
        )
        print(f"Messages actifs de plus de {days} jours : {count}, pour {users} utilisateur(s).")
        if count == 0 or not apply:
            if count and not apply:
                print("Aucun archivage (relancer avec --apply pour archiver).")
            return

        answer = input(f"Pour confirmer, tapez le nombre de messages à archiver ({count}) : ")
        if answer.strip() != str(count):
            print("Confirmation incorrecte : aucun archivage.")
            return
        result = await query.update(
            {
                "$set": {
                    "state": TurnState.ARCHIVED,
                    "archived_at": utcnow(),
                    "archive_reason": ArchiveReason.RETENTION,
                }
            }
        )
        archived = result.modified_count if result else 0
        await LogEntry(
            level=LogLevel.WARNING,
            source=LogSource.SCHEDULER,
            event="conversation_archived",
            detail={
                "reason": ArchiveReason.RETENTION.value,
                "older_than_days": days,
                "archived": archived,
                "users": users,
            },
        ).insert()
        print(f"Archivés : {archived} messages.")
    finally:
        await client.close()


if __name__ == "__main__":
    arguments = parse_args()
    asyncio.run(main(arguments.days, arguments.apply))
