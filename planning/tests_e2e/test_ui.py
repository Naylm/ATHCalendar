import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
SCREENSHOT_DIR = BASE_DIR / "test-results" / "e2e"
BUREAU_PASSWORD = secrets.token_urlsafe(24)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def future_weekend():
    day = date.today() + timedelta(days=14)
    while day.weekday() != 5:
        day += timedelta(days=1)
    return day


class LiveServer:
    def __init__(self):
        self.data_dir = tempfile.mkdtemp(prefix="ath-e2e-")
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        env = dict(os.environ)
        env["DJANGO_DATA_DIR"] = self.data_dir
        env["DJANGO_DEBUG"] = "true"
        self.env = env
        self.proc = None

    def manage(self, *args, input_text=None):
        result = subprocess.run(
            [sys.executable, "manage.py", *args],
            cwd=BASE_DIR,
            env=self.env,
            input=input_text,
            text=True,
            capture_output=True,
            check=True,
        )
        return result.stdout.strip()

    def seed(self, script):
        self.manage("shell", "-c", script)

    def query(self, script):
        output = self.manage("shell", "-c", script)
        return output.splitlines()[-1].strip() if output else ""

    def __enter__(self):
        self.manage("migrate")
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "manage.py",
                "runserver",
                f"127.0.0.1:{self.port}",
                "--noreload",
            ],
            cwd=BASE_DIR,
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        import urllib.request

        for _ in range(100):
            try:
                urllib.request.urlopen(self.url + "/healthz", timeout=1)
                return self
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("Le serveur E2E n'a pas démarré.")

    def __exit__(self, *exc):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        shutil.rmtree(self.data_dir, ignore_errors=True)


def seed_period_script():
    start = date.today() + timedelta(days=30)
    end = start + timedelta(days=90)
    return f"""
import uuid
from datetime import date
from planning.services import periods, organizers
from planning.services.actors import Actor
bureau = Actor.bureau()
p = periods.create_period(
    actor=bureau, label='Semestre test',
    start_date=date({start.year}, {start.month}, {start.day}),
    end_date=date({end.year}, {end.month}, {end.day}),
    creation_key=uuid.uuid4(),
)
o = organizers.get_or_create_organizer('Volontaire E2E')
o2 = organizers.get_or_create_organizer('Autre Pseudo')
"""


SEED_BUREAU = f"""
from django.contrib.auth.models import Group, User
group, _ = Group.objects.get_or_create(name='Bureau')
user = User.objects.create_user(username='bureau', password={BUREAU_PASSWORD!r})
user.groups.add(group)
"""


def browser_tests():
    try:
        from playwright.sync_api import sync_playwright

        return sync_playwright
    except ImportError:
        return None


# Déplie le panneau « Modifier » de chaque date, y compris celles ajoutées ensuite.
OPEN_PANELS = """
document.addEventListener("DOMContentLoaded", () => {
  const list = document.getElementById("event-list");
  if (!list) return;
  const open = () => list.querySelectorAll('.edit-toggle[aria-expanded="false"]')
    .forEach((button) => button.click());
  open();
  new MutationObserver(open).observe(list, { childList: true, subtree: true });
});
"""


class TrackedPage:
    """Page surveillée ; `panels=False` garde l'affichage compact par défaut du site."""

    def __init__(self, page, panels=True):
        self.page = page
        if panels:
            page.add_init_script(OPEN_PANELS)
        self.js_errors = []
        page.on(
            "console",
            lambda msg: self.js_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda exc: self.js_errors.append(str(exc)))
        page.on(
            "requestfailed",
            lambda req: self.js_errors.append(f"requestfailed: {req.url}"),
        )

    def assert_clean(self, allow_409=False, allow_404=False):
        bad = [
            err
            for err in self.js_errors
            if not (allow_409 and "409" in err) and not (allow_404 and "404" in err)
        ]
        assert not bad, f"Erreurs navigateur: {bad}"


def expect_ok_response(page, method, fragment):
    return page.expect_response(
        lambda resp: (
            resp.request.method == method and fragment in resp.url and resp.status in (200, 201)
        ),
        timeout=8000,
    )


def set_stored_pseudo(page, organizer_id, name):
    page.evaluate(
        "pseudo => localStorage.setItem('ath_pseudo', JSON.stringify(pseudo))",
        {"id": organizer_id, "name": name},
    )


