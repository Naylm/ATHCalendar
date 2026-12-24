import os

from django.contrib.auth.models import Group, User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import connection


class Command(BaseCommand):
    help = (
        "Applique le mot de passe Bureau fourni par BUREAU_PASSWORD (non interactif). "
        "Sans variable, ne fait rien."
    )

    def handle(self, *args, **options):
        password = os.environ.get("BUREAU_PASSWORD", "")
        if not password:
            return
        if "auth_user" not in connection.introspection.table_names():
            self.stdout.write("Base non migrée : mot de passe Bureau appliqué après migration.")
            return
        user = User.objects.filter(username="bureau").first() or User(username="bureau")
        if user.pk and user.check_password(password):
            return
        try:
            validate_password(password, user=user)
        except ValidationError as exc:
            raise CommandError("BUREAU_PASSWORD refusé : " + "; ".join(exc.messages)) from exc
        user.set_password(password)
        user.is_staff = False
        user.is_superuser = False
        user.save()
        group, _ = Group.objects.get_or_create(name="Bureau")
        user.groups.add(group)
        self.stdout.write(self.style.SUCCESS("Mot de passe Bureau appliqué (BUREAU_PASSWORD)."))
