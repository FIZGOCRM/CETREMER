"""Compose the public landing page from editorial content and the live catalog."""

import re
from copy import deepcopy
from datetime import date
from urllib.parse import quote, urlencode, urlsplit

from django.conf import settings
from django.core.exceptions import DisallowedHost, ValidationError
from django.core.validators import validate_email
from django.db.models import Q
from django.templatetags.static import static
from django.urls import NoReverseMatch, get_script_prefix, reverse
from django.utils import timezone
from django.utils.html import escape, strip_tags
from django.utils.safestring import mark_safe
from django.utils.text import Truncator

from courses.models import Course, CourseMaterial, LessonMaterial
from sales.hosted_checkout import PAYMENT_LABELS, checkout_connection, checkout_offer


SECTION_TEMPLATES = {
    "hero": "hero", "chooser": "chooser", "family": "family", "learn": "learn",
    "certification": "certification", "instructors": "instructors", "testimonials": "testimonials",
    "gallery": "gallery", "principais": "catalog", "extras": "catalog", "ebooks": "ebooks",
    "turmas": "turmas", "faq": "faq",
}
COURSE_CARD_PREFIXES = {"principais": "principal", "extras": "extra"}
REPEATABLE_SECTIONS = {
    "chooser": "entries", "learn": "steps", "certification": "entries", "instructors": "people",
    "testimonials": "entries", "gallery": "entries", "principais": "entries", "extras": "entries", "ebooks": "entries",
    "turmas": "families", "faq": "entries",
}
STATE_LABELS = {"available": "Inscrições abertas", "soon": "Em breve", "closed": "Inscrições encerradas"}
SLUG = re.compile(r"[a-z0-9-]+")
HIGHLIGHT = re.compile(r"\*([^*\n]+)\*")
SAFE_UTM = re.compile(r"[\w .~+:/-]{1,100}", re.ASCII)
UTM_FIELDS = ("utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term")
WEEKDAYS = ("Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo")
MONTHS = ("janeiro", "fevereiro", "março", "abril", "maio", "junho",
          "julho", "agosto", "setembro", "outubro", "novembro", "dezembro")


def _visible_items(values):
    if not isinstance(values, list):
        return []
    return [value for value in values if isinstance(value, dict) and value and value.get("visible", True)]


def _fields(value):
    return value if isinstance(value, dict) else {}


def _safe_url_parts(url):
    if not isinstance(url, str) or not url or re.search(r"[\x00-\x20\x7f\\]", url):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.username is None and parsed.password is None:
            return parsed
    except ValueError:
        pass
    return None


def _https_url(url):
    parsed = _safe_url_parts(url)
    if parsed and parsed.scheme == "https" and parsed.hostname:
        try:
            if parsed.port in (None, 443):
                return url
        except ValueError:
            pass
    return ""


def _student_origin(request):
    configured_origin = getattr(settings, "LANDING_STUDENT_ORIGIN", "")
    if not configured_origin:
        student_host = (getattr(settings, "PUBLIC_PORTALS", None) or {}).get("student")
        if student_host:
            configured_origin = f"https://{student_host}"
    if configured_origin:
        url = _https_url(configured_origin)
        parts = urlsplit(url)
        if url and parts.path in ("", "/") and not parts.query and not parts.fragment:
            return url.rstrip("/")
        return ""
    try:
        return request.build_absolute_uri("/").rstrip("/")
    except DisallowedHost:
        return ""


def _asset_url(url):
    parts = _safe_url_parts(url)
    if not parts or parts.scheme or parts.netloc or parts.query or parts.fragment:
        return ""
    if re.fullmatch(r"/?static/landing/img/[a-z0-9][a-z0-9.-]*\.(?:png|jpg|webp)", parts.path):
        return static(parts.path.lstrip("/").removeprefix("static/"))
    prefix = get_script_prefix()
    relative_path = parts.path.removeprefix(prefix)
    if parts.path.startswith(prefix) and re.fullmatch(
        r"(?:lp-media/(?:v/)?[a-z0-9][a-z0-9.-]*|painel/landing/midias/[0-9]+/arquivo/[a-z0-9]+/)",
        relative_path,
    ):
        return parts.path
    return ""


