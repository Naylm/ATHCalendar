import csv
from datetime import date

from django.conf import settings as django_settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import forms, selectors
from .errors import Conflict, ServiceError, ValidationFailed
from .middleware import source_key
from .models import (
    AuditEntry,
    Event,
    GameType,
    Organizer,
    Period,
    Registration,
    SiteSettings,
)
from .permissions import actor_for_request, bureau_page, is_bureau
from .services import events as event_services
from .services import organizers as organizer_services
from .services import period_deletion, rate_limits
from .services import periods as period_services
from .services import registrations as registration_services
from .services import types as type_services


def _flash_error(request, exc):
    messages.error(request, exc.message)


def _bureau_actor(request):
    return actor_for_request(request)


@never_cache
@require_http_methods(["GET", "POST"])
def bureau_login(request):
    if is_bureau(request.user):
        return redirect("/bureau/")
    form = forms.LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        allowed = rate_limits.hit(
            category="bureau_login",
            key=source_key(getattr(request, "source_ip", "")),
            limit=django_settings.BUREAU_LOGIN_LIMIT,
            window_seconds=django_settings.BUREAU_LOGIN_WINDOW,
        )
        if not allowed:
            messages.error(request, "Trop de tentatives ; veuillez réessayer plus tard.")
        else:
            user = authenticate(
                request,
                username="bureau",
                password=form.cleaned_data["password"],
            )
            if user is not None and is_bureau(user):
                login(request, user)
                return redirect("/bureau/")
            messages.error(request, "Mot de passe incorrect.")
    return render(request, "bureau/login.html", {"form": form})


@never_cache
@require_POST
def bureau_logout(request):
    logout(request)
    return redirect("/")


@bureau_page
@require_GET
def dashboard(request):
    periods = selectors.bureau_periods()
    return render(
        request,
        "bureau/dashboard.html",
        {"periods": periods, "settings": SiteSettings.get()},
    )


def _semester(year, half):
    first = half == 1
    return {
        "label": f"Semestre {half} — {year}",
        "start_date": date(year, 1 if first else 7, 1),
        "end_date": date(year, 6, 30) if first else date(year, 12, 31),
    }