def check_no_horizontal_overflow(page):
    overflow = page.evaluate(
        "document.documentElement.scrollWidth > document.documentElement.clientWidth"
    )
    assert not overflow, "Débordement horizontal détecté"


def check_font_and_css(page):
    family = page.evaluate("getComputedStyle(document.body).fontFamily")
    assert family and "sans" in family.lower(), f"Police inattendue: {family}"
    sheet_loaded = page.evaluate(
        "document.styleSheets.length > 0 && document.styleSheets[0].cssRules.length > 0"
    )
    assert sheet_loaded, "Feuille de style non chargée"


class PublicUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if browser_tests() is None:
            raise unittest.SkipTest("playwright non installé")

    def setUp(self):
        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

    def _page(
        self, pw, url_path="/", viewport=(390, 844), browser_name="chromium", timezone_id=None
    ):
        browser = getattr(pw, browser_name).launch()
        kwargs = {"viewport": {"width": viewport[0], "height": viewport[1]}}
        if timezone_id:
            kwargs["timezone_id"] = timezone_id
        context = browser.new_context(**kwargs)
        page = TrackedPage(context.new_page())
        page.page.goto(self.server.url + url_path)
        return browser, page

    def test_first_signup_name_inline(self):
        with LiveServer() as self.server:
            self.server.seed(seed_period_script())
            event_id = self.server.query(
                "from planning.models import Event;print(Event.objects.order_by('date').first().pk)"
            )
            with browser_tests()() as pw:
                from playwright.sync_api import expect

                browser, tracked = self._page(pw)
                page = tracked.page
                before = self.server.query(
                    "from planning.models import Registration;print(Registration.objects.count())"
                )
                row = page.locator(f"#date-{event_id}")
                row.locator("input[name=name]").fill("Pseudo E2E")
                unchanged = self.server.query(
                    "from planning.models import Registration;print(Registration.objects.count())"
                )
                assert unchanged == before
                with expect_ok_response(page, "PUT", "/registration/"):
                    row.locator(".name-registration-form button[type=submit]").click()
                expect(page.locator(f"#date-{event_id} .event-names")).to_contain_text(
                    "Pseudo E2E", timeout=8000
                )
                created = self.server.query(
                    "from planning.models import Registration;print(Registration.objects.count())"
                )
                assert created == "1", created
                # Inscrire quelqu'un d'autre ne change pas l'identité retenue ici.
                assert page.evaluate("window.ath.pseudo.get()") is None
                page.screenshot(path=str(SCREENSHOT_DIR / "signup.png"), full_page=False)
                tracked.assert_clean()
                browser.close()

    def test_inline_existing_name(self):
        with LiveServer() as self.server:
            self.server.seed(seed_period_script())
            event_id = self.server.query(
                "from planning.models import Event;print(Event.objects.order_by('date').first().pk)"
            )
            with browser_tests()() as pw:
                from playwright.sync_api import expect

                browser, tracked = self._page(pw)
                page = tracked.page
                row = page.locator(f"#date-{event_id}")
                row.locator("input[name=name]").fill("Volontaire E2E")
                with expect_ok_response(page, "PUT", "/registration/"):
                    row.locator(".name-registration-form button[type=submit]").click()
                expect(page.locator(f"#date-{event_id} .event-names")).to_contain_text(
                    "Volontaire E2E", timeout=8000
                )
                regs = self.server.query(
                    "from planning.models import Registration;"
                    "print(Registration.objects.filter(state='active').count())"
                )
                assert regs == "1", regs
                page.screenshot(
                    path=str(SCREENSHOT_DIR / "existing-pseudo.png"),
                    full_page=False,
                )
                tracked.assert_clean()
                browser.close()

    def test_detail_join_edit_note_twice_and_withdraw(self):
        with LiveServer() as self.server:
            self.server.seed(seed_period_script())
            organizer_id = self.server.query(
                "from planning.models import Organizer;"
                "print(Organizer.objects.get(name='Volontaire E2E').pk)"
            )
            event_id = self.server.query(
                "from planning.models import Event;print(Event.objects.order_by('date').first().pk)"
            )
            with browser_tests()() as pw:
                browser, tracked = self._page(pw)
                page = tracked.page
                set_stored_pseudo(page, organizer_id, "Volontaire E2E")
                page.goto(self.server.url + "/dates/" + event_id + "/")
                with expect_ok_response(page, "PUT", "/registration/"):
                    page.click("#join-btn")
                page.wait_for_selector("#registration-form:not([hidden])")
                state = self.server.query(
                    "from planning.models import Registration;"
                    "print(Registration.objects.get().state)"
                )
                assert state == "active", state
                page.fill("#note-input", "première note")
                with expect_ok_response(page, "PUT", "/registration/"):
                    page.click("#save-note-btn")
                page.fill("#note-input", "seconde note")
                with expect_ok_response(page, "PUT", "/registration/"):
                    page.click("#save-note-btn")
                note = self.server.query(
                    "from planning.models import Registration;"
                    "print(repr(Registration.objects.get().note))"
                )
                assert note == "'seconde note'", note
                page.fill("#note-input", "")
                with expect_ok_response(page, "PUT", "/registration/"):
                    page.click("#save-note-btn")
                note = self.server.query(
                    "from planning.models import Registration;"
                    "print(repr(Registration.objects.get().note))"
                )
                assert note == "''", note
                page.click("#withdraw-btn")
                with expect_ok_response(page, "PUT", "/registration/"):
                    page.click("#withdraw-confirm")
                page.wait_for_selector("#join-btn:not([hidden])")
                state = self.server.query(
                    "from planning.models import Registration;"
                    "print(Registration.objects.get().state)"
                )
                assert state == "withdrawn", state
                page.screenshot(path=str(SCREENSHOT_DIR / "detail-flow.png"), full_page=False)
                tracked.assert_clean()
                browser.close()

    def test_double_join_no_duplicate(self):
        with LiveServer() as self.server:
            self.server.seed(seed_period_script())
            organizer_id = self.server.query(
                "from planning.models import Organizer;"
                "print(Organizer.objects.get(name='Volontaire E2E').pk)"
            )
            event_id = self.server.query(
                "from planning.models import Event;print(Event.objects.order_by('date').first().pk)"
            )
            with browser_tests()() as pw:
                browser, tracked = self._page(pw)
                page = tracked.page
                set_stored_pseudo(page, organizer_id, "Volontaire E2E")
                page.goto(self.server.url + "/dates/" + event_id + "/")
                with expect_ok_response(page, "PUT", "/registration/"):
                    page.evaluate(
                        "const b = document.getElementById('join-btn');b.click(); b.click();"
                    )
                page.wait_for_timeout(400)
                count = self.server.query(
                    "from planning.models import Registration;print(Registration.objects.count())"
                )
                assert count == "1", count
                tracked.assert_clean()
                browser.close()

    def test_detail_picker_cancel_no_mutation(self):
        with LiveServer() as self.server:
            self.server.seed(seed_period_script())
            event_id = self.server.query(
                "from planning.models import Event;print(Event.objects.order_by('date').first().pk)"
            )
            with browser_tests()() as pw:
                browser, tracked = self._page(pw, "/dates/" + event_id + "/")
                tracked.page.click("#join-btn")
                tracked.page.click("#pseudo-close")
                count = self.server.query(
                    "from planning.models import Registration;print(Registration.objects.count())"
                )
                assert count == "0", count
                tracked.assert_clean()
                browser.close()

    def test_stored_b_with_query_a_uses_a(self):
        with LiveServer() as self.server:
            self.server.seed(seed_period_script())
            id_a = self.server.query(
                "from planning.models import Organizer;"
                "print(Organizer.objects.get(name='Volontaire E2E').pk)"
            )
            id_b = self.server.query(
                "from planning.models import Organizer;"
                "print(Organizer.objects.get(name='Autre Pseudo').pk)"
            )
            event_id = self.server.query(
                "from planning.models import Event;print(Event.objects.order_by('date').first().pk)"
            )
            with browser_tests()() as pw:
                browser, tracked = self._page(pw)
                page = tracked.page
                set_stored_pseudo(page, id_b, "Autre Pseudo")
                page.goto(self.server.url + "/dates/" + event_id + "/?organizer=" + id_a)
                page.wait_for_timeout(800)
                with expect_ok_response(page, "PUT", "/registration/"):
                    page.click("#join-btn")
                reg = self.server.query(
                    "from planning.models import Registration;"
                    "print(Registration.objects.get().organizer.name)"
                )
                assert reg == "Volontaire E2E", reg
                stored = page.evaluate("window.ath.pseudo.get().id")
                assert stored == id_a, stored
                tracked.assert_clean()
                browser.close()

    def test_switch_pseudo_note_not_copied(self):
        with LiveServer() as self.server:
            self.server.seed(seed_period_script())
            id_a = self.server.query(
                "from planning.models import Organizer;"
                "print(Organizer.objects.get(name='Volontaire E2E').pk)"
            )
            id_b = self.server.query(
                "from planning.models import Organizer;"
                "print(Organizer.objects.get(name='Autre Pseudo').pk)"
            )
            event_id = self.server.query(
                "from planning.models import Event;print(Event.objects.order_by('date').first().pk)"
            )
            self.server.seed(
                f"""
import uuid
from planning.services import registrations
from planning.services.actors import Actor
registrations.set_registration(
    '{event_id}', '{id_a}', 'active', actor=Actor.bureau(), note='note de A'
)
"""
            )
            with browser_tests()() as pw:
                browser, tracked = self._page(pw)
                page = tracked.page
                set_stored_pseudo(page, id_a, "Volontaire E2E")
                page.goto(self.server.url + "/dates/" + event_id + "/?organizer=" + id_a)
                page.wait_for_selector("#registration-form:not([hidden])")
                page.evaluate("window.ath.pseudo.set({id: '" + id_b + "', name: 'Autre Pseudo'})")
                page.wait_for_timeout(800)
                note_value = page.eval_on_selector("#note-input", "el => el.value")
                assert note_value == "", note_value
                tracked.assert_clean()
                browser.close()

    def test_list_labels_exact_in_timezones(self):
        with LiveServer() as self.server:
            self.server.seed(seed_period_script())
            event = self.server.query(
                "from planning.models import Event;"
                "e = Event.objects.order_by('date').first();"
                "print(str(e.pk) + '|' + e.date.isoformat())"
            )
            event_id, event_date = event.split("|")
            day = date.fromisoformat(event_date)
            expected_label = "{} {} {} {}".format(
                [
                    "lundi",
                    "mardi",
                    "mercredi",
                    "jeudi",
                    "vendredi",
                    "samedi",
                    "dimanche",
                ][day.weekday()],
                day.day,
                [
                    "janvier",
                    "février",
                    "mars",
                    "avril",
                    "mai",
                    "juin",
                    "juillet",
                    "août",
                    "septembre",
                    "octobre",
                    "novembre",
                    "décembre",
                ][day.month - 1],
                day.year,
            )
            with browser_tests()() as pw:
                browser = pw.chromium.launch()
                for zone in ("Pacific/Kiritimati", "America/Los_Angeles"):
                    context = browser.new_context(timezone_id=zone)
                    tracked = TrackedPage(context.new_page())
                    tracked.page.goto(self.server.url + "/")
                    tracked.page.wait_for_selector(".event-card", timeout=5000)
                    row = tracked.page.locator(f"#date-{event_id}")
                    assert row.get_attribute("data-event-id") == event_id, (zone, event_id)
                    label = row.locator(".event-date").text_content().strip()
                    assert label == expected_label, (zone, label, expected_label)
                    date_box = row.locator(".event-date").bounding_box()
                    assert date_box is None or date_box["width"] <= 1, (zone, date_box)
                    weekday = expected_label.split(" ")[0]
                    assert row.locator(".date-weekday").text_content().strip() == weekday
                    assert row.locator(".date-number").text_content().strip() == str(day.day).zfill(
                        2
                    )
                    assert row.locator(".date-number").is_visible()
                    tracked.assert_clean()
                    context.close()
                browser.close()

    def test_viewports_no_overflow_and_font(self):
        with LiveServer() as self.server:
            self.server.seed(seed_period_script())
            with browser_tests()() as pw:
                for width, name in ((360, "w360"), (390, "w390"), (1440, "w1440")):
                    browser, tracked = self._page(pw, "/", viewport=(width, 844))
                    tracked.page.wait_for_selector(".event-card, .empty-state")
                    check_no_horizontal_overflow(tracked.page)
                    check_font_and_css(tracked.page)
                    tracked.page.screenshot(
                        path=str(SCREENSHOT_DIR / f"viewport-{name}.png"),
                        full_page=False,
                    )
                    tracked.assert_clean()
                    browser.close()

    def test_mobile_webkit_core_flow(self):
        with LiveServer() as self.server:
            self.server.seed(seed_period_script())
            event_id = self.server.query(
                "from planning.models import Event;print(Event.objects.order_by('date').first().pk)"
            )
            with browser_tests()() as pw:
                browser, tracked = self._page(
                    pw,
                    "/dates/" + event_id + "/",
                    viewport=(390, 844),
                    browser_name="webkit",
                )
                page = tracked.page
                page.click("#join-btn")
                page.fill("#pseudo-new-name", "Pseudo WebKit")
                with (
                    expect_ok_response(page, "PUT", "/registration/"),
                    expect_ok_response(page, "POST", "/api/organizers/"),
                ):
                    page.click("#pseudo-create-form button[type=submit]")
                page.wait_for_timeout(400)
                count = self.server.query(
                    "from planning.models import Registration;print(Registration.objects.count())"
                )
                assert count == "1", count
                check_no_horizontal_overflow(page)
                tracked.assert_clean()
                browser.close()

    def test_my_registrations_via_stored_pseudo(self):
        with LiveServer() as self.server:
            self.server.seed(seed_period_script())
            with browser_tests()() as pw:
                browser, tracked = self._page(pw, "/mes-inscriptions/")
                page = tracked.page
                page.click("#open-picker")
                page.fill("#pseudo-new-name", "Volontaire E2E")
                page.click("#pseudo-create-form button[type=submit]")
                page.wait_for_url("**/mes-inscriptions/**")
                page.screenshot(
                    path=str(SCREENSHOT_DIR / "mes-inscriptions.png"),
                    full_page=False,
                )
                tracked.assert_clean()
                browser.close()

    def test_bureau_full_flow(self):
        with LiveServer() as self.server:
            self.server.seed(SEED_BUREAU)
            with browser_tests()() as pw:
                browser, tracked = self._page(pw, "/bureau/")
                page = tracked.page
                page.fill("input[type=password]", BUREAU_PASSWORD)
                page.click("button[type=submit]")
                page.wait_for_url("**/bureau/")
                page.click("text=Créer une période")
                start = date.today() + timedelta(days=30)
                end = start + timedelta(days=45)
                page.fill("input[name=label]", "Période E2E")
                page.fill("input[name=start_date]", start.isoformat())
                page.fill("input[name=end_date]", end.isoformat())
                page.click("button[value=preview], button[name=action][value=preview]")
                page.wait_for_selector(".preview-check", timeout=5000)
                boxes = page.locator(".preview-check")
                total = boxes.count()
                assert total > 0
                boxes.nth(0).uncheck()
                page.click("button[name=action][value=create]")
                page.wait_for_url("**/bureau/")
                created = self.server.query(
                    "from planning.models import Period;"
                    "print(Period.objects.get(label='Période E2E').events.count())"
                )
                assert int(created) == total - 1, (created, total)

                period_id = self.server.query(
                    "from planning.models import Period;"
                    "print(Period.objects.get(label='Période E2E').pk)"
                )
                page.goto(self.server.url + f"/bureau/periodes/{period_id}/")

                weekday = start + timedelta(days=(0 - start.weekday()) % 7 or 7)
                while weekday.weekday() >= 5 or not (start <= weekday <= end):
                    weekday += timedelta(days=1)
                page.click("summary:text('Ajouter une date')")
                page.fill("input[name=date]", weekday.isoformat())
                page.select_option("select[name=game_type]", label="Flex")
                page.click("button:text('Ajouter')")
                page.wait_for_url(f"**/bureau/periodes/{period_id}/")
                manual_id = self.server.query(
                    "from planning.models import Event;"
                    f"e=Event.objects.get(date='{weekday.isoformat()}');"
                    "print(e.pk, e.game_type.name, e.origin)"
                )
                assert "Flex" in manual_id, manual_id
                event_pk = manual_id.split()[0]

                dialog_state = {"accept": True}
                page.on(
                    "dialog",
                    lambda d: d.accept() if dialog_state["accept"] else d.dismiss(),
                )
                page.goto(self.server.url + f"/bureau/dates/{event_pk}/")
                availability = page.locator(".availability-form")
                availability.locator("select").select_option("unavailable")
                availability.get_by_role("button", name="Enregistrer", exact=True).click()
                page.wait_for_url(f"**/bureau/dates/{event_pk}/")
                closed = self.server.query(
                    "from planning.models import Event;"
                    f"print(Event.objects.get(pk='{event_pk}').availability)"
                )
                assert closed == "unavailable", closed
                public = self.server.url + f"/dates/{event_pk}/"
                page.goto(public)
                join_hidden = page.eval_on_selector("#join-btn", "el => el.hidden")
                assert join_hidden

                page.goto(self.server.url + f"/bureau/dates/{event_pk}/")
                dialog_state["accept"] = False
                page.click("button[value=cancel]")
                status = self.server.query(
                    "from planning.models import Event;"
                    f"print(Event.objects.get(pk='{event_pk}').status)"
                )
                assert status == "scheduled", status
                dialog_state["accept"] = True

                page.click("button[value=cancel]")
                page.wait_for_url(f"**/bureau/dates/{event_pk}/")
                status = self.server.query(
                    "from planning.models import Event;"
                    f"print(Event.objects.get(pk='{event_pk}').status)"
                )
                assert status == "cancelled", status

                page.click("button[value=restore]")
                page.wait_for_url(f"**/bureau/dates/{event_pk}/")
                state = self.server.query(
                    "from planning.models import Event;"
                    f"e=Event.objects.get(pk='{event_pk}');"
                    "print(e.status, e.availability)"
                )
                assert "scheduled unavailable" in state, state

                page.goto(self.server.url + f"/bureau/periodes/{period_id}/")
                page.get_by_text("Options", exact=True).click()
                page.click("button[value=archive]")
                page.wait_for_url(f"**/bureau/periodes/{period_id}/")
                archived = self.server.query(
                    "from planning.models import Period;"
                    f"print(Period.objects.get(pk='{period_id}').is_archived)"
                )
                assert archived == "True", archived
                page.get_by_text("Options", exact=True).click()
                period_edit = page.query_selector(".period-edit")
                assert period_edit is None or not period_edit.is_visible()
                page.screenshot(path=str(SCREENSHOT_DIR / "bureau-archived.png"), full_page=False)

                page.click("button[value=reopen]")
                page.wait_for_url(f"**/bureau/periodes/{period_id}/")
                reopened = self.server.query(
                    "from planning.models import Period;"
                    f"print(Period.objects.get(pk='{period_id}').is_archived)"
                )
                assert reopened == "False", reopened

                page.screenshot(path=str(SCREENSHOT_DIR / "bureau-flow.png"), full_page=False)
                tracked.assert_clean(allow_409=True)
                browser.close()

    def test_dirty_note_survives_remote_close(self):
        with LiveServer() as self.server:
            self.server.seed(seed_period_script())
            organizer_id = self.server.query(
                "from planning.models import Organizer;"
                "print(Organizer.objects.get(name='Volontaire E2E').pk)"
            )
            event_id = self.server.query(
                "from planning.models import Event;print(Event.objects.order_by('date').first().pk)"
            )
            self.server.seed(
                "from planning.services import registrations;"
                "from planning.services.actors import Actor;"
                f"registrations.set_registration('{event_id}', '{organizer_id}',"
                " 'active', actor=Actor.bureau())"
            )
            with browser_tests()() as pw:
                browser, tracked = self._page(pw)
                page = tracked.page
                set_stored_pseudo(page, organizer_id, "Volontaire E2E")
                page.goto(self.server.url + "/dates/" + event_id + "/")
                page.wait_for_selector("#registration-form:not([hidden])")
                page.fill("#note-input", "brouillon non sauvegardé")
                self.server.seed(
                    "from planning.services import events;"
                    "from planning.services.actors import Actor;"
                    f"events.set_event_availability('{event_id}',"
                    " actor=Actor.bureau(), availability='unavailable',"
                    f" expected_version=events.get_event('{event_id}').version)"
                )
                page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                page.wait_for_selector("#refresh-note:not([hidden])", timeout=8000)
                still = page.eval_on_selector("#note-input", "el => el.value")
                assert still == "brouillon non sauvegardé", still
                resp = None

                def capture(response):
                    nonlocal resp
                    if "/registration/" in response.url and response.request.method == "PUT":
                        resp = response

                page.on("response", capture)
                page.click("#save-note-btn")
                page.wait_for_timeout(800)
                assert resp is not None and resp.status == 409, resp and resp.status
                note_db = self.server.query(
                    "from planning.models import Registration;"
                    "print(repr(Registration.objects.get().note))"
                )
                assert note_db == "''", note_db
                still2 = page.eval_on_selector("#note-input", "el => el.value")
                assert still2 == "brouillon non sauvegardé", still2
                tracked.assert_clean(allow_409=True)
                browser.close()


if __name__ == "__main__":
    unittest.main()
