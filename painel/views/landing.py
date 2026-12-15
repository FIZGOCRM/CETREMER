import json
from copy import deepcopy

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from core.decorators import painel_required
from courses.models import Course, CourseMaterial, LessonMaterial
from landing import services
from landing.models import LandingMedia, LandingRevision
from landing.views import render_page


class MediaMetadataForm(forms.Form):
    label = forms.CharField(max_length=120, required=False)
    alt = forms.CharField(max_length=160, required=False)
    caption = forms.CharField(max_length=160, required=False)
    decorative = forms.BooleanField(required=False)
    focal_x = forms.IntegerField(min_value=0, max_value=100, required=False)
    focal_y = forms.IntegerField(min_value=0, max_value=100, required=False)

    def metadata(self):
        values = self.cleaned_data.copy()
        for key in ("focal_x", "focal_y"):
            if values[key] is None:
                values[key] = 50
        return values


def _can_edit(user):
    return user.role == "ADMIN" or user.has_perm("landing.change_landing")


def _can_publish(user):
    return user.role == "ADMIN" or user.has_perm("landing.publish_landing")


def _generation(request, site):
    if request.POST.get("generation") != str(site.generation):
        raise services.StaleDraft()
    return site.generation


def _section_summary(part):
    data = part.get("data", {})
    keys = {
        "hero": ("cards", "cartão", "cartões"), "chooser": ("entries", "família", "famílias"),
        "family:acls": ("turmas", "turma", "turmas"), "family:pals": ("turmas", "turma", "turmas"),
        "learn": ("steps", "etapa", "etapas"), "certification": ("entries", "item", "itens"),
        "instructors": ("people", "instrutor", "instrutores"),
        "testimonials": ("entries", "depoimento", "depoimentos"),
        "gallery": ("entries", "foto", "fotos"), "principais": ("entries", "curso", "cursos"),
        "extras": ("entries", "curso", "cursos"),
        "ebooks": ("entries", "e-book", "e-books"), "faq": ("entries", "pergunta", "perguntas"),
    }
    if part["key"] not in keys:
        return ""
    field, singular, plural = keys[part["key"]]
    count = len(data.get(field) or [])
    return f"{count} {singular if count == 1 else plural}"


def _rows(draft):
    parts = [{"key": "nav", "visible": True}, *draft["sections"], {"key": "footer", "visible": True}]
    return [{
        "key": part["key"], "label": services.LABELS[part["key"]],
        "fixed": part["key"] in ("nav", "footer"), "visible": part.get("visible", True),
        "summary": _section_summary(part),
        "action_url": reverse("painel:landing_edit", args=[part["key"]]),
    } for part in parts]


def _class_rows(request, draft):
    from landing.selectors import build_context

    configured = [
        (part, row) for part in draft["sections"] if part["key"].startswith("family:")
        for row in part["data"].get("turmas", [])
    ]
    if not configured:
        return []
    courses = Course.objects.filter(
        Q(pk__in=[row["course_id"] for _, row in configured if type(row.get("course_id")) is int]) |
        Q(slug__in=[slug for _, row in configured if isinstance(slug := row.get("course_slug"), str)])
    )
    by_id = {course.pk: course.title for course in courses}
    by_slug = {course.slug: course.title for course in courses}
    live = {
        (part["key"], row["code"]): row
        for part in build_context(request, draft, preview=True)["sections"] if part["key"].startswith("family:")
        for row in part["data"].get("turmas", [])
    }
    rows = []
    for part, row in configured:
        state = live.get((part["key"], row.get("code", "")), {})
        hidden = not part.get("visible", True) or not row.get("visible", True)
        linked = (by_id.get(row["course_id"], "") if type(row.get("course_id")) is int else
                  by_slug.get(row.get("course_slug"), "") if isinstance(row.get("course_slug"), str) else "")
        rows.append({
            "label": state.get("date_label") or row.get("start") or "Data a confirmar",
            "family": part["key"].split(":", 1)[1].upper(),
            "state": "Oculta" if hidden else state.get("state_label", "Fora da página"),
            "reason": "Seção ou turma oculta" if hidden else "; ".join(state.get("notes", [])),
            "course": linked,
        })
    return rows


