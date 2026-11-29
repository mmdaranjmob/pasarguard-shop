from time import sleep

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from store.domain import claim_operation, process_operation


class Command(BaseCommand):
    help = "Run the PasarGuard operation worker."

    def handle(self, **options):
        while True:
            close_old_connections()
            op = claim_operation()
            if op:
                process_operation(op)
            else:
                sleep(2)
