from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .access import module_release_date
from .models import Course, Enrollment, Lesson, LessonMaterial, Module, Progress
from users.models import User


class TrailAndLibraryTests(TestCase):
    def setUp(self):
        owner = User.objects.create_user(username="autor-trilha", role="CREATOR")
        user = User.objects.create_user(username="aluno-trilha")
        self.course = Course.objects.create(title="Urgência", slug="urgencia", creator=owner.creator_profile, is_published=True, cover_color="teal")
        self.enrollment = Enrollment.objects.create(course=self.course, student=user.student_profile, plan_started_on=timezone.localdate())
        self.first = Module.objects.create(course=self.course, title="Vias aéreas", order=1)
        self.second = Module.objects.create(course=self.course, title="Vertigem", order=1)
        self.locked = Module.objects.create(course=self.course, title="Módulo futuro", order=2, release_month=3)
        self.a = Lesson.objects.create(module=self.first, title="Primeira aula pública", order=4, duration_seconds=300)
        self.b = Lesson.objects.create(module=self.second, title="Exame da marcha", order=1, duration_seconds=600)
        self.future = Lesson.objects.create(module=self.locked, title="Título privado")
        self.extra = self.pdf(self.b, "Apêndice do material", 2)
        self.primary = self.pdf(self.b, "Caderno de leitura", 1)
        self.closed_pdf = self.pdf(self.future, "Material em agendamento", 0)
        draft = Lesson.objects.create(module=self.second, title="Rascunho de gravação", status="draft")
        self.pdf(draft, "PDF em edição", 0)
        Progress.objects.create(student=user.student_profile, lesson=self.b, last_position_seconds=180)
        self.client.force_login(user)
        self.trail = reverse("course_trail", args=[self.course.slug])
        self.library = reverse("course_ebooks", args=[self.course.slug])

    def pdf(self, lesson, title, order):
        return LessonMaterial.objects.create(lesson=lesson, title=title, order=order, url="https://example.org/book.pdf")

    def test_old_trail_opens_the_course_sheet_with_ordered_modules(self):
        response = self.client.get(self.trail, {"tema": self.second.pk}, follow=True)
        self.assertEqual(response.redirect_chain, [(reverse("dashboard") + "?detalhe=urgencia", 302)])
        sheet = response.context["sheets"][0]
        self.assertTrue(sheet["open"])
        self.assertEqual([m["title"] for m in sheet["modules"]], [self.first.title, self.second.title, self.locked.title])
        episode = sheet["modules"][1]["lessons"][0]
        self.assertEqual(episode["id"], self.b.pk)
        self.assertEqual(episode["pct"], 30)
        self.assertEqual(episode["dur_label"], "10 min")

    def test_legacy_course_library_uses_the_filtered_library_and_protected_links(self):
        response = self.client.get(self.library, follow=True)
        self.assertEqual(response.redirect_chain, [(reverse("ebooks") + "?curso=urgencia", 302)])
        self.assertEqual(response.context["selected_course"], self.course.pk)
        for material in (self.primary, self.extra):
            self.assertContains(response, material.title)
            self.assertContains(response, reverse("material_open", args=["lesson", material.pk]))
        self.assertNotContains(response, "https://example.org/book.pdf")
        self.assertNotContains(response, self.closed_pdf.title)
        self.assertNotContains(response, "PDF em edição")

    def test_locked_module_is_dated_and_protected(self):
        response = self.client.get(self.trail, follow=True)
        self.assertContains(response, module_release_date(self.enrollment, self.locked).strftime("%d/%m"))
        self.assertNotContains(response, reverse("lesson_detail", args=[self.course.slug, self.future.pk]))
        self.assertNotContains(response, reverse("material_open", args=["lesson", self.closed_pdf.pk]))
        self.assertNotContains(response, "Rascunho de gravação")
        self.assertEqual(self.client.get(reverse("material_open", args=["lesson", self.closed_pdf.pk])).status_code, 403)

    def test_cover_falls_back_from_lesson_to_module_to_course(self):
        self.course.cover_image = "courses/base.jpg"
        self.course.save()
        self.second.cover = "modules/trilha.jpg"
        self.second.save()
        self.b.cover = "lessons/especifica.jpg"
        self.b.save()
        response = self.client.get(self.trail, follow=True)
        self.assertContains(response, "lessons/especifica.jpg")
        self.assertContains(response, "courses/base.jpg")
        self.b.cover = ""
        self.b.save()
        response = self.client.get(reverse("course_home", args=[self.course.slug]), follow=True)
        self.assertEqual(response.context["sheets"][0]["modules"][1]["lessons"][0]["cover_url"], self.second.cover.url)