def _focus_class(focal):
    if not isinstance(focal, str):
        return ""
    tokens = focal.lower().split()
    if len(tokens) != 2:
        return ""
    classes = []
    for axis, token in zip(("x", "y"), tokens):
        value = {"center": 50, "left": 0, "right": 100, "top": 0, "bottom": 100}.get(token)
        if value is None and re.fullmatch(r"\d{1,3}(?:\.\d+)?%", token):
            value = float(token.rstrip("%"))
        if value is None or value > 100:
            return ""
        classes.append(f"lp-focus-{axis}-{round(value / 5) * 5}")
    return " ".join(classes)


def _image(image):
    image = _fields(image)
    if not (url := _asset_url(image.get("url"))):
        return None
    result = {**image, "url": url, "focus_class": _focus_class(image.get("focal"))}
    srcset = []
    candidates = image.get("srcset")
    for candidate in candidates.split(",") if isinstance(candidates, str) else []:
        parts = candidate.split()
        if len(parts) == 2 and re.fullmatch(r"[1-9]\d*w", parts[1]):
            if candidate_url := _asset_url(parts[0]):
                srcset.append(f"{candidate_url} {parts[1]}")
    result["srcset"] = ", ".join(srcset)
    return result


def _anchor_link(link, anchors):
    link = _fields(link)
    if not link or not link.get("label") or not link.get("visible", True):
        return None
    href = link.get("href", "")
    if isinstance(href, str) and href.startswith("#") and href[1:] in anchors:
        return {**link, "href": href}
    return None


def _contact_link(contact, *, label, item="", state="", message="", subject=""):
    if contact.get("confirmed") is not True or not (url := _https_url(contact.get("whatsapp_url"))):
        return None
    parts = urlsplit(url)
    if parts.fragment:
        return None
    if parts.hostname == "wa.me" and re.fullmatch(r"/[1-9][0-9]{7,14}/?", parts.path):
        message = message or contact.get("message")
        message = message.replace("{turma}", subject or item) if isinstance(message, str) else ""
        query = urlencode({"text": message}) if message else ""
    elif (
        parts.hostname in {"cetremer.com.br", "www.cetremer.com.br"}
        and parts.path == "/plantaosemgpt/index.php" and parts.query == "r=whatsapp"
    ):
        query = parts.query
    else:
        return None
    href = parts._replace(query=query).geturl()
    return {
        "label": label, "href": href, "external": True, "style": "whatsapp",
        "event": "lp_contact_click", "item": item, "state": state,
    }


def _iso_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _date_labels(start, end):
    def full_date(day):
        return f"{day.day} de {MONTHS[day.month - 1]} de {day.year}"

    first_day = WEEKDAYS[start.weekday()]
    last_day = WEEKDAYS[end.weekday()].lower()
    if start == end:
        return full_date(start), first_day
    if start.year == end.year and start.month == end.month and (end - start).days == 1:
        return f"{start.day} e {full_date(end)}", f"{first_day} e {last_day}"
    first_label = full_date(start) if start.year != end.year else f"{start.day} de {MONTHS[start.month - 1]}"
    return f"{first_label} a {full_date(end)}", f"{first_day} a {last_day}"


def _catalog_id(value):
    return value if type(value) is int and 0 < value <= 2**63 - 1 else None


