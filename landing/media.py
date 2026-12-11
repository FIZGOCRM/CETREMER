"""Validação, armazenamento e entrega de arquivos da landing page."""

import re
from hashlib import file_digest, sha256
from io import BytesIO
from os import link
from pathlib import PurePosixPath
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile, File
from django.core.files.storage import default_storage
from django.http import FileResponse, Http404, HttpResponse, HttpResponseNotModified, StreamingHttpResponse
from django.urls import reverse
from django.utils.http import parse_etags
from django.views.decorators.http import require_safe
from PIL import Image, ImageOps


IMAGE_FORMATS = {
    "jpg": "JPEG",
    "jpeg": "JPEG",
    "png": "PNG",
    "webp": "WEBP",
}
CONTENT_TYPES = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "mp4": "video/mp4",
    "vtt": "text/vtt; charset=utf-8",
}
IMAGE_OPTIONS = {
    "JPEG": {"quality": 85, "optimize": True},
    "PNG": {"optimize": True},
    "WEBP": {"quality": 85},
}
IMAGE_VARIANTS = ("w800", "w1600")
IMAGE_LIMIT = 8_000_000
VIDEO_LIMIT = 80_000_000
CAPTIONS_LIMIT = 200_000
PIXEL_LIMIT = 40_000_000

DRAFT_NAME = re.compile(
    r"landing/draft/[0-9a-f]{32}/(?:w1600\.(?:jpg|webp|png)|original\.(?:mp4|vtt))"
)
PUBLIC_NAME = re.compile(
    r"(?P<digest>[0-9a-f]{64})(?:-w(?:800|1600)\.(?:jpg|webp|png)|\.(?:mp4|vtt))"
)
CAPTION_HEADER = re.compile(r"WEBVTT(?:[ \t][^\r\n]*)?(?:\r\n|\r|\n|$)")
BYTE_RANGE = re.compile(r"bytes=([0-9]{0,18})-([0-9]{0,18})")


def _fit(width, height, limit):
    longest = max(width, height)
    if longest <= limit:
        return width, height
    return max(1, round(width * limit / longest)), max(1, round(height * limit / longest))


def _image_variants(upload, extension):
    if upload.size > IMAGE_LIMIT:
        raise ValidationError("A imagem deve ter até 8 MB.")
    format_name = IMAGE_FORMATS[extension]
    try:
        with Image.open(upload) as image:
            if image.format != format_name:
                raise ValidationError("A extensão do arquivo não corresponde ao conteúdo da imagem.")
            if image.width * image.height > PIXEL_LIMIT:
                raise ValidationError("A imagem deve ter até 40 megapixels.")
            if getattr(image, "is_animated", False):
                raise ValidationError("Envie uma imagem estática.")
            image.verify()

        upload.seek(0)
        with Image.open(upload) as image:
            ImageOps.exif_transpose(image, in_place=True)
            mode = "RGBA" if format_name != "JPEG" and image.has_transparency_data else "RGB"
            with image.convert(mode) as pixels:
                dimensions = _fit(*pixels.size, 1600)
                with pixels.resize(dimensions, Image.Resampling.LANCZOS) as large:
                    large.info.clear()
                    with large.resize(_fit(*dimensions, 800), Image.Resampling.LANCZOS) as small:
                        variants = {}
                        for variant, optimized in (("w800", small), ("w1600", large)):
                            with BytesIO() as output:
                                optimized.save(output, format=format_name, **IMAGE_OPTIONS[format_name])
                                variants[variant] = output.getvalue()
    except Image.DecompressionBombError as error:
        raise ValidationError("A imagem deve ter até 40 megapixels.") from error
    except (OSError, SyntaxError, ValueError) as error:
        raise ValidationError("O arquivo não contém uma imagem JPG, PNG ou WebP válida.") from error
    return dimensions, variants


def _validate_video(upload):
    if upload.size > VIDEO_LIMIT:
        raise ValidationError("O vídeo deve ter até 80 MB.")
    header = upload.read(16)
    box_size = int.from_bytes(header[:4], "big")
    if header[4:8] != b"ftyp" or len(header) != 16 or not 16 <= box_size <= upload.size:
        raise ValidationError("O arquivo não contém um cabeçalho MP4 válido.")


def _validate_captions(upload):
    if upload.size > CAPTIONS_LIMIT:
        raise ValidationError("As legendas devem ter até 200 KB.")
    try:
        captions = upload.read().decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValidationError("As legendas devem estar em UTF-8.") from error
    if not CAPTION_HEADER.match(captions) or "\x00" in captions:
        raise ValidationError("As legendas devem começar com WEBVTT.")


def ingest(upload, *, expected_kind=None):
    """Validate an uploaded file and store its private original and derivatives."""
    upload.seek(0)
    extension = PurePosixPath(upload.name).suffix.lower().lstrip(".")
    variants = {}
    kind = "image"
    width = height = 0
    if extension in IMAGE_FORMATS:
        (width, height), variants = _image_variants(upload, extension)
        if extension == "jpeg":
            extension = "jpg"
    elif extension == "mp4":
        _validate_video(upload)
        kind = "video"
    elif extension == "vtt":
        _validate_captions(upload)
        kind = "captions"
    else:
        raise ValidationError("Envie uma imagem JPG, PNG ou WebP, um vídeo MP4 ou uma legenda VTT.")
    if expected_kind is not None and expected_kind != kind:
        raise ValidationError("Troque a mídia por outra do mesmo tipo.")

    upload.seek(0)
    digest = sha256(variants["w1600"]) if variants else file_digest(upload, "sha256")
    upload.seek(0)
    directory = f"landing/draft/{uuid4().hex}"
    saved = []
    try:
        name = default_storage.save(f"{directory}/original.{extension}", File(upload))
        saved.append(name)
        for variant, data in variants.items():
            name = default_storage.save(f"{directory}/{variant}.{extension}", ContentFile(data))
            saved.append(name)
    except OSError:
        for path in saved:
            default_storage.delete(path)
        raise
    return {
        "file": name,
        "digest": digest.hexdigest(),
        "kind": kind,
        "width": width,
        "height": height,
        "size": upload.size,
    }


