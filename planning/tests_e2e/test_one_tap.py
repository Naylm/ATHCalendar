"""Parcours bénévole : nom demandé une fois, puis un appui par date."""

import json
import unittest
from contextlib import contextmanager

from playwright.sync_api import expect

from planning.tests_e2e.test_ui import (
    BUREAU_PASSWORD,
    SCREENSHOT_DIR,
    SEED_BUREAU,
    LiveServer,
    TrackedPage,
    browser_tests,
    check_no_horizontal_overflow,
    expect_ok_response,
    seed_period_script,
    set_stored_pseudo,
)


class OneTapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if browser_tests() is None:
            raise unittest.SkipTest("playwright non disponible")
        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _open(self, width=390, bureau=False):
        with LiveServer() as server, browser_tests()() as pw:
            server.seed(
                seed_period_script() + "\nperiods.set_active(p.pk, actor=bureau)\n"
                "from planning.models import Event\n"
                "Event.objects.filter(period=p).update(min_organizers=2)\n"
            )
            if bureau:
                server.seed(SEED_BUREAU)
            browser = pw.chromium.launch()
            context = browser.new_context(viewport={"width": width, "height": 844})
            tracked = TrackedPage(context.new_page(), panels=False)
            tracked.page.goto(server.url + "/")
            tracked.page.wait_for_selector(".event-card")
            yield server, tracked
            browser.close()

    def _ids(self, server, count=2):
        return server.query(
            "from planning.models import Event;"
            f"print(*[e.pk for e in Event.objects.order_by('date')[:{count}]])"
        ).split()

    def _identify(self, page, name, level=None):
        expect(page.locator("#pseudo-modal")).to_be_visible()
        page.fill("#pseudo-new-name", name)
        if level:
            page.locator(f"#pseudo-modal label:has(input[value={level}])").click()
        page.click("#pseudo-create-form button[type=submit]")

    def test_name_once_then_one_tap(self):
        with self._open() as (server, tracked):
            page = tracked.page
            first, second = self._ids(server)
            page.locator(f"#date-{first} .join-btn").click()
            with expect_ok_response(page, "PUT", "/registration/"):
                self._identify(page, "Nadia", level="beginner")
            row = page.locator(f"#date-{first}")
            expect(row.locator(".organizer-name.is-me")).to_contain_text("Nadia")
            expect(row.locator(".exp-badge.exp-beginner")).to_be_visible()
            expect(row.locator(".join-btn")).to_have_text("Me retirer")
            # Le message de confirmation laisse passer les appuis.
            expect(page.locator("#toast")).to_have_css("pointer-events", "none")
            # Après rechargement, un seul appui suffit pour une autre date.
            page.reload()
            with expect_ok_response(page, "PUT", "/registration/"):
                page.locator(f"#date-{second} .join-btn").click()
            expect(page.locator("#pseudo-modal")).to_be_hidden()
            expect(page.locator(f"#date-{second} .is-me")).to_contain_text("Nadia")
            page.screenshot(path=str(SCREENSHOT_DIR / "one-tap-390.png"))
            # « Mes dates » les réunit ; on se retire depuis cette vue.
            page.locator(".views [data-view=mine]").click()
            expect(page.locator(".event-card:visible")).to_have_count(2)
            page.on("dialog", lambda d: d.accept())
            with expect_ok_response(page, "PUT", "/registration/"):
                page.locator(f"#date-{first} .join-btn").click()
            expect(page.locator(".event-card:visible")).to_have_count(1)
            check_no_horizontal_overflow(page)
            states = server.query(
                "from planning.models import Registration;"
                "print(*sorted(Registration.objects.values_list('state', flat=True)))"
            )
            self.assertEqual(states, "active withdrawn")
            tracked.assert_clean()

    def test_cancelled_dialog_changes_nothing(self):
        with self._open() as (server, tracked):
            page = tracked.page
            first = self._ids(server, 1)[0]
            page.locator(f"#date-{first} .join-btn").click()
            page.click("#pseudo-close")
            expect(page.locator("#pseudo-modal")).to_be_hidden()
            expect(page.locator(f"#date-{first} .join-btn")).to_have_text("Je participe")
            count = server.query(
                "from planning.models import Registration;print(Registration.objects.count())"
            )
            self.assertEqual(count, "0")
            tracked.assert_clean()

    def test_needs_view_drops_completed_dates(self):
        with self._open(width=1280) as (server, tracked):
            page = tracked.page
            first = self._ids(server, 1)[0]
            page.locator(".views [data-view=needs]").click()
            row = page.locator(f"#date-{first}")
            expect(row).to_be_visible()
            server.seed(
                "from planning.services import organizers, registrations\n"
                "from planning.services.actors import Actor\n"
                "for n in ('Volontaire E2E', 'Autre Pseudo'):\n"
                "    o = organizers.get_or_create_organizer(n)\n"
                f"    registrations.set_registration('{first}', o.pk, 'active',"
                " actor=Actor.public(o))\n"
            )
            expect(row).to_be_hidden(timeout=9000)
            page.locator(".views [data-view=all]").click()
            expect(row).to_be_visible()
            tracked.assert_clean()

    def test_forgotten_name_is_asked_again(self):
        """Nom supprimé côté serveur : le site le redemande au lieu d'échouer."""
        with self._open() as (server, tracked):
            page = tracked.page
            first = self._ids(server, 1)[0]
            set_stored_pseudo(page, "00000000-0000-4000-8000-000000000000", "Fantôme")
            page.reload()
            expect(page.locator("#change-pseudo")).to_have_text("Choisir mon nom")
            page.locator(f"#date-{first} .join-btn").click()
            with expect_ok_response(page, "PUT", "/registration/"):
                self._identify(page, "Autre Pseudo")
            expect(page.locator(f"#date-{first} .is-me")).to_contain_text("Autre Pseudo")
            stored = json.loads(page.evaluate("localStorage.getItem('ath_pseudo')"))
            self.assertEqual(stored["name"], "Autre Pseudo")
            tracked.assert_clean(allow_404=True)

    def test_bureau_availability_saves_without_reload(self):
        with self._open(width=1280, bureau=True) as (server, tracked):
            page = tracked.page
            page.goto(server.url + "/bureau/")
            page.fill("input[type=password]", BUREAU_PASSWORD)
            page.click("main button[type=submit]")
            page.click("a:text('Gérer')")
            navigations = []
            page.on("framenavigated", lambda frame: navigations.append(frame.url))
            row = page.locator(".bureau-event").first
            with expect_ok_response(page, "POST", "/bureau/dates/"):
                row.locator("select[name=availability]").select_option("full")
            expect(page.locator("#toast")).to_have_text("Enregistré")
            # La visibilité enchaîne sur la même ligne avec la version à jour.
            with expect_ok_response(page, "POST", "/bureau/periodes/"):
                row.locator("input[name=visible]").uncheck()
            expect(row.locator(".visibility-status")).to_be_visible()
            expect(row.locator(".visibility-msg")).to_be_hidden()
            # Une autre ligne, elle, suit la révision commune.
            with expect_ok_response(page, "POST", "/bureau/periodes/"):
                page.locator(".bureau-event").nth(1).locator("input[name=visible]").uncheck()
            self.assertEqual(navigations, [])
            state = server.query(
                "from planning.models import Event;"
                "e=Event.objects.order_by('date').first();print(e.availability, e.is_hidden)"
            )
            self.assertEqual(state, "full True")
            tracked.assert_clean()


if __name__ == "__main__":
    unittest.main()