def _upcoming_semesters(today):
    """Semestre en cours et les deux suivants, proposés en un clic."""
    index = today.year * 2 + (today.month > 6)
    return [
        {"year": n // 2, "half": n % 2 + 1, **_semester(n // 2, n % 2 + 1)}
        for n in range(index, index + 3)
    ]


@bureau_page
@require_http_methods(["GET", "POST"])
def period_create(request):
    initial = None
    preview = None
    today = timezone.localdate()
    semesters = _upcoming_semesters(today)
    if request.method == "GET" and request.GET.get("semestre") in ("1", "2"):
        year = request.GET.get("annee", "")
        year = int(year) if year.isascii() and year.isdigit() and len(year) == 4 else today.year
        try:
            initial = _semester(year, int(request.GET["semestre"]))
        except ValueError:
            messages.error(request, "Année invalide.")
        else:
            preview = period_services.preview_period(
                start_date=initial["start_date"], end_date=initial["end_date"]
            )
    form = forms.PeriodCreateForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        action = request.POST.get("action", "preview")
        preview = period_services.preview_period(
            start_date=form.cleaned_data["start_date"],
            end_date=form.cleaned_data["end_date"],
        )
        if action == "create":
            if not form.cleaned_data["previewed"]:
                messages.error(
                    request,
                    "Prévisualisez les week-ends avant de créer le planning.",
                )
                return render(
                    request,
                    "bureau/period_form.html",
                    {"form": form, "preview": preview, "semesters": semesters},
                )
            try:
                period_services.create_period(
                    actor=_bureau_actor(request),
                    label=form.cleaned_data["label"],
                    start_date=form.cleaned_data["start_date"],
                    end_date=form.cleaned_data["end_date"],
                    creation_key=form.cleaned_data["creation_key"],
                    selected_dates=form.cleaned_data["selected_dates"],
                    confirm_overlap=form.cleaned_data["confirm_overlap"],
                )
                messages.success(request, "Planning créé.")
                return redirect("/bureau/")
            except Conflict as exc:
                if exc.code == "overlap":
                    messages.warning(request, exc.message)
                else:
                    _flash_error(request, exc)
            except ServiceError as exc:
                _flash_error(request, exc)
    return render(
        request,
        "bureau/period_form.html",
        {"form": form, "preview": preview, "semesters": semesters},
    )


def _selection_candidates(period, staffing):
    if period.is_archived:
        return []
    if staffing == "hidden":
        return list(selectors.bureau_management_events(period, "hidden"))
    action_filter = staffing if staffing in selectors.BUREAU_STAFFING_VALUES else "all"
    return list(selectors.bureau_cleanup_events(period, action_filter))


def _period_detail_context(
    period, staffing, filter_form=None, selection_form=None, checked=None, empty=False
):
    try:
        events = [] if empty else list(selectors.bureau_management_events(period, staffing))
    except ValidationFailed:
        events = []
    eligible = set() if empty else {event.pk for event in _selection_candidates(period, staffing)}
    selectors.mark_weekends(events)
    for event in events:
        event.payload = selectors.event_payload(event)
        event.selectable = event.pk in eligible
        event.checked = bool(event.selectable and checked is not None and str(event.pk) in checked)
    if filter_form is None:
        filter_form = forms.PeriodManagementFilterForm(initial={"staffing": staffing})
    return {
        "period": period,
        "staffing": staffing,
        "events": events,
        "has_eligible": bool(eligible),
        "filter_form": filter_form,
        "selection_form": selection_form,
        "expected_revision": period.revision,
        "missing_dates": (
            [] if period.is_archived else period_services.missing_weekend_dates(period)
        ),
        "form": forms.PeriodEditForm(
            initial={
                "label": period.label,
                "start_date": period.start_date,
                "end_date": period.end_date,
                "expected_version": period.version,
            }
        ),
        "event_form": forms.EventForm(
            initial={
                "min_organizers": SiteSettings.get().default_min_organizers,
                "capacity": SiteSettings.get().default_capacity,
            }
        ),
        "game_types": GameType.objects.filter(is_active=True),
    }


def _period_selection(request, period):
    detail_url = f"/bureau/periodes/{period.pk}/"
    filter_form = forms.PeriodManagementFilterForm({"staffing": request.POST.get("staffing", "")})
    if not filter_form.is_valid():
        period.refresh_from_db()
        default = "history" if period.is_archived else "all"
        context = _period_detail_context(period, default, filter_form=filter_form, empty=True)
        return render(request, "bureau/period_detail.html", context)
    staffing = filter_form.cleaned_data["staffing"]
    if period.is_archived:
        messages.error(request, "La période est archivée ; les dates sont en lecture seule.")
        return redirect(f"{detail_url}?staffing={staffing}")
    candidates = _selection_candidates(period, staffing)
    form = forms.PeriodSelectionForm(request.POST, candidates=candidates)
    action_filter = staffing if staffing in selectors.BUREAU_STAFFING_VALUES else "all"
    if form.is_valid():
        try:
            selection_action = form.cleaned_data["selection_action"]
            if selection_action == "hide":
                changed = period_services.hide_selected_dates(
                    period.pk,
                    actor=_bureau_actor(request),
                    event_ids=form.cleaned_data["event_ids"],
                    staffing_filter=action_filter,
                    expected_revision=form.cleaned_data["expected_revision"],
                )
                messages.success(request, f"{len(changed)} date(s) masquée(s).")
            else:
                changed = period_services.unhide_selected_dates(
                    period.pk,
                    actor=_bureau_actor(request),
                    event_ids=form.cleaned_data["event_ids"],
                    expected_revision=form.cleaned_data["expected_revision"],
                )
                messages.success(
                    request,
                    f"{len(changed)} date(s) réaffichée(s). Les inscriptions restent fermées.",
                )
        except ServiceError as exc:
            _flash_error(request, exc)
            period.refresh_from_db()
            context = _period_detail_context(
                period,
                staffing,
                filter_form=filter_form,
                checked=set(request.POST.getlist("event_ids")),
            )
            return render(request, "bureau/period_detail.html", context)
        return redirect(f"{detail_url}?staffing={staffing}")
    period.refresh_from_db()
    context = _period_detail_context(
        period,
        staffing,
        filter_form=filter_form,
        selection_form=form,
        checked=set(request.POST.getlist("event_ids")),
    )
    return render(request, "bureau/period_detail.html", context)


def _wants_json(request):
    return "application/json" in request.headers.get("Accept", "")


def _event_state(event):
    return {
        "id": str(event.pk),
        "is_hidden": event.is_hidden,
        "availability": event.availability,
        "version": event.version,
        "registrations_open": selectors.public_event_interactive(event),
    }


def _json_conflict(exc, event_id, period):
    """Erreur métier accompagnée de l'état à jour, pour réaligner la ligne affichée."""
    period.refresh_from_db()
    body = {
        "error": {"code": exc.code, "message": exc.message},
        "revision": period.revision,
    }
    target = Event.objects.filter(pk=event_id, period=period).first()
    if target is not None:
        body["event"] = _event_state(target)
    return JsonResponse(body, status=exc.status)


def _form_error(form):
    """Premier message d'erreur d'un formulaire, préfixé du libellé du champ."""
    for name, errors in form.errors.items():
        label = form.fields[name].label if name in form.fields else None
        return f"{label} : {errors[0]}" if label else errors[0]
    return "Formulaire invalide."


def _date_visibility(request, period):
    wants_json = _wants_json(request)
    staffing = request.POST.get("staffing", "")
    if staffing not in selectors.BUREAU_MANAGEMENT_VALUES:
        staffing = "history" if period.is_archived else "all"

    def _redirect():
        return redirect(f"/bureau/periodes/{period.pk}/?staffing={staffing}")

    form = forms.DateVisibilityForm(request.POST)
    if not form.is_valid():
        if wants_json:
            return JsonResponse(
                {
                    "error": {
                        "code": "invalid",
                        "message": "Paramètres de visibilité invalides.",
                    }
                },
                status=400,
            )
        messages.error(request, "Paramètres de visibilité invalides.")
        return _redirect()
    try:
        event = period_services.set_date_visibility(
            period.pk,
            form.cleaned_data["event_id"],
            actor=_bureau_actor(request),
            is_visible=form.cleaned_data["visible"],
            expected_revision=form.cleaned_data["expected_revision"],
            expected_version=form.cleaned_data["expected_version"],
        )
    except ServiceError as exc:
        if wants_json:
            return _json_conflict(exc, form.cleaned_data["event_id"], period)
        _flash_error(request, exc)
        return _redirect()
    period.refresh_from_db()
    if wants_json:
        return JsonResponse({"event": _event_state(event), "revision": period.revision})
    messages.success(request, "Visibilité mise à jour.")
    return _redirect()


@bureau_page
@require_http_methods(["GET", "POST"])
def period_detail(request, period_id):
    try:
        period = period_services.get_period(period_id)
    except ServiceError as exc:
        _flash_error(request, exc)
        return redirect("/bureau/")
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "visibility":
            return _date_visibility(request, period)
        if action == "selection":
            return _period_selection(request, period)
        try:
            if action == "update":
                form = forms.PeriodEditForm(request.POST)
                if form.is_valid():
                    period_services.update_period(
                        period.pk,
                        actor=_bureau_actor(request),
                        expected_version=form.cleaned_data["expected_version"],
                        label=form.cleaned_data["label"],
                        start_date=form.cleaned_data["start_date"],
                        end_date=form.cleaned_data["end_date"],
                    )
                    messages.success(request, "Période enregistrée.")
                else:
                    messages.error(request, _form_error(form))
            elif action == "set_active":
                period_services.set_active(period.pk, actor=_bureau_actor(request))
                messages.success(request, "Le planning public affiche maintenant cette période.")
            elif action == "archive":
                period_services.archive(period.pk, actor=_bureau_actor(request))
                messages.success(request, "Période archivée.")
            elif action == "reopen":
                period_services.reopen(period.pk, actor=_bureau_actor(request))
                messages.success(request, "Période rouverte.")
            elif action == "generate_missing":
                try:
                    chosen = [
                        date.fromisoformat(value) for value in request.POST.getlist("missing_dates")
                    ]
                except ValueError:
                    raise ValidationFailed("Sélection de dates invalide.") from None
                if not chosen:
                    messages.info(request, "Aucune date cochée ; rien n'a été créé.")
                else:
                    period_services.complete_missing_weekends(
                        period.pk,
                        actor=_bureau_actor(request),
                        selected_dates=chosen,
                    )
                    messages.success(request, f"{len(chosen)} date(s) ajoutée(s).")
            elif action in ("close_all", "open_all"):
                messages.info(request, "La fermeture des inscriptions est désactivée.")
        except ServiceError as exc:
            _flash_error(request, exc)
        return redirect(f"/bureau/periodes/{period.pk}/")
    period.refresh_from_db()
    default = "history" if period.is_archived else "all"
    if "staffing" in request.GET:
        filter_form = forms.PeriodManagementFilterForm(request.GET)
        if filter_form.is_valid():
            context = _period_detail_context(
                period, filter_form.cleaned_data["staffing"], filter_form=filter_form
            )
        else:
            context = _period_detail_context(period, default, filter_form=filter_form, empty=True)
    else:
        context = _period_detail_context(period, default)
    return render(request, "bureau/period_detail.html", context)


@bureau_page
@require_http_methods(["GET", "POST"])
def period_finalize(request, period_id):
    try:
        period = period_services.get_period(period_id)
    except ServiceError as exc:
        _flash_error(request, exc)
        return redirect("/bureau/")
    messages.info(request, "La visibilité se gère directement avec les cases du planning.")
    return redirect(f"/bureau/periodes/{period.pk}/")


def _cleanup_context(period, staffing, filter_form=None, form=None, checked=None):
    try:
        events = list(selectors.bureau_cleanup_events(period, staffing))
    except ValidationFailed:
        events = []
    for event in events:
        event.payload = selectors.event_payload(event)
        event.checked = checked is None or str(event.pk) in checked
    if filter_form is None:
        filter_form = forms.DateCleanupFilterForm(initial={"staffing": staffing})
    return {
        "period": period,
        "staffing": staffing,
        "events": events,
        "filter_form": filter_form,
        "form": form,
        "expected_revision": period.revision,
    }


@bureau_page
@require_http_methods(["GET", "POST"])
def period_cleanup(request, period_id):
    try:
        period = period_services.get_period(period_id)
    except ServiceError as exc:
        _flash_error(request, exc)
        return redirect("/bureau/")
    detail_url = f"/bureau/periodes/{period.pk}/"
    if period.is_archived and request.method == "GET":
        messages.error(request, "La période est archivée ; les dates sont en lecture seule.")
        return redirect(detail_url)
    if request.method == "GET":
        if "staffing" in request.GET:
            filter_form = forms.DateCleanupFilterForm(request.GET)
            if filter_form.is_valid():
                staffing = filter_form.cleaned_data["staffing"]
                context = _cleanup_context(period, staffing, filter_form=filter_form)
            else:
                context = _cleanup_context(period, "none", filter_form=filter_form)
                context["events"] = []
        else:
            context = _cleanup_context(period, "none")
        return render(request, "bureau/period_cleanup.html", context)
    filter_form = forms.DateCleanupFilterForm({"staffing": request.POST.get("staffing", "")})
    if not filter_form.is_valid():
        context = _cleanup_context(period, "none", filter_form=filter_form)
        context["events"] = []
        return render(request, "bureau/period_cleanup.html", context)
    staffing = filter_form.cleaned_data["staffing"]
    candidates = list(selectors.bureau_cleanup_events(period, staffing))
    form = forms.DateCleanupForm(request.POST, candidates=candidates)
    if form.is_valid():
        try:
            changed = period_services.hide_selected_dates(
                period.pk,
                actor=_bureau_actor(request),
                event_ids=form.cleaned_data["event_ids"],
                staffing_filter=form.cleaned_data["staffing"],
                expected_revision=form.cleaned_data["expected_revision"],
            )
        except ServiceError as exc:
            _flash_error(request, exc)
            period.refresh_from_db()
            context = _cleanup_context(
                period,
                staffing,
                filter_form=filter_form,
                checked=set(request.POST.getlist("event_ids")),
            )
            return render(request, "bureau/period_cleanup.html", context)
        messages.success(request, f"{len(changed)} date(s) masquée(s).")
        return redirect(detail_url)
    period.refresh_from_db()
    context = _cleanup_context(
        period,
        staffing,
        filter_form=filter_form,
        form=form,
        checked=set(request.POST.getlist("event_ids")),
    )
    return render(request, "bureau/period_cleanup.html", context)


@bureau_page
@require_http_methods(["GET", "POST"])
def period_delete(request, period_id):
    try:
        preview = period_deletion.deletion_preview(period_id, actor=_bureau_actor(request))
    except ServiceError as exc:
        _flash_error(request, exc)
        return redirect("/bureau/")
    context = {"preview": preview, "form": None}
    if preview.period.is_archived:
        return render(request, "bureau/period_delete.html", context)
    delete_url = f"/bureau/periodes/{preview.period.pk}/supprimer/"
    if request.method == "GET":
        context["form"] = forms.PeriodDeleteForm(
            initial={
                "expected_version": preview.period.version,
                "expected_revision": preview.period.revision,
            }
        )
        return render(request, "bureau/period_delete.html", context)
    form = forms.PeriodDeleteForm(request.POST)
    if form.is_valid():
        try:
            period_deletion.delete_period(
                period_id,
                actor=_bureau_actor(request),
                expected_version=form.cleaned_data["expected_version"],
                expected_revision=form.cleaned_data["expected_revision"],
                confirmation_label=form.cleaned_data["confirmation_label"],
                confirm_delete=form.cleaned_data["confirm_delete"],
            )
        except ServiceError as exc:
            _flash_error(request, exc)
            return redirect(delete_url)
        messages.success(
            request,
            f"Période « {preview.period.label} » supprimée définitivement.",
        )
        return redirect("/bureau/")
    context["form"] = form
    return render(request, "bureau/period_delete.html", context)


@bureau_page
@require_http_methods(["POST"])
def event_create(request, period_id):
    try:
        period = period_services.get_period(period_id)
        form = forms.EventForm(request.POST)
        if form.is_valid():
            event_services.create_event(
                period.pk,
                actor=_bureau_actor(request),
                date_value=form.cleaned_data["date"],
                game_type_id=(
                    form.cleaned_data["game_type"].pk if form.cleaned_data["game_type"] else None
                ),
                title=form.cleaned_data["title"],
                public_note=form.cleaned_data["public_note"],
                min_organizers=form.cleaned_data["min_organizers"],
                capacity=form.cleaned_data["capacity"],
            )
            messages.success(request, "Date ajoutée.")
        else:
            messages.error(request, _form_error(form))
    except ServiceError as exc:
        _flash_error(request, exc)
    return redirect(f"/bureau/periodes/{period_id}/")


@bureau_page
@require_http_methods(["GET", "POST"])
def event_edit(request, event_id):
    try:
        event = event_services.get_event(event_id)
    except ServiceError as exc:
        _flash_error(request, exc)
        return redirect("/bureau/")
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "update":
                form = forms.EventForm(request.POST)
                if form.is_valid():
                    event_services.update_event(
                        event.pk,
                        actor=_bureau_actor(request),
                        expected_version=form.cleaned_data["expected_version"],
                        date_value=form.cleaned_data["date"],
                        game_type_id=(
                            form.cleaned_data["game_type"].pk
                            if form.cleaned_data["game_type"]
                            else None
                        ),
                        title=form.cleaned_data["title"],
                        public_note=form.cleaned_data["public_note"],
                        min_organizers=form.cleaned_data["min_organizers"],
                        capacity=form.cleaned_data["capacity"],
                    )
                    messages.success(request, "Date enregistrée.")
                else:
                    messages.error(request, _form_error(form))
            elif action == "availability":
                availability_form = forms.AvailabilityForm(request.POST)
                if not availability_form.is_valid():
                    raise ValidationFailed("Disponibilité ou version invalide.")
                event_services.set_event_availability(
                    event.pk,
                    actor=_bureau_actor(request),
                    **availability_form.cleaned_data,
                )
                if _wants_json(request):
                    event.refresh_from_db()
                    return JsonResponse(
                        {"event": _event_state(event), "revision": event.period.revision}
                    )
                messages.success(request, "Disponibilité de la date mise à jour.")
                if request.POST.get("return_to_period") == "1":
                    return redirect(f"/bureau/periodes/{event.period_id}/")
            elif action == "cancel":
                event_services.cancel_event(event.pk, actor=_bureau_actor(request))
                messages.success(request, "Date annulée.")
            elif action == "restore":
                event_services.restore_event(event.pk, actor=_bureau_actor(request))
                messages.success(request, "Date rétablie.")
            elif action in ("open", "close"):
                messages.info(request, "La fermeture des inscriptions est désactivée.")
            elif action in ("hide", "unhide"):
                try:
                    expected = int(request.POST.get("expected_version", ""))
                except (ValueError, TypeError):
                    raise ValidationFailed("Version invalide.") from None
                event_services.set_event_hidden(
                    event.pk,
                    actor=_bureau_actor(request),
                    is_hidden=action == "hide",
                    expected_version=expected,
                )
                messages.success(
                    request, "Date masquée." if action == "hide" else "Date réaffichée."
                )
            elif action == "registration":
                reg_form = forms.BureauRegistrationForm(request.POST)
                if reg_form.is_valid():
                    actor = _bureau_actor(request)
                    organizer_id = reg_form.cleaned_data["organizer"]
                    if organizer_id is None:
                        organizer_id = organizer_services.get_or_create_organizer(
                            reg_form.cleaned_data["organizer_name"], actor=actor
                        ).pk
                    registration_services.set_registration(
                        event.pk,
                        organizer_id,
                        reg_form.cleaned_data["state"],
                        actor=actor,
                        # Champ absent du formulaire : la note existante est conservée.
                        note=reg_form.cleaned_data["note"] if "note" in request.POST else None,
                        experience_level=(
                            reg_form.cleaned_data["experience_level"] or None
                            if reg_form.cleaned_data["state"] == "active"
                            else None
                        ),
                    )
                    messages.success(request, "Inscriptions mises à jour.")
                else:
                    messages.error(request, _form_error(reg_form))
        except ServiceError as exc:
            if action == "availability" and _wants_json(request):
                return _json_conflict(exc, event.pk, event.period)
            _flash_error(request, exc)
        return redirect(f"/bureau/dates/{event.pk}/")
    event.refresh_from_db()
    form = forms.EventForm(
        initial={
            "date": event.date,
            "game_type": event.game_type_id,
            "title": event.title,
            "public_note": event.public_note,
            "min_organizers": event.min_organizers,
            "capacity": event.capacity,
            "expected_version": event.version,
        }
    )
    regs = event.registrations.select_related("organizer").order_by("created_at")
    return render(
        request,
        "bureau/event_form.html",
        {
            "event": event,
            "form": form,
            "registrations": regs,
            "organizers": Organizer.objects.filter(
                is_active=True, merged_into__isnull=True
            ).order_by("name"),
        },
    )


@bureau_page
@require_http_methods(["POST"])
def events_batch(request, period_id):
    try:
        period = period_services.get_period(period_id)
        form = forms.EventsBatchForm(
            request.POST,
            period=period,
            types=GameType.objects.filter(is_active=True),
        )
        if not form.is_valid():
            messages.error(request, "Paramètres groupés invalides.")
            return redirect(f"/bureau/periodes/{period_id}/")
        capacity_mode = form.cleaned_data["capacity_mode"]
        capacity = event_services.UNSET
        if capacity_mode == "unlimited":
            capacity = None
        elif capacity_mode == "value":
            capacity = form.cleaned_data["capacity_value"]
            if capacity is None:
                messages.error(request, "Indiquez une valeur de capacité.")
                return redirect(f"/bureau/periodes/{period_id}/")
        if form.cleaned_data["registrations"]:
            messages.error(request, "La fermeture des inscriptions est désactivée.")
            return redirect(f"/bureau/periodes/{period_id}/")
        result = event_services.batch_update(
            form.cleaned_data["event_ids"],
            actor=_bureau_actor(request),
            game_type_id=form.cleaned_data["game_type"],
            min_organizers=form.cleaned_data["min_organizers"],
            capacity=capacity,
            registrations_open=None,
            cancel=(
                {"cancel": True, "restore": False}.get(form.cleaned_data["status"])
                if form.cleaned_data["status"]
                else None
            ),
            expected_versions=form.cleaned_data["versions_json"],
        )
        for skipped in result["skipped"]:
            messages.warning(request, skipped["reason"])
        if result["updated"]:
            messages.success(request, f"{len(result['updated'])} date(s) mise(s) à jour.")
    except ServiceError as exc:
        _flash_error(request, exc)
    return redirect(f"/bureau/periodes/{period_id}/")


@bureau_page
@require_http_methods(["GET", "POST"])
def organizers_list(request):
    return redirect("/bureau/")


@bureau_page
@require_http_methods(["GET", "POST"])
def types_list(request):
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            form = forms.GameTypeForm(request.POST)
            if form.is_valid():
                try:
                    type_services.create_type(actor=_bureau_actor(request), **form.cleaned_data)
                except ServiceError as exc:
                    known = next((key for key in exc.fields if key in form.fields), None)
                    form.add_error(known, exc.message)
                else:
                    return redirect("/bureau/types/")
            return render(
                request,
                "bureau/types.html",
                {
                    "types": GameType.objects.order_by("name"),
                    "form": form,
                    "palette": type_services.COLOR_PALETTE,
                },
            )
        try:
            if action == "edit":
                form = forms.GameTypeEditForm(request.POST)
                if form.is_valid():
                    type_services.update_type(
                        request.POST["type"],
                        actor=_bureau_actor(request),
                        **form.cleaned_data,
                    )
                else:
                    messages.error(request, "Formulaire de type invalide.")
            elif action == "deactivate":
                type_services.set_type_active(
                    request.POST["type"], actor=_bureau_actor(request), active=False
                )
            elif action == "activate":
                type_services.set_type_active(
                    request.POST["type"], actor=_bureau_actor(request), active=True
                )
        except ServiceError as exc:
            _flash_error(request, exc)
        return redirect("/bureau/types/")
    return render(
        request,
        "bureau/types.html",
        {
            "types": GameType.objects.order_by("name"),
            "form": forms.GameTypeForm(),
            "palette": type_services.COLOR_PALETTE,
        },
    )


@bureau_page
@never_cache
@require_http_methods(["GET", "POST"])
def type_delete(request, type_id):
    try:
        preview = type_services.deletion_preview(type_id, actor=_bureau_actor(request))
    except ServiceError as exc:
        _flash_error(request, exc)
        return redirect("/bureau/types/")
    context = {"preview": preview, "form": None}
    if preview.event_count > 0:
        return render(request, "bureau/type_delete.html", context)
    delete_url = f"/bureau/types/{preview.game_type.pk}/supprimer/"
    if request.method == "GET":
        context["form"] = forms.TypeDeleteForm()
        return render(request, "bureau/type_delete.html", context)
    form = forms.TypeDeleteForm(request.POST)
    if form.is_valid():
        try:
            type_services.delete_type(
                type_id,
                actor=_bureau_actor(request),
                confirmation_code=form.cleaned_data["confirmation_code"],
                confirm_delete=form.cleaned_data["confirm_delete"],
            )
        except ServiceError as exc:
            _flash_error(request, exc)
            return redirect(delete_url)
        messages.success(request, f"Type « {preview.game_type.name} » supprimé définitivement.")
        return redirect("/bureau/types/")
    context["form"] = form
    return render(request, "bureau/type_delete.html", context)


@bureau_page
@require_GET
def journal(request):
    entries = AuditEntry.objects.order_by("-created_at")
    if request.GET.get("period"):
        try:
            period = period_services.get_period(request.GET["period"])
        except ServiceError:
            messages.error(request, "Période de filtre invalide.")
            period = None
        if period is not None:
            event_ids = [str(pk) for pk in period.events.values_list("pk", flat=True)]
            reg_ids = [
                str(pk)
                for pk in Registration.objects.filter(event__period=period).values_list(
                    "pk", flat=True
                )
            ]
            entries = entries.filter(
                Q(target_type="Period", target_id=str(period.pk))
                | Q(target_type="Event", target_id__in=event_ids)
                | Q(target_type="Registration", target_id__in=reg_ids)
            )
    if request.GET.get("event"):
        try:
            event = event_services.get_event(request.GET["event"])
        except ServiceError:
            messages.error(request, "Date de filtre invalide.")
            event = None
        if event is not None:
            reg_ids = [str(pk) for pk in event.registrations.values_list("pk", flat=True)]
            entries = entries.filter(
                Q(target_type="Event", target_id=str(event.pk))
                | Q(target_type="Registration", target_id__in=reg_ids)
            )
    if request.GET.get("action"):
        entries = entries.filter(action__icontains=request.GET["action"])
    if request.GET.get("pseudo"):
        pseudo = request.GET["pseudo"].strip()
        matched_ids = [
            str(pk)
            for pk in Organizer.objects.filter(name__icontains=pseudo).values_list("pk", flat=True)
        ]
        matched_ids += [
            str(pk)
            for pk in Organizer.objects.filter(merged_into_id__in=matched_ids).values_list(
                "pk", flat=True
            )
        ]
        entries = entries.filter(
            Q(actor_label__icontains=pseudo)
            | Q(target_type="Organizer", target_id__in=matched_ids)
            | Q(
                target_type="Registration",
                target_id__in=[
                    str(pk)
                    for pk in Registration.objects.filter(organizer_id__in=matched_ids).values_list(
                        "pk", flat=True
                    )
                ],
            )
        )
    return render(
        request,
        "bureau/journal.html",
        {
            "entries": entries[:500],
            "periods": Period.objects.order_by("start_date"),
        },
    )


def _csv_safe(value):
    text = "" if value is None else str(value)
    stripped = text.lstrip()
    if stripped.startswith(("=", "+", "-", "@")) or text[:1] in ("\t", "\r"):
        return "'" + text
    return text


@bureau_page
@require_GET
def export_period_csv(request, period_id):
    try:
        period = period_services.get_period(period_id)
    except ServiceError as exc:
        return JsonResponse({"error": exc.message}, status=exc.status)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="periode-{period.pk}.csv"'
    writer = csv.writer(response)
    writer.writerow(
        [
            "date",
            "type",
            "titre",
            "statut",
            "inscriptions_ouvertes",
            "minimum",
            "capacité",
            "pseudo",
            "état",
            "note",
            "disponibilité",
        ]
    )
    for event in selectors.period_events(period):
        regs = list(event.registrations.all())
        if not regs:
            writer.writerow(
                [
                    _csv_safe(event.date),
                    _csv_safe(event.type_label),
                    _csv_safe(event.title),
                    event.status,
                    event.registrations_open,
                    event.min_organizers,
                    event.capacity or "",
                    "",
                    "",
                    "",
                    event.availability,
                ]
            )
        for reg in regs:
            writer.writerow(
                [
                    _csv_safe(event.date),
                    _csv_safe(event.type_label),
                    _csv_safe(event.title),
                    event.status,
                    event.registrations_open,
                    event.min_organizers,
                    event.capacity or "",
                    _csv_safe(reg.organizer_name),
                    reg.state,
                    _csv_safe(reg.note),
                    event.availability,
                ]
            )
    return response


@bureau_page
@require_GET
def export_business_json(request):
    site = SiteSettings.get()
    data = {
        "schema_version": 1,
        "exported_at": timezone.now().isoformat(),
        "site": {
            "site_name": site.site_name,
            "active_period_id": (str(site.active_period_id) if site.active_period_id else None),
            "default_min_organizers": site.default_min_organizers,
            "default_capacity": site.default_capacity,
        },
        "periods": [
            {
                "id": str(p.pk),
                "label": p.label,
                "start_date": p.start_date.isoformat(),
                "end_date": p.end_date.isoformat(),
                "archived_at": p.archived_at.isoformat() if p.archived_at else None,
                "version": p.version,
                "revision": p.revision,
            }
            for p in Period.objects.order_by("start_date")
        ],
        "game_types": [
            {
                "id": str(t.pk),
                "code": t.code,
                "name": t.name,
                "description": t.description,
                "color": t.color,
                "is_active": t.is_active,
            }
            for t in GameType.objects.all()
        ],
        "organizers": [
            {
                "id": str(o.pk),
                "name": o.name,
                "is_active": o.is_active,
                "merged_into": str(o.merged_into_id) if o.merged_into_id else None,
            }
            for o in Organizer.objects.all()
        ],
        "events": [
            {
                "id": str(e.pk),
                "period_id": str(e.period_id),
                "date": e.date.isoformat(),
                "game_type_id": (str(e.game_type_id) if e.game_type_id else None),
                "type_label": e.type_label,
                "title": e.title,
                "public_note": e.public_note,
                "min_organizers": e.min_organizers,
                "capacity": e.capacity,
                "origin": e.origin,
                "status": e.status,
                "registrations_open": e.registrations_open,
                "availability": e.availability,
                "is_hidden": e.is_hidden,
                "version": e.version,
            }
            for e in Event.objects.order_by("date")
        ],
        "registrations": [
            {
                "id": str(r.pk),
                "event_id": str(r.event_id),
                "organizer_id": str(r.organizer_id),
                "organizer_name": r.organizer_name,
                "state": r.state,
                "note": r.note,
                "version": r.version,
                "created_at": r.created_at.isoformat(),
            }
            for r in Registration.objects.order_by("created_at")
        ],
        "audit": [
            {
                "id": str(a.pk),
                "created_at": a.created_at.isoformat(),
                "actor_type": a.actor_type,
                "actor_label": a.actor_label,
                "action": a.action,
                "target_type": a.target_type,
                "target_id": a.target_id,
                "before": a.before,
                "after": a.after,
                "request_id": a.request_id,
            }
            for a in AuditEntry.objects.order_by("created_at")
        ],
    }
    response = JsonResponse(data)
    response["Content-Disposition"] = 'attachment; filename="athcalendar-export.json"'
    return response


@bureau_page
@require_http_methods(["GET", "POST"])
def password_change(request):
    form = forms.PasswordChangeBureauForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = request.user
        if not user.check_password(form.cleaned_data["current_password"]):
            messages.error(request, "Mot de passe actuel incorrect.")
        else:
            user.set_password(form.cleaned_data["new_password"])
            user.save()
            logout(request)
            messages.success(request, "Mot de passe modifié ; veuillez vous reconnecter.")
            return redirect("/bureau/connexion/")
    return render(request, "bureau/password.html", {"form": form})


@bureau_page
@require_http_methods(["GET", "POST"])
def site_settings(request):
    site = SiteSettings.get()
    form = forms.SiteSettingsForm(
        request.POST if request.method == "POST" else None,
        initial={
            "site_name": site.site_name,
            "default_min_organizers": site.default_min_organizers,
            "default_capacity": site.default_capacity,
        },
    )
    if request.method == "POST" and form.is_valid():
        try:
            period_services.update_settings(
                actor=_bureau_actor(request),
                site_name=form.cleaned_data["site_name"],
                default_min_organizers=form.cleaned_data["default_min_organizers"],
                default_capacity=form.cleaned_data["default_capacity"],
            )
        except ServiceError as exc:
            _flash_error(request, exc)
        else:
            messages.success(request, "Réglages enregistrés.")
            return redirect("bureau_settings")
    return render(request, "bureau/settings.html", {"form": form})