def _draft_name(media, variant):
    name = media.file.name
    if not name or not DRAFT_NAME.fullmatch(name):
        raise Http404
    path = PurePosixPath(name)
    if path.suffix[1:] in ("mp4", "vtt") and variant == "original":
        return name
    if path.stem == "w1600" and variant in IMAGE_VARIANTS:
        return str(path.with_stem(variant))
    raise Http404


def _save_public(target, contents):
    if default_storage.exists(target):
        return
    try:
        target_path = default_storage.path(target)
    except NotImplementedError:
        saved = default_storage.save(target, contents)
        if saved != target:
            default_storage.delete(saved)
            if not default_storage.exists(target):
                raise OSError("O armazenamento não preservou o nome público da mídia.")
        return

    # Finish the copy before making the immutable name visible to readers.
    staging = f"landing/public/.stage-{uuid4().hex}"
    saved = staging
    try:
        saved = default_storage.save(staging, contents)
        try:
            link(default_storage.path(saved), target_path)
        except FileExistsError:
            pass  # Another publication completed the same content first.
    finally:
        default_storage.delete(saved)


def _publish_file(source, digest=None):
    source_path = PurePosixPath(source)
    variant = f"-{source_path.stem}" if source_path.stem in IMAGE_VARIANTS else ""
    route = "landing:public_media" if variant else "landing:public_video"
    with default_storage.open(source, "rb") as contents:
        if digest is None:
            digest = file_digest(contents, "sha256").hexdigest()
            contents.seek(0)
        name = f"{digest}{variant}{source_path.suffix}"
        if not PUBLIC_NAME.fullmatch(name):
            raise ValidationError("O arquivo não tem um identificador público válido.")
        _save_public(f"landing/public/{name}", contents)
    return reverse(route, urlconf="landing.urls_public", kwargs={"name": name})


def describe(media, *, published=False):
    """Build the template descriptor for the editor or an immutable revision."""
    primary = "w1600" if media.kind == "image" else "original"
    if published:
        url = _publish_file(_draft_name(media, primary), media.digest)
    else:
        url = reverse("painel:landing_draft_file", kwargs={"pk": media.pk, "variant": primary})

    srcset = ""
    if media.kind == "image" and max(media.width, media.height) > 800:
        width, _ = _fit(media.width, media.height, 800)
        if width < media.width:
            if published:
                small_url = _publish_file(_draft_name(media, "w800"))
            else:
                small_url = reverse("painel:landing_draft_file", kwargs={"pk": media.pk, "variant": "w800"})
            srcset = f"{small_url} {width}w, {url} {media.width}w"
    return {
        "url": url,
        "srcset": srcset,
        "alt": "" if media.decorative else media.alt,
        "caption": media.caption,
        "decorative": media.decorative,
        "width": media.width,
        "height": media.height,
        "focal": f"{media.focal_x}% {media.focal_y}%",
        "kind": media.kind,
    }


def _partial_content(path, start, count):
    with default_storage.open(path, "rb") as contents:
        contents.seek(start)
        while count:
            data = contents.read(min(count, 64 * 1024))
            if not data:
                break
            count -= len(data)
            yield data


def _range_response(path, content_type, size, bounds):
    first, last = bounds
    if first:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    else:
        start = max(size - int(last), 0)
        end = size - 1
    if start > end:
        return HttpResponse(status=416, headers={"Content-Range": f"bytes */{size}"})
    count = end - start + 1
    return StreamingHttpResponse(
        _partial_content(path, start, count), status=206, content_type=content_type,
        headers={"Content-Range": f"bytes {start}-{end}/{size}", "Content-Length": count},
    )


def _serve_file(request, path, *, etag=None):
    extension = PurePosixPath(path).suffix[1:]
    content_type = CONTENT_TYPES[extension]
    byte_range = request.headers.get("Range", "")
    bounds = BYTE_RANGE.fullmatch(byte_range) if extension == "mp4" and request.method == "GET" else None
    if_range = request.headers.get("If-Range")
    if if_range and if_range != etag:
        bounds = None

    try:
        size = default_storage.size(path)
        tags = parse_etags(request.headers.get("If-None-Match", "")) if etag else ()
        if etag and ("*" in tags or any(tag.removeprefix("W/") == etag for tag in tags)):
            response = HttpResponseNotModified()
        elif bounds and any(bounds.groups()):
            response = _range_response(path, content_type, size, bounds.groups())
        elif request.method == "HEAD":
            response = HttpResponse(content_type=content_type, headers={"Content-Length": size})
        else:
            response = FileResponse(default_storage.open(path, "rb"), content_type=content_type)
    except OSError as error:
        raise Http404 from error
    response["X-Content-Type-Options"] = "nosniff"
    if extension == "mp4":
        response["Accept-Ranges"] = "bytes"
    if etag:
        response["ETag"] = etag
        response["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        response["Cache-Control"] = "private, no-store"
    return response


@require_safe
def public_file(request, name):
    match = PUBLIC_NAME.fullmatch(name)
    if not match:
        raise Http404
    return _serve_file(request, f"landing/public/{name}", etag=f'"{match["digest"]}"')


@require_safe
def serve_draft(request, media, variant):
    """Serve an optimized draft asset after the producer view has authorized access."""
    return _serve_file(request, _draft_name(media, variant))