def _screen(request, screen, site, *, status=200, **context):
    published = site.published_revision
    return render(request, f"painel/landing/{screen}.html", {
        "landing_site": site, "sections": _rows(site.draft),
        "has_changes": published is None or services.with_principal_courses(published.source) != site.draft,
        "public_sales": settings.ASAAS_CHECKOUT_MODE == "public" and settings.ASAAS_API_ENABLED,
        "visible_class_count": sum(
            item.get("visible", True)
            for part in site.draft["sections"] if part["key"].startswith("family:") and part.get("visible", True)
            for item in part["data"].get("turmas", [])
        ),
        "public_url": settings.LANDING_CANONICAL_URL or (
            request.build_absolute_uri(reverse("local_landing")) if settings.LANDING_LOCAL_ENABLED else ""
        ),
        "can_edit": _can_edit(request.user),
        "can_publish": _can_publish(request.user),
        "is_landing_admin": request.user.role == "ADMIN",
        "publish_issues": services.publish_issues(site.draft),
        "revisions": LandingRevision.objects.select_related("author")[:50],
        **context,
    }, status=status)


def _error(request, error):
    messages.error(request, " ".join(error.messages))
    return 409 if isinstance(error, services.StaleDraft) else 400


def _options():
    return {
        "course_options": [
            {"id": course.pk, "label": course.title}
            for course in Course.objects.filter(is_published=True).order_by("title")
        ],
        "material_options": [
            *({"id": item.pk, "label": item.title, "kind": "course", "course_id": item.course_id}
              for item in CourseMaterial.objects.filter(is_active=True, course__is_published=True)),
            *({"id": item.pk, "label": item.title, "kind": "lesson", "course_id": item.lesson.module.course_id}
              for item in LessonMaterial.objects.select_related("lesson__module").filter(
                  lesson__status="published", lesson__module__status="published",
                  lesson__module__course__is_published=True,
              )),
        ],
        "media_options": [
            {"id": image.pk, "label": image.label or image.alt or f"Arquivo {image.pk}", "kind": image.kind}
            for image in LandingMedia.objects.filter(removed=False)
        ],
    }


@painel_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def index(request):
    site = services.site_for_editing()
    status = 200
    if request.method == "POST":
        try:
            generation = _generation(request, site)
            if not _can_edit(request.user):
                raise PermissionDenied
            fixed = {"nav", "footer"}
            order = [key for key in request.POST.getlist("order") if key not in fixed]
            visible = [key for key in request.POST.getlist("visible") if key not in fixed]
            draft = services.update_sections(site.draft, order, visible)
            services.save_draft(site, generation, draft, request.user)
        except ValidationError as error:
            status = _error(request, error)
        else:
            messages.success(request, "Seções salvas no rascunho.")
            return redirect("painel:landing")
    return _screen(request, "index", site, status=status)


def _check_protected_fields(user, key, previous, draft):
    if user.role == "ADMIN":
        return
    protected = {
        "brand": ("partner_logo_dark", "partner_logo_light"),
        "footer": ("legal", "provisional"),
        "certification": ("center_label",),
    }.get(key, ())
    if protected:
        current = (draft.get(key) if key in services.SETTINGS_SECTIONS else
                   next(part["data"] for part in draft["sections"] if part["key"] == key))
        if any(previous.get(field) != current.get(field) for field in protected):
            raise PermissionDenied


@painel_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def edit_section(request, key):
    site = services.site_for_editing()
    section = next((part for part in site.draft["sections"] if part["key"] == key), None)
    if key in services.SETTINGS_SECTIONS:
        data = site.draft.get(key, {})
    elif section:
        data = section["data"]
    else:
        raise Http404
    status = 200
    anchor = section["anchor"] if section else ""
    if request.method == "POST":
        payload = request.POST.get("content", "")
        try:
            generation = _generation(request, site)
            if not _can_edit(request.user):
                raise PermissionDenied
            draft = services.replace_section(site.draft, key, payload)
            if section and "anchor" in request.POST:
                draft = services.change_anchor(draft, key, request.POST["anchor"].strip())
            _check_protected_fields(request.user, key, data, draft)
            services.save_draft(site, generation, draft, request.user)
        except ValidationError as error:
            status = _error(request, error)
            if status != 409 and len(payload) <= 250_000:
                try:
                    submitted = json.loads(payload, parse_constant=lambda _: None)
                except (ValueError, RecursionError):
                    pass
                else:
                    if isinstance(submitted, type(data)):
                        data = submitted
                if section:
                    anchor = request.POST.get("anchor", anchor)[:80]
        else:
            messages.success(request, "Alterações salvas no rascunho.")
            destination = reverse("painel:landing_edit", kwargs={"key": key})
            if key.startswith("family:") and request.GET.get("grupo") == "turmas":
                destination += "?grupo=turmas#lista-turmas"
            return redirect(destination)
    return _screen(request, "edit", site, status=status, section={
        "key": key, "label": services.LABELS[key], "anchor": anchor,
    }, editor_data=data, classes=_class_rows(request, site.draft) if key == "turmas" else [], **_options())


