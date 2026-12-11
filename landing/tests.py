import io
import json
from tempfile import TemporaryDirectory

from PIL import Image

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, TestCase, override_settings
from django.http import Http404
from django.urls import reverse


class LandingFlowTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user(
            username="landing-admin", email="landing-admin@example.org", role="ADMIN",
        )
        self.creator = get_user_model().objects.create_user(
            username="landing-editor", email="landing-editor@example.org", role="CREATOR",
        )

    def save_page(self, title, generation):
        from landing.services import default_draft

        page = {**default_draft()["page"], "seo_title": title}
        return self.client.post(reverse("painel:landing_edit", args=["page"]), {
            "generation": generation,
            "content": json.dumps(page),
        })

    def test_draft_and_published_revision_are_separate(self):
        from landing.models import LandingSite

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("painel:landing")).status_code, 200)
        self.assertEqual(Client().get("/landing/").status_code, 404)
        site = LandingSite.objects.get()
        self.assertEqual(self.save_page("Título publicado", site.generation).status_code, 302)
        site.refresh_from_db()
        self.assertEqual(self.client.post(reverse("painel:landing_publish"), {
            "generation": site.generation,
        }).status_code, 302)
        self.assertContains(Client().get("/landing/"), "Título publicado")
        site.refresh_from_db()
        self.assertEqual(self.save_page("Título em rascunho", site.generation).status_code, 302)
        self.assertContains(self.client.get(reverse("painel:landing_preview") + "?frame=1"), "Título em rascunho")
        self.assertNotContains(Client().get("/landing/"), "Título em rascunho")

    def test_stale_request_does_not_overwrite_the_draft(self):
        from landing.models import LandingSite

        self.client.force_login(self.admin)
        self.client.get(reverse("painel:landing"))
        generation = LandingSite.objects.get().generation
        self.assertEqual(self.save_page("Primeira edição", generation).status_code, 302)
        self.assertEqual(self.save_page("Rascunho desatualizado", generation).status_code, 409)
        self.assertEqual(LandingSite.objects.get().draft["page"]["seo_title"], "Primeira edição")

    def test_restore_builds_a_draft_and_keeps_the_current_public_page(self):
        from landing.models import LandingSite

        self.client.force_login(self.admin)
        self.client.get(reverse("painel:landing"))
        site = LandingSite.objects.get()
        versions = []
        for title in ("Publicação anterior", "Publicação atual"):
            self.assertEqual(self.save_page(title, site.generation).status_code, 302)
            site.refresh_from_db()
            self.assertEqual(self.client.post(reverse("painel:landing_publish"), {
                "generation": site.generation,
            }).status_code, 302)
            site.refresh_from_db()
            versions.append(site.published_revision_id)
        self.assertEqual(self.client.post(reverse("painel:landing_restore", args=[versions[0]]), {
            "generation": site.generation,
        }).status_code, 302)
        self.assertContains(self.client.get(reverse("painel:landing_preview") + "?frame=1"), "Publicação anterior")
        self.assertContains(Client().get("/landing/"), "Publicação atual")

    def test_uploaded_image_stays_private_until_published_and_survives_removal(self):
        from landing.models import LandingMedia, LandingSite

        buffer = io.BytesIO()
        Image.new("RGB", (80, 40), "navy").save(buffer, format="PNG")
        self.client.force_login(self.admin)
        self.client.get(reverse("painel:landing"))
        site = LandingSite.objects.get()
        library = reverse("painel:landing_media")
        with TemporaryDirectory() as folder, self.settings(MEDIA_ROOT=folder):
            self.assertEqual(self.client.post(library, {
                "generation": site.generation, "action": "upload", "alt": "Foto de teste da turma",
                "file": SimpleUploadedFile("turma.png", buffer.getvalue(), content_type="image/png"),
            }).status_code, 302)
            asset = LandingMedia.objects.get()
            self.assertEqual(Client().get(reverse("painel:landing_draft_file",
                kwargs={"pk": asset.pk, "variant": "w1600"})).status_code, 302)
            site.refresh_from_db()
            page = {**site.draft["page"], "share_image": {"media_id": asset.pk}}
            self.assertEqual(self.client.post(reverse("painel:landing_edit", args=["page"]), {
                "generation": site.generation, "content": json.dumps(page),
            }).status_code, 302)
            site.refresh_from_db()
            self.assertEqual(self.client.post(reverse("painel:landing_publish"), {
                "generation": site.generation,
            }).status_code, 302)
            site.refresh_from_db()
            url = site.published_revision.content["page"]["share_image"]["url"]
            self.assertTrue(url.startswith("/lp-media/"))
            self.assertIn(url.rsplit("/", 1)[-1], site.published_revision.media_names)
            published = Client().get(url)
            self.assertEqual(published.status_code, 200)
            contents = b"".join(published.streaming_content)
            published.close()
            self.assertEqual(self.client.post(library, {
                "generation": site.generation, "action": "remove", "media_id": asset.pk,
            }).status_code, 302)
            served = Client().get(url)
            self.assertEqual(served.status_code, 200)
            self.assertEqual(b"".join(served.streaming_content), contents)
            served.close()

    def test_publishing_hidden_section_keeps_its_media_private(self):
        from pathlib import Path

        from landing import services
        from landing.media import ingest
        from landing.models import LandingMedia

        buffer = io.BytesIO()
        Image.new("RGB", (80, 40), "yellow").save(buffer, format="PNG")
        with TemporaryDirectory() as folder, self.settings(MEDIA_ROOT=folder):
            image = LandingMedia.objects.create(**ingest(SimpleUploadedFile("turma.png", buffer.getvalue())))
            site = services.site_for_editing()
            top = next(section for section in site.draft["sections"] if section["key"] == "hero")
            top["visible"] = False
            top["data"]["background"] = {"media_id": image.pk}
            services.save_draft(site, site.generation, site.draft, self.admin)
            site.refresh_from_db()
            version = services.publish(site, site.generation, self.admin, "")
            name = f"{image.digest}-w1600{Path(image.file.name).suffix}"
            self.assertFalse(version.media_names)
            self.assertFalse((Path(folder) / "landing" / "public" / name).exists())
            self.assertEqual(Client().get(f"/lp-media/{name}").status_code, 404)

    def test_creator_needs_edit_permission_and_cannot_change_partner_brand(self):
        from landing.models import LandingSite

        self.client.force_login(self.creator)
        self.client.get(reverse("painel:landing"))
        site = LandingSite.objects.get()
        self.assertEqual(self.save_page("Sem permissão", site.generation).status_code, 403)
        self.creator.user_permissions.add(Permission.objects.get(codename="change_landing"))
        self.assertEqual(self.save_page("Rascunho da equipe", site.generation).status_code, 302)
        site.refresh_from_db()
        brand = {**site.draft["brand"], "partner_logo_light": None}
        request = {"generation": site.generation, "content": json.dumps(brand)}
        self.assertEqual(self.client.post(reverse("painel:landing_edit", args=["brand"]), request).status_code, 403)

    def test_creator_with_publish_permission_cannot_publish_unconfirmed_legal_content(self):
        from landing.models import LandingSite

        self.creator.user_permissions.add(Permission.objects.get(codename="publish_landing"))
        self.client.force_login(self.creator)
        self.client.get(reverse("painel:landing"))
        site = LandingSite.objects.get()
        response = self.client.post(reverse("painel:landing_publish"), {"generation": site.generation})
        self.assertContains(response, "textos institucionais provisórios", status_code=400)
        self.assertIsNone(LandingSite.objects.get().published_revision_id)

    def test_required_images_cannot_be_replaced_with_a_placeholder(self):
        from landing import services

        draft = services.default_draft()
        draft["page"]["share_image"] = {"url": "static/landing/img/inexistente.png"}
        self.assertIn("Selecione a imagem de compartilhamento.", services.publish_issues(draft))

    def test_development_media_cannot_serve_a_private_draft_under_an_alternate_path(self):
        from pathlib import Path

        from core.deploy_media import development_media

        with TemporaryDirectory() as folder:
            draft = Path(folder) / "landing" / "draft" / "private.jpg"
            draft.parent.mkdir(parents=True)
            draft.write_bytes(b"draft media")
            request = RequestFactory().get("/media/")
            with self.assertRaises(Http404):
                development_media(request, "courses/../landing/draft/private.jpg", folder)

    def test_fixed_footer_remains_visible_after_publication(self):
        from landing import services

        site = services.site_for_editing()
        site.draft["footer"]["visible"] = False
        services.save_draft(site, site.generation, site.draft, self.admin)
        site.refresh_from_db()
        services.publish(site, site.generation, self.admin, "")
        self.assertContains(Client().get("/landing/"), "Cursos presenciais ACLS e PALS realizados")

    def test_publishing_requires_permission_and_preview_requires_login(self):
        self.assertEqual(self.client.get(reverse("painel:landing_preview")).status_code, 302)
        self.client.force_login(self.creator)
        self.assertEqual(self.client.post(reverse("painel:landing_publish"), {"generation": 0}).status_code, 403)

    @override_settings(
        PUBLIC_PORTALS={"landing": "lp.example.org", "student": "student.example.org",
                        "producer": "producer.example.org"},
        ALLOWED_HOSTS=["lp.example.org", "student.example.org", "producer.example.org"],
    )
    def test_dedicated_host_isolated_from_existing_routes(self):
        from core.portal_routing import PublicPortalMiddleware

        with self.modify_settings(MIDDLEWARE={"append": [PublicPortalMiddleware.__module__ + ".PublicPortalMiddleware"]}):
            for path in ["/login/", "/painel/", "/dashboard/", "/courses/any/checkout/"]:
                self.assertEqual(self.client.get(path, HTTP_HOST="lp.example.org").status_code, 404)
            response = self.client.get("/robots.txt", HTTP_HOST="lp.example.org")
            self.assertContains(response, "Disallow: /")
            self.assertFalse(response.cookies)
