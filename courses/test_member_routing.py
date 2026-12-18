from django.test import TestCase
from django.urls import reverse

from courses.models import Course, Enrollment
from users.models import Notification, User


class MemberRoutingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="route-student")
        creator = User.objects.create_user(username="route-owner", role="CREATOR")
        self.course = Course.objects.create(title="Curso de teste", slug="curso", is_published=True,
                                            creator=creator.creator_profile)
        Enrollment.objects.create(student=self.user.student_profile, course=self.course)
        self.client.force_login(self.user)

    def test_old_addresses_reach_their_new_pages(self):
        slug = self.course.slug
        detail = reverse("dashboard", query={"detalhe": slug})
        routes = [
            ("course_home", [slug], reverse("dashboard")),
            ("member_course", [slug], detail),
            ("course_trail", [slug], detail),
            ("course_saved", [slug], reverse("minha_lista")),
            ("course_news", [slug], reverse("notifications")),
            ("course_ebooks", [slug], reverse("ebooks", query={"curso": slug})),
            ("course_live", [slug], reverse("live_classes", query={"curso": slug})),
            ("course_catalog", [], reverse("my_courses")),
            ("choose_course", ["trilha"], reverse("my_courses")),
        ]
        for name, args, destination in routes:
            with self.subTest(name=name):
                self.assertRedirects(self.client.get(reverse(name, args=args)), destination)

    def test_read_all_json_changes_only_current_student(self):
        mine = Notification.objects.create(user=self.user, title="Minha notificação")
        other = User.objects.create_user(username="route-other")
        private = Notification.objects.create(user=other, title="Outra notificação")
        page = self.client.get(reverse("notifications"))
        self.assertContains(page, "Hoje")
        self.assertContains(page, mine.title)
        self.assertNotContains(page, private.title)
        response = self.client.post(reverse("notifications_read_all"), HTTP_ACCEPT="application/json")
        self.assertEqual(response.json(), {"ok": True})
        mine.refresh_from_db()
        private.refresh_from_db()
        self.assertIsNotNone(mine.read_at)
        self.assertIsNone(private.read_at)
