"""Redacted profile & chunk inspection CLI for Phase 0 evaluation.

Prints ONLY non-PII fields:
- parser_version, schema_version, profile version
- profile_json.skills count and list (raw_name -> canonical)
- chunk list (chunk_index, section, char length, embedding_model)
- objective extraction health summary (counts/flags only)

Does NOT print contact info, encrypted_contact, or raw chunk text.

Usage:
  venv/bin/python -m evals.check_profile --resume-id <UUID> --user-id <INT>
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from uuid import UUID

from sqlalchemy import func, select

from shared.eval_metrics import evaluate_profile
from talent_api.db import AsyncSessionLocal, engine
from talent_api.domain.normalization import canonical_skill
from talent_api.persistence.models import ResumeEmbedding, ResumeProfileVersion, ResumeRecord


async def _inspect(resume_id: UUID, user_id: int) -> int:
    try:
        async with AsyncSessionLocal() as session:
            record = (
                await session.execute(
                    select(ResumeRecord.id, ResumeRecord.status, ResumeRecord.complexity_route).where(
                        ResumeRecord.id == resume_id,
                        ResumeRecord.owner_user_id == user_id,
                    )
                )
            ).one_or_none()
            if record is None:
                print(
                    f"Resume not found for resume_id={resume_id} and user_id={user_id}.",
                    file=sys.stderr,
                )
                return 1

            latest_version = await session.scalar(
                select(func.max(ResumeProfileVersion.version)).where(
                    ResumeProfileVersion.resume_id == resume_id
                )
            )
            profile_row = None
            if latest_version is not None:
                profile_row = (
                    await session.execute(
                        select(
                            ResumeProfileVersion.version,
                            ResumeProfileVersion.schema_version,
                            ResumeProfileVersion.parser_version,
                            ResumeProfileVersion.profile_json,
                        ).where(
                            ResumeProfileVersion.resume_id == resume_id,
                            ResumeProfileVersion.version == latest_version,
                        )
                    )
                ).one_or_none()

            chunk_rows = (
                await session.execute(
                    select(
                        ResumeEmbedding.chunk_index,
                        ResumeEmbedding.section,
                        func.length(ResumeEmbedding.content).label("char_len"),
                        ResumeEmbedding.embedding_model,
                    )
                    .where(ResumeEmbedding.resume_id == resume_id)
                    .order_by(ResumeEmbedding.chunk_index.asc())
                )
            ).all()
    finally:
        await engine.dispose()

    print(f"=== Redacted Profile & Chunk Check: {resume_id} ===")
    print(f"Status          : {record.status}")
    print(f"Complexity route: {record.complexity_route or '-'}")

    if profile_row is None:
        print("Profile         : NOT FOUND")
    else:
        version, schema_version, parser_version, profile_json = profile_row
        profile = profile_json or {}
        raw_skills = [
            str(item.get("raw_name") or "").strip()
            for item in (profile.get("skills") or [])
            if isinstance(item, dict) and str(item.get("raw_name") or "").strip()
        ]
        canonical_pairs = [(raw, canonical_skill(raw)) for raw in raw_skills]
        health = evaluate_profile(profile)

        print(f"Profile version : v{version} (schema={schema_version}, parser={parser_version})")
        print(
            f"Health summary  : {health['health_status']} | "
            f"sections={health['sections_present']}/{health['sections_total']} | "
            f"exp={health['experience_count']} proj={health['projects_count']} edu={health['education_count']}"
        )
        print(f"\nSkills ({len(raw_skills)}):")
        for raw, canon in canonical_pairs:
            if raw == canon:
                print(f"  - {raw}")
            else:
                print(f"  - {raw} -> {canon}")

    print(f"\nChunks ({len(chunk_rows)}):")
    if not chunk_rows:
        print("  (none)")
    else:
        print("  idx | section        | chars | model")
        print("  ----+----------------+-------+------------------------")
        for chunk_index, section, char_len, model in chunk_rows:
            print(f"  {chunk_index:<3} | {str(section):<14} | {int(char_len or 0):<5} | {model}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inspect redacted skills and chunks for a resume_id.")
    parser.add_argument("--resume-id", type=str, required=True, help="Target resume UUID.")
    parser.add_argument("--user-id", type=int, required=True, help="Owner Django user ID.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    return asyncio.run(_inspect(UUID(args.resume_id), args.user_id))


if __name__ == "__main__":
    raise SystemExit(main())
