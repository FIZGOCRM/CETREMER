from django.conf import settings
from django.http import Http404, HttpResponse
from django.template.loader import render_to_string
from django.views.decorators.http import require_safe

from .models import LandingRevision, LandingSite


def _headers(response, *, preview=False, indexable=False):
    ancestors = "'self'" if preview else "'none'"
    response["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; media-src 'self'; style-src 'self'; "
        f"script-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors {ancestors}"
    )
    response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if not indexable:
        response["X-Robots-Tag"] = "noindex, nofollow"
    if preview:
        response["Cache-Control"] = "private, no-store"
    return response


def render_page(request, content, *, preview=False):
    from .selectors import build_context

    context = build_context(request, content, preview=preview)
    indexable = settings.LANDING_INDEXABLE and not preview
    context["page"]["noindex"] = not indexable
    response = HttpResponse(render_to_string("landing/base.html", context))
    if preview:
        response["X-Frame-Options"] = "SAMEORIGIN"
    return _headers(response, preview=preview, indexable=indexable)


@require_safe
def public_page(request):
    site = LandingSite.objects.select_related("published_revision").filter(pk=1).first()
    if not site or not site.published_revision:
        return _headers(HttpResponse("Página em preparação.", status=404))
    return render_page(request, site.published_revision.content)


@require_safe
def robots(request):
    policy = "Allow: /" if settings.LANDING_INDEXABLE else "Disallow: /"
    return _headers(HttpResponse(f"User-agent: *\n{policy}\n", content_type="text/plain"))


@require_safe
def published_media(request, name):
    from .media import public_file

    if not LandingRevision.objects.filter(media_names__has_key=name).exists():
        raise Http404
    return public_file(request, name)


def private_media(request):
    raise Http404


def _require_local():
    if getattr(settings, "PUBLIC_PORTALS", None) or not settings.LANDING_LOCAL_ENABLED:
        raise Http404


def local_page(request):
    _require_local()
    return public_page(request)


def local_media(request, name):
    _require_local()
    return published_media(request, name)
