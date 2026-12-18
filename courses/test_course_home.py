from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from users.models import User
from .models import Course, Enrollment, Lesson, LiveEvent, Module, Progress, SavedLesson


class CourseHomeTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="mentor", role="CREATOR")
        self.user = User.objects.create_user(username="membro")
        self.student = self.user.student_profile
        self.course = self.make_course("principal")
        self.enrollment = Enrollment.objects.create(course=self.course, student=self.student, plan_started_on=timezone.localdate())
        self.module = Module.objects.create(course=self.course, title="Respiração")
        self.a = Lesson.objects.create(module=self.module, title="Aula inicial", duration_seconds=600)
        self.b = Lesson.objects.create(module=self.module, title="Aula posterior", duration_seconds=300, order=1)
        self.now = timezone.now()
        self.client.force_login(self.user)

    def make_course(self, slug):
        return Course.objects.create(title=slug, slug=slug, creator=self.owner.creator_profile, is_published=True)

    def page(self, name):
        return self.client.get(reverse(name, args=[self.course.slug]))

    def home(self):
        return self.client.get(reverse("dashboard"))

    def test_switcher_contains_only_accessible_courses_and_persists_selection(self):
        response = self.home()
        self.assertTemplateUsed(response, "area_aluno/inicio.html")
        self.assertNotContains(response, 'aria-label="Curso em destaque"')
        other = self.make_course("segundo")
        Enrollment.objects.create(student=self.student, course=other)
        expired = self.make_course("vencido")
        Enrollment.objects.create(student=self.student, course=expired, access_policy="periods")
        response = self.home()
        self.assertEqual(response.context["hero"]["course"], self.course)
        self.assertEqual({c["slug"] for c in response.context["switcher"]}, {self.course.slug, other.slug})
        self.assertContains(response, reverse("course_home", args=[other.slug]))
        self.assertRedirects(self.client.get(reverse("course_home", args=[other.slug])), reverse("dashboard"))
        self.assertEqual(self.home().context["hero"]["course"], other)

    def test_dashboard_drops_unpublished_selection_and_redirects_without_enrollment(self):
        self.page("course_home")
        self.course.is_published = False
        self.course.save(update_fields=["is_published"])
        self.assertRedirects(self.home(), reverse("my_courses"))
        self.assertNotIn("active_course_slug", self.client.session)

    def test_interrupted_across_courses_and_resume_from_last_authorized_open(self):
        other = self.make_course("outro")
        Enrollment.objects.create(student=self.student, course=other)
        x = Lesson.objects.create(module=Module.objects.create(course=other, title="Outro módulo"), title="Outra aula")
        Progress.objects.create(lesson=x, student=self.student, last_heartbeat_at=self.now, max_position_seconds=10)
        Progress.objects.create(lesson=self.a, student=self.student, started_at=self.now-timedelta(days=1), max_position_seconds=450)
        self.page("course_home")
        self.client.get(reverse("lesson_detail", args=[self.course.slug, self.b.pk]))
        response = self.home()
        self.assertEqual(response.context["hero"]["resume"]["id"], self.b.pk)
        self.assertEqual([c["id"] for c in response.context["rails"][0]["items"]], [x.pk, self.a.pk])
        self.assertEqual(response.context["rails"][0]["items"][1]["pct"], 75)
        self.assertEqual(len(response.context["rails"]), 4)
        Progress.objects.filter(lesson=self.a).update(is_completed=True)
        self.assertEqual([c["id"] for c in self.home().context["rails"][0]["items"]], [x.pk])

    def test_new_lessons_are_recent_and_unstarted(self):
        Lesson.objects.filter(pk=self.a.pk).update(published_at=self.now-timedelta(days=13))
        Lesson.objects.filter(pk=self.b.pk).update(published_at=self.now-timedelta(days=15))
        response = self.home()
        cards = response.context["rails"][1]["items"]
        self.assertEqual([c["is_new"] for c in cards], [True, False])
        self.assertIsNone(response.context["hero"]["resume"])
        self.assertEqual(response.context["hero"]["resume_label"], "Começar")
        self.assertNotContains(response, 'aria-label="Continue assistindo"')

    def test_sheet_deep_link_starts_at_requested_module_and_omits_drafts(self):
        future = Module.objects.create(course=self.course, title="Próximo módulo", order=2, release_month=2)
        locked = Lesson.objects.create(module=future, title="01 - Simulação.pdf.")
        Lesson.objects.create(module=future, title="Rascunho interno", status="draft")
        response = self.client.get(reverse("dashboard"), {"detalhe": self.course.slug, "modulo": 1})
        self.assertTrue(response.context["sheets"][0]["open"])
        self.assertEqual(response.context["sheets"][0]["module_index"], 1)
        self.assertContains(response, f'id="detalhe-{self.course.slug}" open')
        self.assertContains(response, "Simulação")
        self.assertContains(response, "Libera em ")
        self.assertNotContains(response, "Rascunho interno")
        self.assertNotContains(response, reverse("lesson_detail", args=[self.course.slug, locked.pk]))
        self.assertEqual(self.client.get(reverse("lesson_detail", args=[self.course.slug, locked.pk])).status_code, 403)
        self.enrollment.refresh_from_db()
        self.assertIsNone(self.enrollment.last_lesson_id)

    def test_news_legacy_url_goes_to_notifications(self):
        self.assertRedirects(self.page("course_news"), reverse("notifications"))

    def test_legacy_list_redirect_keeps_saves_private(self):
        SavedLesson.objects.create(student=self.student, lesson=self.b)
        other = User.objects.create_user(username="vizinho").student_profile
        SavedLesson.objects.create(student=other, lesson=self.a)
        self.assertRedirects(self.page("course_saved"), reverse("minha_lista"))
        response = self.client.get(reverse("minha_lista"))
        self.assertContains(response, self.b.title)
        self.assertNotContains(response, self.a.title)

    def test_no_foreign_or_unpublished_course_in_sheet_or_switcher(self):
        unrelated = self.make_course("estranho")
        hidden = self.make_course("rascunho")
        hidden.is_published = False
        hidden.save()
        Enrollment.objects.create(student=self.student, course=hidden)
        response = self.client.get(reverse("dashboard"), {"detalhe": unrelated.slug})
        self.assertFalse(any(sheet["open"] for sheet in response.context["sheets"]))
        self.assertNotContains(response, unrelated.title)
        self.assertNotContains(response, hidden.title)

    def test_only_nearest_future_live_event_and_real_reminder(self):
        other = self.make_course("curso-extra")
        LiveEvent.objects.create(course=other, title="Privado", starts_at=self.now+timedelta(hours=1))
        LiveEvent.objects.create(course=self.course, title="Andamento", starts_at=self.now-timedelta(minutes=1))
        self.assertIsNone(self.home().context["live"])
        event = LiveEvent.objects.create(title="Geral amanhã", starts_at=self.now+timedelta(days=1))
        LiveEvent.objects.create(course=self.course, title="Outro evento", starts_at=self.now+timedelta(days=2))
        response = self.home()
        self.assertEqual(response.context["live"], event)
        self.assertNotContains(response, "Privado")
        self.assertNotContains(response, "Outro evento")
        url = reverse("live_remind", args=[event.pk])
        self.assertTrue(self.client.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()["active"])
        self.assertContains(self.home(), "Lembrete ativo")
        self.assertFalse(self.client.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()["active"])

    def test_every_course_page_rejects_outsiders_and_expired_plans(self):
        for role in ("expired", "outsider"):
            if role == "expired":
                self.enrollment.access_policy = "periods"
                self.enrollment.save()
            else:
                self.client.force_login(User.objects.create_user(username="de-fora"))
            for name in ("course_home", "course_saved", "course_news", "course_live", "course_trail", "course_ebooks"):
                with self.subTest(role=role, name=name):
                    response = self.page(name)
                    self.assertEqual(response.status_code, 403)
                    self.assertNotContains(response, self.a.title, status_code=403)