class _Catalog:
    def __init__(self, request, items, student_origin):
        ids = {value for item in items if (value := _catalog_id(item.get("course_id")))}
        slugs = {value for item in items if isinstance(value := item.get("course_slug"), str) and value}
        courses = Course.objects.filter(Q(pk__in=ids) | Q(slug__in=slugs), is_published=True)
        self.by_id = {course.pk: course for course in courses}
        self.by_slug = {course.slug: course for course in self.by_id.values()}
        course_material_ids = set()
        lesson_material_ids = set()
        for item in items:
            material_id = _catalog_id(item.get("material_id"))
            material_kind = item.get("material_kind") or "course"
            if material_id and material_kind == "course":
                course_material_ids.add(material_id)
            elif material_id and material_kind == "lesson":
                lesson_material_ids.add(material_id)
        self.course_materials = dict(CourseMaterial.objects.filter(
            pk__in=course_material_ids, is_active=True,
        ).values_list("pk", "course_id"))
        self.lesson_materials = dict(LessonMaterial.objects.filter(
            pk__in=lesson_material_ids, lesson__status="published", lesson__module__status="published",
        ).values_list("pk", "lesson__module__course_id"))
        self.student_origin = student_origin
        self.request = request
        self.offers = {}
        self.public_mode = settings.ASAAS_CHECKOUT_MODE == "public" and bool(_https_url(student_origin))
        self.checkout_query = urlencode({
            "origem": "lp",
            **{key: request.GET[key] for key in UTM_FIELDS if SAFE_UTM.fullmatch(request.GET.get(key, ""))},
        })

    def course(self, item):
        if (course_id := _catalog_id(item.get("course_id"))):
            return self.by_id.get(course_id)
        slug = item.get("course_slug")
        return self.by_slug.get(slug) if isinstance(slug, str) else None

    def material_is_visible(self, item, course):
        raw_id = item.get("material_id")
        if raw_id in (None, ""):
            return True
        material_id = _catalog_id(raw_id)
        kind = item.get("material_kind") or "course"
        if kind == "course":
            return self.course_materials.get(material_id) == course.pk
        if kind == "lesson":
            return self.lesson_materials.get(material_id) == course.pk
        return False

    def sale(self, course, *, label, item, is_class=False):
        if not course or not self.public_mode:
            return {}
        if course.pk not in self.offers:
            connection = checkout_connection(self.request, course)
            self.offers[course.pk] = checkout_offer(course, connection=connection) if connection else None
        if not (offer := self.offers[course.pk]):
            return {}
        try:
            checkout_path = reverse("checkout", kwargs={"course_slug": course.slug}, urlconf="core.urls")
        except NoReverseMatch:
            return {}
        methods = " ou ".join(PAYMENT_LABELS[method] for method in settings.ASAAS_CHECKOUT_METHODS)
        price = f"{offer.amount:,.2f}".translate(str.maketrans(",.", ".,"))
        checkout_query = self.checkout_query + ("&" + urlencode({"turma": item}) if is_class else "")
        return {
            "price_label": f"R$ {price}", "pay_label": f"{methods} no checkout do portal do aluno",
            "access_days": offer.access_days,
            "cta": {
                "label": label, "href": f"{self.student_origin}{checkout_path}?{checkout_query}",
                "event": "lp_checkout_click", "item": item, "state": "available",
            },
        }


def _turma(item, catalog, contact, family_name, today):
    start = _iso_date(item.get("start"))
    end = _iso_date(item.get("end")) if item.get("end") else start
    if start and end and (end < start or end < today):
        return None
    code = item.get("code", "")
    if not isinstance(code, str) or not SLUG.fullmatch(code):
        return None

    date_label, days_label = _date_labels(start, end) if start and end else ("Data a confirmar", "")
    confirmed = item.get("date_confirmed") is True
    status = item.get("manual_status", "auto")
    sale = {}
    if status == "auto" and confirmed and start and end:
        label = item.get("cta_label") or f"Inscrever-me no {family_name}"
        sale = catalog.sale(catalog.course(item), label=label, item=code, is_class=True)
    state = "closed" if status == "closed" else ("available" if sale else "soon")
    notes = {
        "closed": ["As inscrições desta turma foram encerradas."],
        "soon": ["Inscrições e valores serão divulgados em breve."],
    }.get(state, [])
    cta = sale.get("cta")
    if state == "soon":
        cta = _contact_link(contact, label="Quero ser avisado no WhatsApp", item=code, state=state,
                            message=item.get("whatsapp_message") or "", subject=f"{family_name} · {date_label}")
    editorial_notes = item.get("notes")
    if isinstance(editorial_notes, list):
        notes = [note for note in editorial_notes if isinstance(note, str)] + notes
    where = " · ".join(
        part.strip() for part in (item.get("city"), item.get("where_label"))
        if isinstance(part, str) and part.strip()
    )
    return {
        "code": code, "anchor": f"turma-{code}", "state": state, "state_label": STATE_LABELS[state],
        "date_label": date_label, "days_label": days_label if confirmed or not days_label else f"{days_label} · data a confirmar",
        "where_label": where,
        "notes": notes, **sale, "cta": cta,
    }


