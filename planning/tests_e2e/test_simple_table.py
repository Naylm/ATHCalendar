import re
import unittest
from contextlib import contextmanager

from playwright.sync_api import expect

from planning.tests_e2e.test_ui import (
    SCREENSHOT_DIR,
    LiveServer,
    TrackedPage,
    browser_tests,
    check_no_horizontal_overflow,
    seed_period_script,
)

VIEWPORTS = ((320, 740), (390, 844), (1440, 900))


class SimpleTableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if browser_tests() is None:
            raise unittest.SkipTest("playwright non disponible")

    @contextmanager
    def _server(self):
        with LiveServer() as server:
            server.seed(seed_period_script())
            server.seed(
                "from planning.services import periods\n"
                "from planning.services.actors import Actor\n"
                "from planning.models import Period\n"
                "p = Period.objects.order_by('start_date').first()\n"
                "periods.set_active(p.pk, actor=Actor.bureau())\n"
            )
            yield server

    def _page(self, pw, server, width, height, panels=True):
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": width, "height": height})
        tracked = TrackedPage(context.new_page(), panels=panels)
        tracked.page.goto(server.url + "/")
        tracked.page.wait_for_selector(".event-card", timeout=8000)
        return browser, tracked

    def _seed_names_and_type(self, server, event_id, names=("Test", "Test2", "Test3")):
        names_src = repr(tuple(names))
        server.seed(
            "from planning.services import organizers, registrations, events\n"
            "from planning.services.actors import Actor\n"
            "from planning.models import GameType\n"
            f"for n in {names_src}:\n"
            "    o = organizers.get_or_create_organizer(n)\n"
            f"    registrations.set_registration('{event_id}', o.pk,"
            " 'active', actor=Actor.public(o))\n"
            f"events.update_event('{event_id}', actor=Actor.bureau(),"
            " game_type_id=str(GameType.objects.get(name='Flex').pk))\n"
        )

    def test_compact_cards_viewports(self):
        with self._server() as server, browser_tests()() as pw:
            event_id, cancelled_id = server.query(
                "from planning.models import Event;"
                "print(*[e.pk for e in Event.objects.order_by('date')[:2]])"
            ).split()
            self._seed_names_and_type(server, event_id)
            server.seed(
                "from planning.services import events\n"
                "from planning.services.actors import Actor\n"
                f"e = events.cancel_event('{cancelled_id}', actor=Actor.bureau())\n"
            )
            for width, height in VIEWPORTS:
                browser, tracked = self._page(pw, server, width, height, panels=False)
                page = tracked.page
                check_no_horizontal_overflow(page)
                row = page.locator(f"#date-{event_id}")
                # Au repos : seulement l'essentiel, les outils sont derrière « Modifier ».
                for shown in (".type-view", ".event-names", ".join-btn", ".edit-toggle"):
                    assert row.locator(shown).is_visible(), (width, shown)
                for tool in (
                    ".event-type-select",
                    ".name-registration-form",
                    ".event-note-form",
                    ".remove-registration >> nth=0",
                ):
                    assert not row.locator(tool).is_visible(), (width, tool)
                row_box = row.bounding_box()
                when = row.locator(".event-when").bounding_box()
                people = row.locator(".event-names").bounding_box()
                join = row.locator(".join-btn").bounding_box()
                if width >= 720:
                    # Trois colonnes : date, personnes, actions.
                    assert when["x"] + when["width"] <= people["x"] + 1, (width, when, people)
                    assert people["x"] + people["width"] <= join["x"] + 1, (width, people, join)
                else:
                    assert people["y"] >= when["y"] + when["height"] - 1, (width, when, people)
                    assert join["y"] >= people["y"] + people["height"] - 1, (width, people, join)
                    assert join["width"] >= row_box["width"] / 2, (width, join)
                    assert join["height"] >= 44, (width, join)
                font = row.locator(".organizer-name").first.evaluate(
                    "el => parseFloat(getComputedStyle(el).fontSize)"
                )
                assert font >= 15, (width, font)
                cancelled = page.locator(f"#date-{cancelled_id}")
                expect(cancelled.locator(".event-lock-status")).to_have_text("Annulée")
                assert cancelled.locator("button").count() == 0
                page.screenshot(path=str(SCREENSHOT_DIR / f"compact-cards-{width}.png"))
                row.locator(".edit-toggle").click()
                for tool in (".event-type-select", ".name-registration-form", ".event-note-form"):
                    assert row.locator(tool).is_visible(), (width, tool)
                assert not row.locator(".join-btn").is_visible()
                check_no_horizontal_overflow(page)
                page.screenshot(path=str(SCREENSHOT_DIR / f"edit-panel-{width}.png"))
                tracked.assert_clean()
                browser.close()

    def _weekend_pair(self, server):
        return server.query(
            "from planning.models import Event\n"
            "events = list(Event.objects.order_by('date'))\n"
            "sat = next(e for e in events if e.date.weekday() == 5"
            " and any(o.date.weekday() == 6 and (o.date - e.date).days == 1"
            " for o in events))\n"
            "sun = next(e for e in events"
            " if (e.date - sat.date).days == 1 and e.date.weekday() == 6)\n"
            "nxt = next(e for e in events if e.date > sun.date)\n"
            "nxt_sun = next(e for e in events if e.date > nxt.date)\n"
            "print(sat.pk, sun.pk, nxt.pk, nxt_sun.pk)\n"
        ).split()

    def test_weekend_separators_viewports(self):
        with self._server() as server, browser_tests()() as pw:
            sat_id, sun_id, next_sat_id, _ = self._weekend_pair(server)
            for width, height in VIEWPORTS:
                browser, tracked = self._page(pw, server, width, height)
                page = tracked.page
                check_no_horizontal_overflow(page)
                sat = page.locator(f"#date-{sat_id}")
                sun = page.locator(f"#date-{sun_id}")
                nxt = page.locator(f"#date-{next_sat_id}")
                sat_box = sat.bounding_box()
                sun_box = sun.bounding_box()
                nxt_box = nxt.bounding_box()
                pair_gap = sun_box["y"] - (sat_box["y"] + sat_box["height"])
                assert pair_gap <= 2, (width, pair_gap)
                weekend_gap = nxt_box["y"] - (sun_box["y"] + sun_box["height"])
                assert weekend_gap >= 12, (width, weekend_gap)
                assert "weekend-start" in (nxt.get_attribute("class") or "")
                assert "weekend-start" not in (sun.get_attribute("class") or "")
                page.screenshot(
                    path=str(SCREENSHOT_DIR / f"weekend-separators-{width}.png"),
                    full_page=False,
                )
                tracked.assert_clean()
                browser.close()

    def test_weekend_separator_live_recompute(self):
        with self._server() as server, browser_tests()() as pw:
            _, _, sat_id, sun_id = self._weekend_pair(server)
            browser, tracked = self._page(pw, server, 390, 844)
            page = tracked.page
            row = page.locator(f"#date-{sun_id}")
            row.locator(".name-registration-form input[name=name]").fill("Brouillon")
            server.seed(
                "from planning.services import events\n"
                "from planning.services.actors import Actor\n"
                "from planning.models import Event\n"
                f"e = Event.objects.get(pk='{sat_id}')\n"
                f"events.set_event_hidden('{sat_id}', actor=Actor.bureau(),"
                " is_hidden=True, expected_version=e.version)\n"
            )
            expect(page.locator(f"#date-{sun_id}")).to_have_class(
                re.compile(r"weekend-start"), timeout=8000
            )
            assert (
                page.locator(
                    f"#date-{sun_id} .name-registration-form input[name=name]"
                ).input_value()
                == "Brouillon"
            )
            server.seed(
                "from planning.services import events\n"
                "from planning.services.actors import Actor\n"
                "from planning.models import Event\n"
                f"e = Event.objects.get(pk='{sat_id}')\n"
                f"events.set_event_hidden('{sat_id}', actor=Actor.bureau(),"
                " is_hidden=False, expected_version=e.version)\n"
            )
            expect(page.locator(f"#date-{sat_id}")).to_have_class(
                re.compile(r"weekend-start"), timeout=8000
            )
            expect(page.locator(f"#date-{sun_id}")).not_to_have_class(
                re.compile(r"weekend-start"), timeout=8000
            )
            assert (
                page.locator(
                    f"#date-{sun_id} .name-registration-form input[name=name]"
                ).input_value()
                == "Brouillon"
            )
            tracked.assert_clean()
            browser.close()

    def test_mobile_names_populated_layout(self):
        with self._server() as server, browser_tests()() as pw:
            event_id = server.query(
                "from planning.models import Event;print(Event.objects.order_by('date')[0].pk)"
            )
            self._seed_names_and_type(server, event_id, names=("Test", "BONNIN Melvin"))
            for width, height in ((320, 740), (390, 844), (430, 932)):
                browser = pw.chromium.launch()
                context = browser.new_context(
                    viewport={"width": width, "height": height}, has_touch=True
                )
                tracked = TrackedPage(context.new_page())
                page = tracked.page
                page.goto(server.url + "/")
                page.wait_for_selector(".organizer-name", timeout=8000)
                check_no_horizontal_overflow(page)
                row = page.locator(f"#date-{event_id}")
                names = row.locator(".organizer-name")
                assert names.count() == 2
                boxes = [names.nth(i).bounding_box() for i in range(2)]
                row_box = row.bounding_box()
                for box in boxes:
                    assert box["x"] >= row_box["x"], (width, box)
                    assert box["x"] + box["width"] <= row_box["x"] + row_box["width"], (
                        width,
                        box,
                    )
                expect(row.locator(".event-names")).to_contain_text("BONNIN Melvin")
                for i in range(2):
                    btn = names.nth(i).locator(".remove-registration").bounding_box()
                    assert btn["width"] >= 44 and btn["height"] >= 44, (width, btn)
                organizers = row.locator(".event-organizers").bounding_box()
                date_cell = row.locator(".event-date-cell").bounding_box()
                type_control = row.locator(".event-type-select").bounding_box()
                assert (
                    organizers["y"]
                    >= max(
                        date_cell["y"] + date_cell["height"],
                        type_control["y"] + type_control["height"],
                    )
                    - 1
                ), (width, organizers, date_cell, type_control)
                page.screenshot(
                    path=str(SCREENSHOT_DIR / f"mobile-names-{width}.png"),
                    full_page=False,
                )
                tracked.assert_clean()
                browser.close()
            browser, tracked = self._page(pw, server, 1440, 900)
            tracked.page.screenshot(
                path=str(SCREENSHOT_DIR / "desktop-names-1440.png"), full_page=False
            )
            tracked.assert_clean()
            browser.close()

    def test_live_add_remove_toggles_mobile_layout(self):
        with self._server() as server, browser_tests()() as pw:
            event_id = server.query(
                "from planning.models import Event;print(Event.objects.order_by('date')[0].pk)"
            )
            browser = pw.chromium.launch()
            context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True)
            tracked = TrackedPage(context.new_page())
            page = tracked.page
            page.goto(server.url + "/")
            page.wait_for_selector(".name-registration-form", timeout=8000)
            row = page.locator(f"#date-{event_id}")
            input_el = row.locator(".name-registration-form input[name=name]")
            input_el.fill("Solo")
            input_el.press("Enter")
            expect(row.locator(".organizer-name")).to_have_count(1, timeout=8000)
            org_box = row.locator(".event-organizers").bounding_box()
            date_cell = row.locator(".event-date-cell").bounding_box()
            type_box = row.locator(".event-type-select").bounding_box()
            assert (
                org_box["y"]
                >= max(
                    date_cell["y"] + date_cell["height"],
                    type_box["y"] + type_box["height"],
                )
                - 1
            ), (org_box, date_cell, type_box)
            input_el.fill("Brouillon")
            page.once("dialog", lambda d: d.accept())
            row.locator(".remove-registration").first.click()
            expect(row.locator(".organizer-name")).to_have_count(0, timeout=8000)
            org_box = row.locator(".event-organizers").bounding_box()
            date_cell = row.locator(".event-date-cell").bounding_box()
            assert org_box["y"] >= date_cell["y"] + date_cell["height"] - 1, (
                org_box,
                date_cell,
            )
            assert input_el.input_value() == "Brouillon"
            tracked.assert_clean()
            browser.close()

    def test_long_content_no_overflow(self):
        with self._server() as server, browser_tests()() as pw:
            event_id = server.query(
                "from planning.models import Event;print(Event.objects.order_by('date')[0].pk)"
            )
            long_name = "Prénom-Très-Long-Nom-De-Famille-Quarante"
            self._seed_names_and_type(server, event_id, names=(long_name,))
            server.seed(
                "from planning.models import GameType\n"
                "t = GameType.objects.create(name='TypeDePartieAuNomTresLongPourTester',"
                " code='long-type-test', color='#6b7c4a', is_active=True)\n"
                "from planning.services import events\n"
                "from planning.services.actors import Actor\n"
                f"events.update_event('{event_id}', actor=Actor.bureau(),"
                " game_type_id=str(t.pk))\n"
            )
            for width, height in ((320, 740), (1440, 900)):
                browser, tracked = self._page(pw, server, width, height)
                page = tracked.page
                check_no_horizontal_overflow(page)
                row = page.locator(f"#date-{event_id}")
                expect(row.locator(".event-names")).to_contain_text(long_name[:20])
                page.screenshot(
                    path=str(SCREENSHOT_DIR / f"spreadsheet-long-{width}.png"),
                    full_page=False,
                )
                tracked.assert_clean()
                browser.close()


if __name__ == "__main__":
    unittest.main()
