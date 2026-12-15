import json
import re
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit

from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import LandingMedia, LandingRevision, LandingSite

LABELS = {
    "hero": "Topo", "chooser": "Qual curso faz sentido", "family:acls": "ACLS",
    "family:pals": "PALS", "learn": "Como você vai aprender", "certification": "Certificação",
    "instructors": "Instrutores", "testimonials": "Depoimentos", "gallery": "Galeria",
    "principais": "Cursos principais", "extras": "Cursos extras", "ebooks": "E-books", "turmas": "Turmas",
    "faq": "Dúvidas frequentes", "page": "SEO e compartilhamento", "brand": "Marca",
    "nav": "Cabeçalho e navegação", "footer": "Rodapé e textos institucionais",
    "contact": "Contatos",
}
SETTINGS_SECTIONS = ("page", "brand", "nav", "contact", "footer")
URL_KEYS = {"href", "url", "absolute_url", "src", "whatsapp_url", "canonical_url"}
OBJECT_LIST_KEYS = {"actions", "cards", "entries", "links", "people", "photos", "policy_links", "steps", "turmas"}
SECTION_MEDIA_FIELDS = {
    "hero": ("background",),
    "family": ("photo",),
    "learn": ("photos",),
    "instructors": ("people.photo",),
    "testimonials": ("entries.video", "entries.poster", "entries.captions"),
    "gallery": ("featured.image", "entries.image"),
    "principais": ("entries.cover",),
    "extras": ("entries.cover",),
    "ebooks": ("entries.cover",),
}


class StaleDraft(ValidationError):
    def __init__(self):
        super().__init__("O rascunho mudou. Atualize a página antes de editar de novo.")


def default_draft():
    return json.loads(Path(__file__).with_name("seed_content.json").read_text(encoding="utf-8"))


def with_principal_courses(draft):
    """Add the catalog section to a draft created before it was introduced."""
    sections = draft["sections"]
    if any(section["key"] == "principais" for section in sections):
        return draft
    principal = next(section for section in default_draft()["sections"] if section["key"] == "principais")
    anchors = {section["anchor"] for section in sections}
    base_anchor = principal["anchor"]
    suffix = 2
    while principal["anchor"] in anchors:
        principal["anchor"] = f"{base_anchor}-{suffix}"
        suffix += 1
    index = next((i + 1 for i, section in enumerate(sections) if section["key"] == "hero"), 0)
    return {**draft, "sections": [*sections[:index], principal, *sections[index:]]}


def site_for_editing():
    site = LandingSite.objects.filter(pk=1).first()
    if site is None:
        site, _ = LandingSite.objects.get_or_create(pk=1, defaults={"draft": default_draft()})
    site.draft = with_principal_courses(site.draft)
    return site


def media_ids(value):
    if isinstance(value, list):
        return {pk for item in value for pk in media_ids(item)}
    if isinstance(value, dict):
        pk = value.get("media_id")
        if type(pk) is int:
            return {pk}
        return {pk for item in value.values() for pk in media_ids(item)}
    return set()


def replace_media(value, old_id, new_id=None):
    if isinstance(value, dict):
        if value.get("media_id") == old_id:
            return {**value, "media_id": new_id} if new_id else None
        return {key: replace_media(item, old_id, new_id) for key, item in value.items()}
    if isinstance(value, list):
        result = [replace_media(item, old_id, new_id) for item in value]
        return [item for item in result if item is not None]
    return value


