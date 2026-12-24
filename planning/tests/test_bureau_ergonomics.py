"""Bureau 0.4.0 : disponibilité sans rechargement, inscription par nom, semestres."""

from datetime import date, timedelta

from django.test import TestCase
from django.utils import timezone

from planning.models import Event, Organizer, Registration
from planning.selectors import bureau_periods, event_payload
from planning.services import events, organizers, registrations
from planning.services.actors import Actor
from planning.tests import web_client
from planning.tests.test_bureau_simplified import _bureau_client, _fixture

BUREAU = Actor.bureau()


@web_client
class BureauErgonomicsTests(TestCase):
    def setUp(self):
        self.fx = _fixture()
        self.period = self.fx["period"]
        self.event = self.fx["one"]
        self.url = f"/bureau/dates/{self.event.pk}/"
        self.client = _bureau_client()

    def _availability(self, version, value="full"):
        return self.client.post(
            self.url,
            {"action": "availability", "availability": value, "expected_version": version},
            headers={"Accept": "application/json"},
        )

    def test_availability_json_returns_fresh_state(self):
        self.event.refresh_from_db()
        response = self._availability(self.event.version)
        self.assertEqual(response.status_code, 200)
        self.event.refresh_from_db()
        self.period.refresh_from_db()
        data = response.json()
        self.assertEqual(data["event"]["availability"], "full")
        self.assertEqual(data["event"]["version"], self.event.version)
        self.assertEqual(data["revision"], self.period.revision)
        # La version renvoyée permet d'enchaîner aussitôt avec la visibilité.
        follow = self.client.post(
            f"/bureau/periodes/{self.period.pk}/",
            {
                "action": "visibility",
                "event_id": self.event.pk,
                "staffing": "all",
                "expected_revision": data["revision"],
                "expected_version": data["event"]["version"],
            },
            headers={"Accept": "application/json"},
        )
        self.assertEqual(follow.status_code, 200)
        self.assertTrue(follow.json()["event"]["is_hidden"])

    def test_availability_json_conflict_gives_current_state(self):
        self.event.refresh_from_db()
        stale = self.event.version
        events.set_event_availability(
            self.event.pk, actor=BUREAU, availability="unavailable", expected_version=stale
        )
        response = self._availability(stale)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["event"]["availability"], "unavailable")

    def test_register_by_name_creates_or_reuses(self):
        for name in ("Nouvelle Personne", "nouvelle personne"):
            self.client.post(
                self.url,
                {
                    "action": "registration",
                    "state": "active",
                    "organizer_name": name,
                    "experience_level": "beginner",
                },
            )
        person = Organizer.objects.get(name="Nouvelle Personne")
        reg = Registration.objects.get(event=self.event, organizer=person)
        self.assertEqual(reg.state, "active")
        self.assertEqual(person.experience_level, "beginner")

    def test_register_without_name_is_refused(self):
        before = Registration.objects.count()
        response = self.client.post(
            self.url, {"action": "registration", "state": "active"}, follow=True
        )
        self.assertContains(response, 'class="message error"')
        self.assertEqual(Registration.objects.count(), before)

    def test_withdrawing_keeps_note(self):
        person = organizers.get_or_create_organizer("Avec Note")
        registrations.set_registration(
            self.event.pk, person.pk, "active", actor=BUREAU, note="Apporte les cônes"
        )
        self.client.post(
            self.url,
            {"action": "registration", "state": "withdrawn", "organizer": person.pk},
        )
        reg = Registration.objects.get(event=self.event, organizer=person)
        self.assertEqual((reg.state, reg.note), ("withdrawn", "Apporte les cônes"))
        page = self.client.get(self.url)
        self.assertContains(page, "Désinscrit(e)")
        self.assertContains(page, "Réinscrire")
        self.assertNotContains(page, "Withdrawn")

    def test_semester_shortcut_previews_immediately(self):
        year = timezone.localdate().year + 1
        response = self.client.get(f"/bureau/periodes/nouvelle/?semestre=1&annee={year}")
        self.assertContains(response, f"Semestre 1 — {year}")
        self.assertContains(response, "dates de week-end")
        self.assertContains(response, 'value="create"')
        self.assertEqual(len(response.context["semesters"]), 3)
        # Une année farfelue ne casse pas la page.
        for value in ("0000", "abc", "99999"):
            page = self.client.get(f"/bureau/periodes/nouvelle/?semestre=2&annee={value}")
            self.assertEqual(page.status_code, 200)

    def test_dashboard_counts_only_actionable_dates(self):
        # « empty » et « one » manquent de monde ; masquée, annulée et passée ne comptent pas.
        period = next(p for p in bureau_periods() if p.pk == self.period.pk)
        self.assertEqual(period.understaffed, 2)
        self.assertEqual(period.event_count, self.period.events.count())
        with self.assertNumQueries(2):
            bureau_periods()

    def test_payload_is_full_follows_capacity(self):
        event = Event.objects.create(
            period=self.period, date=date.today() + timedelta(days=20), capacity=1, min_organizers=1
        )
        self.assertFalse(event_payload(event)["is_full"])
        person = organizers.get_or_create_organizer("Seule Place")
        registrations.set_registration(event.pk, person.pk, "active", actor=BUREAU)
        event.refresh_from_db()
        self.assertTrue(event_payload(event)["is_full"])

    def test_event_page_does_not_show_version_field(self):
        content = self.client.get(self.url).content.decode()
        self.assertRegex(content, r'<input type="hidden" name="expected_version"')
        self.assertNotIn("Expected version", content)
