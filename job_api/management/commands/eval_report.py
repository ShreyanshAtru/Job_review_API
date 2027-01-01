"""Django management command wrapper for the online MatchEvent eval report."""

import asyncio
from pathlib import Path
import sys

from django.conf import settings as django_settings
from django.core.management.base import BaseCommand

_SRC_DIR = str(Path(django_settings.BASE_DIR) / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from talent_api.db import AsyncSessionLocal, engine
from talent_api.services.eval_report_service import build_eval_report, format_eval_report


class Command(BaseCommand):
    help = "Print online eval guardrail report from MatchEvent telemetry."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=7, help="Lookback window in days (default: 7).")

    def handle(self, *args, **options):
        days = int(options["days"])

        async def _run() -> str:
            try:
                async with AsyncSessionLocal() as session:
                    report = await build_eval_report(session, days=days)
                    return format_eval_report(report)
            finally:
                await engine.dispose()

        self.stdout.write(asyncio.run(_run()))
