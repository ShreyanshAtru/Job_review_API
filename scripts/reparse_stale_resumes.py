"""On-demand CLI to inspect and re-parse stale (non-LLM) resume profiles.

No background job needed on Render Free. Run with --dry-run first to list
stale resumes without making LLM/Jina calls.

Usage:
  PYTHONPATH=src venv/bin/python scripts/reparse_stale_resumes.py --dry-run
  PYTHONPATH=src venv/bin/python scripts/reparse_stale_resumes.py --resume-id <UUID>
  PYTHONPATH=src venv/bin/python scripts/reparse_stale_resumes.py --limit 5
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import sys
from uuid import UUID

_ROOT = Path(__file__).resolve().parent.parent
for _p in (str(_ROOT / "src"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from sqlalchemy import func, select

from talent_api.core.config import get_settings
from talent_api.db import AsyncSessionLocal, engine
from talent_api.domain.normalization import is_parser_stale
from talent_api.persistence.models import ResumeProfileVersion, ResumeRecord
from talent_api.services.resume_processing_service import ResumeProcessingService


async def _find_stale_resumes(resume_id: UUID | None) -> list[tuple[UUID, int, str, int]]:
    async with AsyncSessionLocal() as session:
        latest_subq = (
            select(
                ResumeProfileVersion.resume_id.label("resume_id"),
                func.max(ResumeProfileVersion.version).label("version"),
            )
            .group_by(ResumeProfileVersion.resume_id)
            .subquery()
        )
        stmt = (
            select(
                ResumeRecord.id,
                ResumeRecord.owner_user_id,
                ResumeProfileVersion.parser_version,
                ResumeProfileVersion.version,
            )
            .join(latest_subq, latest_subq.c.resume_id == ResumeRecord.id)
            .join(
                ResumeProfileVersion,
                (ResumeProfileVersion.resume_id == latest_subq.c.resume_id)
                & (ResumeProfileVersion.version == latest_subq.c.version),
            )
            .order_by(ResumeRecord.created_at.asc())
        )
        if resume_id is not None:
            stmt = stmt.where(ResumeRecord.id == resume_id)
        rows = (await session.execute(stmt)).all()
    return [
        (rid, int(uid), str(pv), int(ver))
        for rid, uid, pv, ver in rows
        if is_parser_stale(pv)
    ]


async def _main(args: argparse.Namespace) -> int:
    target_uuid = UUID(args.resume_id) if args.resume_id else None
    try:
        stale = await _find_stale_resumes(target_uuid)
        if args.limit is not None:
            stale = stale[: args.limit]
        print(f"Found {len(stale)} stale resume profile(s):")
        for rid, uid, pv, ver in stale:
            print(f"  resume_id={rid} user_id={uid} version=v{ver} parser_version={pv}")

        if args.dry_run or not stale:
            return 0

        settings = get_settings()
        for rid, uid, pv, ver in stale:
            print(f"Re-parsing {rid} (user_id={uid}, was v{ver} {pv})...")
            async with AsyncSessionLocal() as session:
                await ResumeProcessingService(session, settings).process(rid)
        print("Done.")
        return 0
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Find and re-parse stale non-LLM resume profiles.")
    parser.add_argument("--dry-run", action="store_true", help="List stale resumes only (no LLM/Jina calls).")
    parser.add_argument("--resume-id", type=str, default=None, help="Limit to a single resume UUID.")
    parser.add_argument("--limit", type=int, default=None, help="Maximum resumes to re-parse.")
    return asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
