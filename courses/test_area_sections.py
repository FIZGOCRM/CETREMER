from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from courses.models import Course, Enrollment, Lesson, Module, Progress, SavedLesson, StudyDay
from users.member_preview import SESSION_KEY, begin_preview
from users.models import User


class AreaSectionsTests(TestCase):
    def setUp(self):
        self.creator = User.objects.create_user(username='sections-owner', role='CREATOR')
        self.user = User.objects.create_user(username='sections-member')
        self.student = self.user.student_profile
        self.first = self.make_lesson('Primeiro', 'primeiro')
        self.second = self.make_lesson('Segundo', 'segundo')
        self.client.force_login(self.user)

    def make_lesson(self, title, slug):
        course = Course.objects.create(creator=self.creator.creator_profile, title=title, slug=slug, is_published=True)
        Enrollment.objects.create(student=self.student, course=course)
        module = Module.objects.create(course=course, title=f'Módulo {title}')
        return Lesson.objects.create(module=module, title=f'Aula {title}', duration_seconds=180)

    def test_courses_render_requested_sheet_and_only_show_status_for_blocked_enrollment(self):
        Enrollment.objects.filter(course=self.second.module.course).update(access_policy=Enrollment.AccessPolicy.PERIODS)
        response = self.client.get(reverse('my_courses'), {'detalhe': 'primeiro'})
        self.assertTemplateUsed(response, 'area_aluno/cursos.html')
        self.assertContains(response, 'id="detalhe-primeiro" open')
        self.assertContains(response, 'Ver situação')
        self.assertContains(response, reverse('member_course', args=['segundo']))
        self.assertNotContains(response, self.second.title)
        self.assertNotContains(response, 'id="detalhe-segundo"')

    def test_global_saved_order_and_visibility_respect_publication_and_access(self):
        for lesson in (self.first, self.second):
            SavedLesson.objects.create(student=self.student, lesson=lesson)
        draft = Lesson.objects.create(module=self.first.module, title='Rascunho', status='draft')
        SavedLesson.objects.create(student=self.student, lesson=draft)
        Enrollment.objects.filter(course=self.first.module.course).update(access_policy=Enrollment.AccessPolicy.PERIODS)
        response = self.client.get(reverse('minha_lista'))
        items = response.context['items']
        self.assertEqual([item['id'] for item in items], [self.second.pk, self.first.pk])
        self.assertFalse(items[0]['is_locked'])
        self.assertTrue(items[1]['is_locked'])
        self.assertNotContains(response, draft.title)
        remove_url = reverse('lesson_reaction', args=[self.second.pk, 'saved'])
        self.assertEqual(self.client.post(remove_url, {'active': False}, content_type='application/json').json(), {'active': False})
        self.assertNotContains(self.client.get(reverse('minha_lista')), self.second.title)

    def test_progress_uses_actual_study_time_and_certificate_eligibility(self):
        self.student.full_name = 'Pessoa Estudante'
        self.student.cpf = '52998224725'
        self.student.save()
        Progress.objects.create(student=self.student, lesson=self.first, is_completed=True)
        Progress.objects.create(student=self.student, lesson=self.second, started_at=timezone.now())
        StudyDay.objects.create(student=self.student, date=timezone.localdate(), seconds=5400)
        SavedLesson.objects.create(student=self.student, lesson=self.first)
        url = reverse('member_section', args=['progresso'])
        response = self.client.get(url)
        self.assertEqual([item['value'] for item in response.context['stats']], [1, '1,5', 1, 1])
        by_course = {p['course'].slug: p for p in response.context['courses']}
        self.assertTrue(by_course['primeiro']['can_issue'])
        self.assertFalse(by_course['segundo']['can_issue'])
        self.assertNotContains(response, '70%')
        self.client.post(reverse('issue_certificate', args=['primeiro']))
        response = self.client.get(url)
        self.assertContains(response, 'Ver certificado')

    def test_search_uses_active_course_for_empty_term_and_modules_for_results(self):
        session = self.client.session
        session['active_course_slug'] = 'primeiro'
        session.save()
        response = self.client.get(reverse('member_search'))
        self.assertEqual([card['id'] for card in response.context['results']], [self.first.pk])
        self.assertEqual(response.context['suggestions'], [self.first.module.title])
        response = self.client.get(reverse('member_search'), {'q': self.second.module.title})
        self.assertEqual(response.context['results'][0]['kicker'], 'Segundo · M1')
        response = self.client.get(reverse('member_search'), {'q': 'inexistente'})
        self.assertContains(response, 'Limpar busca')

    def test_preview_can_browse_list_but_cannot_change_it(self):
        SavedLesson.objects.create(student=self.student, lesson=self.first)
        self.client.force_login(self.creator)
        session = self.client.session
        session[SESSION_KEY] = begin_preview(self.creator, self.user)
        session.save()
        response = self.client.get(reverse('minha_lista'))
        self.assertContains(response, self.first.title)
        self.assertNotContains(response, 'data-es-save=')
        url = reverse('lesson_reaction', args=[self.first.pk, 'saved'])
        self.assertEqual(self.client.post(url, {'active': False}, content_type='application/json').status_code, 403)
        self.assertTrue(SavedLesson.objects.filter(student=self.student, lesson=self.first).exists())