@painel_required
@never_cache
@require_safe
def preview(request):
    site = services.site_for_editing()
    if request.GET.get("frame") == "1":
        return render_page(request, services.resolve_media(site.draft, published=False), preview=True)
    return _screen(request, "preview", site)


@painel_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def publish(request):
    site = services.site_for_editing()
    status = 200
    if request.method == "POST":
        if not _can_publish(request.user):
            raise PermissionDenied
        try:
            generation = _generation(request, site)
            note = request.POST.get("note", "").strip()
            if request.user.role != "ADMIN" and site.draft.get("footer", {}).get("provisional", False):
                raise ValidationError("Um administrador precisa conferir os textos institucionais provisórios.")
            if len(note) > 250:
                raise ValidationError("A nota pode conter até 250 caracteres.")
            services.publish(site, generation, request.user, note)
        except ValidationError as error:
            status = _error(request, error)
        else:
            messages.success(request, "Versão da página publicada.")
            return redirect("painel:landing_publish")
    return _screen(request, "publish", site, status=status)


@painel_required
@never_cache
@require_http_methods(["POST"])
def restore(request, pk):
    if not _can_edit(request.user):
        raise PermissionDenied
    site = services.site_for_editing()
    revision = get_object_or_404(LandingRevision, pk=pk)
    if request.user.role != "ADMIN":
        for key in ("brand", "footer"):
            _check_protected_fields(request.user, key, site.draft.get(key, {}), revision.source)
        cert = next(part["data"] for part in site.draft["sections"] if part["key"] == "certification")
        _check_protected_fields(request.user, "certification", cert, revision.source)
    try:
        services.restore(site, _generation(request, site), request.user, revision)
    except ValidationError as error:
        return _screen(request, "publish", site, status=_error(request, error))
    messages.success(request, "Versão copiada para o rascunho.")
    return redirect("painel:landing_publish")


@transaction.atomic
def _change_media(site, generation, request):
    from landing.media import ingest

    action = request.POST.get("action")
    if action not in {"upload", "replace", "update", "remove"}:
        raise ValidationError("Selecione uma ação da biblioteca.")
    draft = deepcopy(site.draft)
    services.save_draft(site, generation, draft, request.user)
    asset = None
    if action != "upload":
        media_id = request.POST.get("media_id", "")
        if not media_id.isascii() or not media_id.isdigit():
            raise ValidationError("Selecione uma mídia.")
        asset = get_object_or_404(LandingMedia, pk=int(media_id), removed=False)
        brand = draft.get("brand", {})
        partner = [brand.get(key) for key in ("partner_logo_dark", "partner_logo_light")]
        if request.user.role != "ADMIN" and asset.pk in services.media_ids(partner):
            raise PermissionDenied
    if action == "remove":
        draft = services.replace_media(draft, asset.pk)
        asset.removed = True
        asset.save(update_fields=["removed"])
    else:
        form = MediaMetadataForm(request.POST)
        if not form.is_valid():
            raise ValidationError([message for errors in form.errors.values() for message in errors])
        fields = form.metadata()
        if action == "replace":
            fields = {key: getattr(asset, key) for key in fields}
        if action == "update":
            fields.update(file=asset.file.name, digest=asset.digest, kind=asset.kind,
                          width=asset.width, height=asset.height, size=asset.size)
        else:
            upload = request.FILES.get("file")
            if not upload:
                raise ValidationError("Selecione o arquivo de mídia.")
            fields.update(ingest(upload, expected_kind=asset.kind if asset else None))
        created = LandingMedia.objects.create(**fields)
        if asset:
            draft = services.replace_media(draft, asset.pk, created.pk)
            asset.removed = True
            asset.save(update_fields=["removed"])
    type(site).objects.filter(pk=site.pk).update(draft=draft)


@painel_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def media(request):
    site = services.site_for_editing()
    status = 200
    if request.method == "POST":
        try:
            if not _can_edit(request.user):
                raise PermissionDenied
            _change_media(site, _generation(request, site), request)
        except ValidationError as error:
            status = _error(request, error)
        else:
            messages.success(request, "Biblioteca de mídias atualizada.")
            return redirect("painel:landing_media")
    return _screen(request, "media", site, status=status, media_items=LandingMedia.objects.filter(removed=False))


@painel_required
@require_safe
def draft_file(request, pk, variant):
    from landing.media import serve_draft

    return serve_draft(request, get_object_or_404(LandingMedia, pk=pk, removed=False), variant)
