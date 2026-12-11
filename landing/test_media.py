from io import BytesIO
from pathlib import PurePosixPath
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile, TemporaryUploadedFile
from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import include, path, resolve
from PIL import Image

from . import media


urlpatterns = [
    path(
        "lp-media/",
        include(
            ([
                path("<str:name>", media.public_file, name="public_media"),
                path("v/<str:name>", media.public_file, name="public_video"),
            ], "landing"),
        ),
    ),
    path(
        "painel/",
        include(
            ([
                path(
                    "landing/midias/<int:pk>/arquivo/<str:variant>/",
                    media.serve_draft,
                    name="landing_draft_file",
                ),
            ], "painel"),
        ),
    ),
]

MP4 = b"\x00\x00\x00\x14ftypisom\x00\x00\x00\x00mp42\x00\x00\x00\x08mdat"


@override_settings(ROOT_URLCONF=__name__)
class LandingMediaTests(SimpleTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=directory.name))
        self.factory = RequestFactory()

    def upload_image(self, *, format="JPEG", size=(2000, 1000), color="darkblue", orientation=None):
        output = BytesIO()
        with Image.new("RGB", size, color) as image:
            exif = Image.Exif()
            if orientation:
                exif[274] = orientation
                exif[315] = "Introduced by test"
            image.save(output, format=format, exif=exif)
        return SimpleUploadedFile("foto." + format.lower(), output.getvalue(), "application/octet-stream")

    def record(self, upload, **attrs):
        metadata = media.ingest(upload)
        metadata["file"] = SimpleNamespace(name=metadata["file"])
        defaults = dict(pk=1, alt="Uma aula", caption="Treinamento", decorative=False, focal_x=0, focal_y=35)
        return SimpleNamespace(**(defaults | metadata | attrs))

    def get_public(self, url, **headers):
        match = resolve(url)
        return match.func(self.factory.get(url, **headers), **match.kwargs)

    def read_response(self, response):
        self.addCleanup(response.close)
        return b"".join(response.streaming_content) if response.streaming else response.content

    def test_jpeg_is_oriented_and_reencoded_without_exif(self):
        photo = self.record(self.upload_image(size=(600, 1200), orientation=6))
        self.assertEqual((photo.width, photo.height), (1200, 600))
        with default_storage.open(photo.file.name) as contents, Image.open(contents) as optimized:
            self.assertEqual(optimized.size, (1200, 600))
            self.assertEqual(len(optimized.getexif()), 0)
        response = media.serve_draft(self.factory.get("/"), photo, "w800")
        self.assertEqual(response["Cache-Control"], "private, no-store")
        with Image.open(BytesIO(self.read_response(response))) as optimized:
            self.assertEqual(optimized.size, (800, 400))
            self.assertEqual(len(optimized.getexif()), 0)

    def test_svg_and_mismatched_extensions_are_rejected(self):
        with self.assertRaises(ValidationError):
            media.ingest(SimpleUploadedFile("foto.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>"))
        with self.assertRaises(ValidationError):
            media.ingest(SimpleUploadedFile("foto.png", self.upload_image().read(), "image/png"))
        self.assertFalse(default_storage.exists("landing/draft"))

    def test_transparent_png_preserves_transparency(self):
        output = BytesIO()
        with Image.new("RGBA", (50, 40), (40, 62, 80, 0)) as logo:
            logo.save(output, format="PNG")
        photo = self.record(SimpleUploadedFile("marca.png", output.getvalue()))
        with default_storage.open(photo.file.name) as contents, Image.open(contents) as optimized:
            self.assertEqual(optimized.format, "PNG")
            self.assertEqual(optimized.getpixel((0, 0))[-1], 0)

    def test_disk_backed_upload_remains_readable(self):
        with TemporaryUploadedFile("video.mp4", "video/mp4", len(MP4), None) as upload:
            upload.write(MP4)
            video = self.record(upload)
            with default_storage.open(video.file.name) as contents:
                self.assertEqual(contents.read(), MP4)
            upload.seek(0)
            self.assertEqual(upload.read(), MP4)

    def test_replacement_of_a_different_kind_creates_no_draft_files(self):
        with self.assertRaises(ValidationError):
            media.ingest(SimpleUploadedFile("aula.mp4", MP4), expected_kind="image")
        self.assertFalse(default_storage.exists("landing/draft"))

    def test_vtt_must_fit_the_limit_and_have_a_valid_utf8_header(self):
        for data in (b"WEBVTTgarbage\n", b"WEBVTT\n\xff", b"WEBVTT\n" + b"x" * 200_001):
            with self.subTest(length=len(data)), self.assertRaises(ValidationError):
                media.ingest(SimpleUploadedFile("legendas.vtt", data))
        captions = self.record(SimpleUploadedFile("legendas.vtt", b"\xef\xbb\xbfWEBVTT\n\n"))
        self.assertEqual(captions.kind, "captions")
        self.assertEqual(self.read_response(self.get_public(media.describe(captions, published=True)["url"])),
                         b"\xef\xbb\xbfWEBVTT\n\n")

    def test_private_assets_cannot_be_requested_from_public_storage(self):
        photo = self.record(self.upload_image())
        draft = media.describe(photo)
        tentative_name = f"{photo.digest}-w1600.jpg"
        self.assertEqual(draft["url"], "/painel/landing/midias/1/arquivo/w1600/")
        self.assertEqual(draft["focal"], "0% 35%")
        for name in (tentative_name, photo.file.name, f"../draft/{tentative_name}", "..\\draft\\photo.jpg"):
            with self.subTest(name=name), self.assertRaises(Http404):
                media.public_file(self.factory.get("/"), name)
        with self.assertRaises(Http404):
            media.serve_draft(self.factory.get("/"), photo, "original")

    def test_published_variants_are_immutable_after_replacement(self):
        photo = self.record(self.upload_image())
        published = media.describe(photo, published=True)
        self.assertRegex(published["url"], r"^/lp-media/[0-9a-f]{64}-w1600\.jpg$")
        self.assertRegex(published["srcset"], r"^/lp-media/[0-9a-f]{64}-w800\.jpg 800w, .+ 1600w$")
        original = self.get_public(published["url"])
        self.assertEqual(original["Cache-Control"], "public, max-age=31536000, immutable")
        self.assertEqual(original["X-Content-Type-Options"], "nosniff")
        self.assertRegex(original["ETag"], r'^"[0-9a-f]{64}"$')
        original_data = self.read_response(original)
        replacement = self.record(self.upload_image(color="darkred"), decorative=True)
        replaced = media.describe(replacement, published=True)
        self.assertNotEqual(replaced["url"], published["url"])
        self.assertEqual(replaced["alt"], "")
        self.assertEqual(self.read_response(self.get_public(published["url"])), original_data)
        small_url = published["srcset"].split()[0]
        with Image.open(BytesIO(self.read_response(self.get_public(small_url)))) as optimized:
            self.assertEqual(optimized.size, (800, 400))
        self.assertEqual(self.get_public(published["url"], HTTP_IF_NONE_MATCH=original["ETag"]).status_code, 304)

    def test_interrupted_publish_cannot_leave_a_visible_partial_copy(self):
        photo = self.record(self.upload_image())
        name = f"{photo.digest}-w1600.jpg"
        save = default_storage.save

        def interrupt_copy(path, contents):
            save(path, SimpleUploadedFile("partial", b"partial"))
            raise OSError("interrupted write")

        with patch.object(default_storage, "save", side_effect=interrupt_copy), self.assertRaises(OSError):
            media.describe(photo, published=True)
        with self.assertRaises(Http404):
            media.public_file(self.factory.get("/"), name)
        self.assertFalse(default_storage.listdir("landing/public")[1])
        published = media.describe(photo, published=True)
        with Image.open(BytesIO(self.read_response(self.get_public(published["url"])))) as optimized:
            self.assertEqual(optimized.size, (1600, 800))

    def test_mp4_range_can_seek_and_reports_out_of_bounds_requests(self):
        video = self.record(SimpleUploadedFile("aula.mp4", MP4))
        self.assertTrue(PurePosixPath(video.file.name).name == "original.mp4")
        url = media.describe(video, published=True)["url"]
        self.assertRegex(url, r"^/lp-media/v/[0-9a-f]{64}\.mp4$")
        response = self.get_public(url, HTTP_RANGE="bytes=4-7")
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response["Content-Range"], "bytes 4-7/28")
        self.assertEqual(response["Accept-Ranges"], "bytes")
        self.assertEqual(response["Content-Length"], "4")
        self.assertEqual(self.read_response(response), b"ftyp")
        suffix = self.get_public(url, HTTP_RANGE="bytes=-4")
        self.assertEqual((suffix.status_code, self.read_response(suffix)), (206, b"mdat"))
        invalid = self.get_public(url, HTTP_RANGE="bytes=28-")
        self.assertEqual(invalid.status_code, 416)
        self.assertEqual(invalid["Content-Range"], "bytes */28")
