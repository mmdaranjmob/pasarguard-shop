from getpass import getpass

from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from store.models import Account


class Command(BaseCommand):
    help = "Create the initial store owner."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, username, **options):
        if User.objects.filter(is_superuser=True).exists():
            self.stdout.write("Owner already exists.")
            return
        owner = User(username=username, is_superuser=True, is_staff=True)
        try:
            owner.full_clean(exclude=["password"])
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from exc
        while True:
            password = getpass("Owner password: ")
            if password != getpass("Confirm owner password: "):
                self.stderr.write("Passwords do not match.")
                continue
            try:
                validate_password(password, owner)
            except ValidationError as exc:
                self.stderr.write(" ".join(exc.messages))
            else:
                break
        owner.set_password(password)
        with transaction.atomic():
            owner.save()
            Account.objects.create(user=owner)
        self.stdout.write(self.style.SUCCESS("Owner created."))