def course_class_options(course):
    """Return the published dates for the checkout, never the editor's draft."""
    from .models import LandingSite

    site = LandingSite.objects.select_related("published_revision").filter(pk=1).first()
    if not site or not site.published_revision:
        return False, {}
    today = timezone.localdate()
    attached = False
    options = {}
    for section in _visible_items(site.published_revision.content.get("sections")):
        if not str(section.get("key", "")).startswith("family:"):
            continue
        for item in _visible_items(_fields(section.get("data")).get("turmas")):
            course_id = _catalog_id(item.get("course_id"))
            matches_course = course_id == course.pk if course_id else item.get("course_slug") == course.slug
            if not matches_course:
                continue
            attached = True
            code = item.get("code", "")
            start = _iso_date(item.get("start"))
            end = _iso_date(item.get("end")) if item.get("end") else start
            if (
                isinstance(code, str) and SLUG.fullmatch(code)
                and item.get("date_confirmed") is True and item.get("manual_status", "auto") == "auto"
                and start and end and end >= max(today, start)
            ):
                options[code] = _date_labels(start, end)[0]
    return attached, options


def _course_card(item, catalog, contact, *, section_key):
    if not (course := catalog.course(item)):
        return None
    sale = catalog.sale(course, label=item.get("cta_label") or "Comprar curso", item=course.slug)
    state = "available" if sale else "soon"
    badges = []
    if course.workload_hours:
        badges.append(f"{course.workload_hours} h")
    if sale:
        badges.append(f"Acesso por {sale['access_days']} dias")
    anchor = item.get("anchor") or ""
    if not isinstance(anchor, str) or not SLUG.fullmatch(anchor):
        anchor = f"{COURSE_CARD_PREFIXES[section_key]}-{course.slug}"
    cta = sale.get("cta")
    if not sale:
        cta = _contact_link(contact, label="Quero ser avisado no WhatsApp", item=course.slug, state=state)
    text = item.get("text")
    text = text.strip() if isinstance(text, str) else ""
    if not text and section_key == "principais":
        text = Truncator(strip_tags(course.description).strip()).chars(200)
    return {
        "anchor": anchor, "course_slug": course.slug, "title": course.title,
        "text": text, "cover": _image(item.get("cover")),
        "cover_label": course.short_name or course.title, "badges": badges,
        "state": state, "state_label": STATE_LABELS[state],
        **sale, "cta": cta,
    }


def _ebook(item, catalog):
    course = catalog.course(item)
    if not course or not catalog.material_is_visible(item, course):
        return None
    return {
        "code": item.get("code") or course.slug, "title": item.get("title"),
        "badge": item.get("badge") or f"Incluso em {course.title}",
        "text": item.get("text", ""), "offer_type": "included",
        "cover": _image(item.get("cover")), "cover_label": item.get("cover_label") or item.get("title"),
        "link": item.get("link"),
    }


def _card_image(item):
    item = _fields(item)
    image = _image(item.get("image"))
    return {**item, "image": image, "caption": item.get("caption") or image.get("caption")} if image else None