def _validate_tree(value, depth=0):
    if depth > 12:
        raise ValidationError("O conteúdo está muito aninhado.")
    if isinstance(value, list):
        if len(value) > 80:
            raise ValidationError("Uma lista pode conter até 80 itens.")
        for item in value:
            _validate_tree(item, depth + 1)
    elif isinstance(value, dict):
        if len(value) > 80:
            raise ValidationError("Um item pode conter até 80 campos.")
        for key, item in value.items():
            if len(key) > 96 or key in ("__proto__", "constructor", "prototype", "title_html", "template"):
                raise ValidationError("Campo editorial inválido.")
            if key in URL_KEYS and item:
                if not isinstance(item, str) or any(char.isspace() for char in item) or "\\" in item:
                    raise ValidationError("Informe um link HTTPS ou uma âncora da página.")
                try:
                    parsed = urlsplit(item)
                except ValueError as error:
                    raise ValidationError("Informe um link válido.") from error
                if not (item.startswith(("#", "/static/landing/", "static/landing/")) or
                        (parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password) or
                        (parsed.scheme in {"tel", "mailto"} and parsed.path and not parsed.netloc)):
                    raise ValidationError("Informe um link HTTPS ou uma âncora da página.")
            if key == "visible" and type(item) is not bool:
                raise ValidationError("Revise a opção de visibilidade.")
            if key == "media_id" and (type(item) is not int or item < 1):
                raise ValidationError("Selecione uma mídia da biblioteca.")
            if key in OBJECT_LIST_KEYS and (
                not isinstance(item, list) or not all(isinstance(row, dict) for row in item)
            ):
                raise ValidationError("Revise os itens da lista.")
            _validate_tree(item, depth + 1)
    elif isinstance(value, str):
        if len(value) > 5000:
            raise ValidationError("Um campo de texto pode conter até 5.000 caracteres.")
    elif value is not None and type(value) not in (int, float, bool):
        raise ValidationError("Valor editorial inválido.")


def replace_section(draft, key, raw):
    if len(raw) > 250_000:
        raise ValidationError("O conteúdo desta seção é muito grande.")
    try:
        data = json.loads(raw, parse_constant=lambda _: None)
    except (ValueError, RecursionError) as error:
        raise ValidationError("Revise o conteúdo da seção.") from error
    if not isinstance(data, list if key == "nav" and isinstance(draft.get("nav"), list) else dict):
        raise ValidationError("O formato desta seção é inválido.")
    _validate_tree(data)
    ids = media_ids(data)
    if ids != set(LandingMedia.objects.filter(pk__in=ids, removed=False).values_list("pk", flat=True)):
        raise ValidationError("Uma das mídias selecionadas não está disponível.")
    draft = deepcopy(draft)
    if key in SETTINGS_SECTIONS:
        draft[key] = data
    else:
        next(section for section in draft["sections"] if section["key"] == key)["data"] = data
    return draft


def change_anchor(draft, key, anchor):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,59}", anchor) or anchor == "conteudo" or anchor.startswith(("turma-", "extra-")):
        raise ValidationError("Use uma âncora com letras minúsculas, números e hífens.")
    sections = draft["sections"]
    target = next(part for part in sections if part["key"] == key)
    if target["anchor"] == anchor:
        return draft
    if any(part["anchor"] == anchor for part in sections):
        raise ValidationError("Esta âncora já está em uso.")
    previous = target["anchor"]
    target["anchor"] = anchor

    def rewrite(value):
        if isinstance(value, dict):
            return {field: rewrite(item) for field, item in value.items()}
        if isinstance(value, list):
            return [rewrite(item) for item in value]
        return f"#{anchor}" if value == f"#{previous}" else value

    return rewrite(draft)


def update_sections(draft, order, visible):
    sections = {section["key"]: section for section in deepcopy(draft["sections"])}
    if len(order) != len(sections) or set(order) != set(sections) or not set(visible) <= set(order):
        raise ValidationError("A ordem das seções está incompleta. Atualize a página.")
    for key, section in sections.items():
        section["visible"] = key in visible
    return {**draft, "sections": [sections[key] for key in order]}


def _advance(site, generation, actor, **fields):
    updated = LandingSite.objects.filter(pk=site.pk, generation=generation).update(
        generation=generation + 1, updated_by=actor, updated_at=timezone.now(), **fields,
    )
    if not updated:
        raise StaleDraft()


def save_draft(site, generation, draft, actor):
    _advance(site, generation, actor, draft=draft)


