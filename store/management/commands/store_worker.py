from time import monotonic, sleep

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from store.agent_sync import refresh_statuses
from store.domain import claim_operation, process_operation
from store.pasarguard import PanelError


class Command(BaseCommand):
    help = "Run the PasarGuard operation worker."

    def handle(self, **options):
        next_refresh = 0
        while True:
            close_old_connections()
            if monotonic() >= next_refresh:
                try:
                    refresh_statuses()
                except PanelError as exc:
                    self.stderr.write(f"PasarGuard reseller status sync: {exc}")
                next_refresh = monotonic() + 60
            op = claim_operation()
            if op:
                process_operation(op)
            else:
                sleep(2)