def _section_media(key, data):
    if key == "hero":
        data["background"] = _image(data.get("background"))
        title = str(data.get("title") or "").strip()
        data["title_html"] = mark_safe(HIGHLIGHT.sub(r"<em>\1</em>", str(escape(title))).replace("\n", "<br>"))
        data["cards"] = _visible_items(data.get("cards"))
    elif key == "learn":
        data["photos"] = [image for photo in _visible_items(data.get("photos")) if (image := _image(photo))]
        for index, step in enumerate(data["steps"], start=1):
            step["number"] = f"{index:02d}"
    elif key == "instructors":
        for person in data["people"]:
            person["photo"] = _image(person.get("photo"))
    elif key == "testimonials":
        for item in data["entries"]:
            video = _fields(item.get("video"))
            if url := _asset_url(video.get("url")):
                poster = _fields(item.get("poster")).get("url") or _fields(video.get("poster")).get("url") or video.get("poster")
                captions = _fields(item.get("captions")).get("url") or video.get("captions_url")
                item["video"] = {
                    "url": url, "poster": _asset_url(poster), "captions_url": _asset_url(captions),
                }
            else:
                item["video"] = None
        data["entries"] = [item for item in data["entries"] if item.get("quote") or item["video"]]
    elif key == "gallery":
        data["featured"] = _card_image(data.get("featured") or {})
        data["entries"] = [entry for item in data["entries"] if (entry := _card_image(item))]


def _prepare_sections(context, request, student_origin, *, preview):
    sections = []
    catalog_items = []
    for section in _visible_items(context.get("sections")):
        stored_key = section.get("key", "")
        anchor = section.get("anchor", "")
        if not isinstance(stored_key, str) or not isinstance(anchor, str) or not SLUG.fullmatch(anchor):
            continue
        key, _, family = stored_key.partition(":")
        if key not in SECTION_TEMPLATES or (family and key != "family"):
            continue
        section["template"] = f"landing/sections/{SECTION_TEMPLATES[key]}.html"
        data = section["data"] = _fields(section.get("data"))
        if key in REPEATABLE_SECTIONS:
            field = REPEATABLE_SECTIONS[key]
            data[field] = _visible_items(data.get(field))
        if key == "family":
            data["turmas"] = _visible_items(data.get("turmas"))
            catalog_items.extend(data["turmas"])
        elif key in COURSE_CARD_PREFIXES or key == "ebooks":
            catalog_items.extend(data["entries"])
        sections.append((key, family, section))

    catalog = _Catalog(request, catalog_items, student_origin)
    contact = _fields(context.get("contact"))
    chooser_entries, turma_families = [], []
    today = timezone.localdate()
    for key, family, section in sections:
        data = section["data"]
        if key == "family":
            family_name = data.get("family_name") or family.upper()
            data["photo"] = _image(data.get("photo"))
            data["turmas"] = [
                turma for item in data["turmas"] if (turma := _turma(item, catalog, contact, family_name, today))
            ]
            dates = " · ".join(turma["date_label"] for turma in data["turmas"])
            chooser = _fields(data.get("chooser"))
            chooser_entries.append({
                "name": family_name, "title": data.get("title"), **chooser,
                "href": f"#{section['anchor']}", "dates_label": f"Turmas: {dates}" if dates else "",
            })
            turma_families.append({
                "name": family_name, "meta": data.get("family_meta") or data.get("meta"),
                "turmas": data["turmas"], "no_turmas_text": data.get("no_turmas_text") or "Novas turmas em breve.",
            })
        elif key in COURSE_CARD_PREFIXES:
            data["entries"] = [
                entry for item in data["entries"]
                if (entry := _course_card(item, catalog, contact, section_key=key))
            ]
        elif key == "ebooks":
            data["entries"] = [entry for item in data["entries"] if (entry := _ebook(item, catalog))]
        else:
            _section_media(key, data)

    visible_sections = []
    for key, _, section in sections:
        data = section["data"]
        if key == "chooser":
            data["entries"] = chooser_entries
        elif key == "turmas":
            data["families"] = turma_families
            if not any(turma.get("price_label") for family in turma_families for turma in family["turmas"]):
                data.pop("pay_note", None)
        repeatable = REPEATABLE_SECTIONS.get(key)
        if not repeatable or data[repeatable] or (key == "gallery" and data.get("featured")):
            visible_sections.append(section)
        elif preview:
            section["template"] = "landing/sections/empty.html"
            visible_sections.append(section)
    return visible_sections


