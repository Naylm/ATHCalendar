import io
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase


def run(env):
    out = io.StringIO()
    with mock.patch.dict("os.environ", env, clear=False):
        call_command("ensure_bureau", stdout=out)
    return out.getvalue()


class EnsureBureauTests(TestCase):
    def test_without_variable_does_nothing(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            call_command("ensure_bureau", stdout=io.StringIO())
        self.assertFalse(User.objects.filter(username="bureau").exists())

    def test_creates_account_in_bureau_group(self):
        run({"BUREAU_PASSWORD": "Valeur-de-test-42"})
        user = User.objects.get(username="bureau")
        self.assertTrue(user.check_password("Valeur-de-test-42"))
        self.assertFalse(user.is_staff or user.is_superuser)
        self.assertTrue(user.groups.filter(name="Bureau").exists())

    def test_rotates_then_is_idempotent(self):
        run({"BUREAU_PASSWORD": "Valeur-de-test-42"})
        run({"BUREAU_PASSWORD": "Autre-valeur-de-test-7"})
        self.assertTrue(
            User.objects.get(username="bureau").check_password("Autre-valeur-de-test-7")
        )
        self.assertEqual(run({"BUREAU_PASSWORD": "Autre-valeur-de-test-7"}), "")

    def test_rejects_weak_password(self):
        with self.assertRaises(CommandError):
            run({"BUREAU_PASSWORD": "123"})
        self.assertFalse(User.objects.filter(username="bureau").exists())