def _public_content(value):
    if isinstance(value, dict):
        return {key: _public_content(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_public_content(item) for item in value
                if not isinstance(item, dict) or item.get("visible") is not False]
    return value


def _public_media_ids(content):
    def ids_at(value, keys):
        if isinstance(value, list):
            return {pk for item in value for pk in ids_at(item, keys)}
        if not isinstance(value, dict):
            return set()
        if not keys:
            pk = value.get("media_id")
            return {pk} if type(pk) is int else set()
        return ids_at(value.get(keys[0]), keys[1:])

    paths = ("page.share_image", "page.favicon", "brand.logo", "brand.partner_logo_dark", "brand.partner_logo_light")
    ids = {pk for path in paths for pk in ids_at(content, path.split("."))}
    for section in content["sections"]:
        for path in SECTION_MEDIA_FIELDS.get(section["key"].split(":")[0], ()):
            ids.update(ids_at(section["data"], path.split(".")))
    return ids


def resolve_media(content, *, published, manifest=None):
    ids = _public_media_ids(content) if published else media_ids(content)
    if not ids:
        return deepcopy(content)
    from .media import describe
    descriptions = {
        media.pk: describe(media, published=published)
        for media in LandingMedia.objects.filter(pk__in=ids, removed=False)
    }

    if manifest is not None:
        for description in descriptions.values():
            paths = [description["url"]]
            paths.extend(item.strip().split(" ")[0] for item in description["srcset"].split(",") if item.strip())
            for path in paths:
                manifest[path.rsplit("/", 1)[-1]] = True

    def resolve(value):
        if isinstance(value, dict):
            if "media_id" in value:
                asset = descriptions.get(value["media_id"])
                if not asset:
                    return None
                return {**value, **asset}
            return {key: resolve(item) for key, item in value.items()}
        if isinstance(value, list):
            return [item for raw in value if (item := resolve(raw)) is not None]
        return value

    return resolve(content)


def _is_image(value, images):
    if not isinstance(value, dict):
        return False
    if "media_id" in value:
        return value["media_id"] in images
    name = value.get("url")
    if not isinstance(name, str) or not re.fullmatch(
        r"/?static/landing/img/[a-zA-Z0-9_-]+\.(?:jpe?g|webp|png)", name
    ):
        return False
    return bool(finders.find(name.lstrip("/").removeprefix("static/")))


def publish_issues(draft):
    issues = []
    page = draft.get("page", {})
    title = page.get("seo_title")
    if not isinstance(title, str) or not title.strip():
        issues.append("Preencha o título para os mecanismos de busca.")
    images = {
        asset.pk: asset for asset in LandingMedia.objects.filter(
            pk__in=_public_media_ids(_public_content(draft)), removed=False, kind=LandingMedia.Kind.IMAGE,
        )
    }
    if not _is_image(page.get("share_image"), images):
        issues.append("Selecione a imagem de compartilhamento.")
    if not _is_image(draft.get("brand", {}).get("logo"), images):
        issues.append("Selecione a marca principal.")
    visible_hero = next((section["data"] for section in draft["sections"]
                         if section["key"] == "hero" and section.get("visible", True)), None)
    if visible_hero is not None and not _is_image(visible_hero.get("background"), images):
        issues.append("Selecione a imagem do topo.")
    if any(not asset.decorative and not asset.alt.strip() for asset in images.values()):
        issues.append("Preencha o texto alternativo das imagens usadas.")
    return issues

@transaction.atomic
def publish(site, generation, actor, note):
    _advance(site, generation, actor, draft=site.draft)
    errors = publish_issues(site.draft)
    if errors:
        raise ValidationError(errors)
    manifest = {}
    try:
        content = resolve_media(_public_content(site.draft), published=True, manifest=manifest)
    except OSError as error:
        raise ValidationError("A mídia publicada não pôde ser gravada. Confira os arquivos da biblioteca.") from error
    revision = LandingRevision.objects.create(
        source=site.draft, content=content, media_names=manifest, author=actor, note=note,
    )
    LandingSite.objects.filter(pk=site.pk).update(
        published_revision=revision, published_generation=generation + 1,
    )
    return revision


@transaction.atomic
def restore(site, generation, actor, revision):
    save_draft(site, generation, with_principal_courses(revision.source), actor)
    LandingMedia.objects.filter(pk__in=media_ids(revision.source), removed=True).update(removed=False)