def _section_links(context, anchors):
    contact = _fields(context.get("contact"))
    for section in context["sections"]:
        key, data = section["key"], section["data"]
        if key == "hero":
            for card in data["cards"]:
                card["cta"] = _anchor_link(card.get("cta"), anchors)
        elif key == "ebooks":
            for item in data["entries"]:
                item["link"] = _anchor_link(item.get("link"), anchors)
        elif key == "faq":
            links = []
            for item in _visible_items(data.get("actions")):
                if item.get("kind") == "contact" or item.get("style") == "whatsapp":
                    link = _contact_link(contact, label=item.get("label") or "Falar no WhatsApp", item="faq")
                else:
                    link = _anchor_link(item, anchors)
                if link:
                    links.append(link)
            data["actions"] = links


def _footer_links(values, anchors, login_href, *, policy=False):
    links = []
    for item in _visible_items(values):
        href = item.get("href", "")
        if item.get("kind") == "login":
            href = login_href
        elif policy and _anchor_link(item, anchors):
            pass
        elif policy and isinstance(href, str) and href.startswith("mailto:"):
            href = _mailto(href.removeprefix("mailto:"))
        else:
            href = _https_url(href)
        if href and item.get("label"):
            links.append({**item, "href": href})
    return links


def _mailto(email):
    if not isinstance(email, str):
        return ""
    try:
        validate_email(email)
    except ValidationError:
        return ""
    return f"mailto:{quote(email, safe='@')}"


def build_context(request, content, *, preview=False):
    """Build a render context without changing the draft or opening checkout sessions."""
    context = deepcopy(content)
    page = context["page"] = _fields(context.get("page"))
    brand = context["brand"] = _fields(context.get("brand"))
    nav = context["nav"] = _fields(context.get("nav"))
    footer = context["footer"] = _fields(context.get("footer"))
    student_origin = _student_origin(request)
    login_href = student_origin + reverse("login", urlconf="core.urls") if student_origin else ""

    page["noindex"] = preview or not getattr(settings, "LANDING_INDEXABLE", False)
    page["canonical_url"] = "" if preview else _https_url(getattr(settings, "LANDING_CANONICAL_URL", ""))
    page["share_title"] = page.get("share_title") or page.get("seo_title")
    page["share_description"] = page.get("share_description") or page.get("seo_description")
    page["favicon"] = _image(page.get("favicon"))
    page["share_image"] = _image(page.get("share_image"))
    if page["share_image"]:
        page["share_image"]["absolute_url"] = request.build_absolute_uri(page["share_image"]["url"])

    for key in ("logo", "partner_logo_dark", "partner_logo_light"):
        brand[key] = _image(brand.get(key))
    context["sections"] = _prepare_sections(context, request, student_origin, preview=preview)
    anchors = {section["anchor"] for section in context["sections"]}
    hero_anchor = next((section["anchor"] for section in context["sections"] if section["key"] == "hero"), "conteudo")
    brand["home_href"] = f"#{hero_anchor}"
    for section in context["sections"]:
        if section["key"] in COURSE_CARD_PREFIXES:
            anchors.update(item["anchor"] for item in section["data"]["entries"])
        elif section["key"].startswith("family:"):
            anchors.update(item["anchor"] for item in section["data"]["turmas"])
    _section_links(context, anchors)

    nav["entries"] = [link for item in _visible_items(nav.get("entries")) if (link := _anchor_link(item, anchors))]
    nav["cta"] = _anchor_link(nav.get("cta"), anchors)
    login = _fields(nav.get("login"))
    if login_href and login.get("visible", True):
        nav["login"] = {"label": login.get("label") or "Entrar", "href": login_href}
    else:
        nav["login"] = None
    footer["links"] = _footer_links(footer.get("links"), anchors, login_href)
    footer["policy_links"] = _footer_links(footer.get("policy_links"), anchors, login_href, policy=True)
    email = _fields(context.get("contact")).get("email")
    if (mailto := _mailto(email)) and all(link["href"] != mailto for link in footer["policy_links"]):
        footer["policy_links"].append({"label": f"Contato: {email}", "href": mailto})
    context["banner"] = "Prévia do rascunho · Visível só para a equipe no painel" if preview else ""
    return context
