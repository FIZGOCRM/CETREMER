from tempfile import TemporaryDirectory
from io import BytesIO
from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from courses import models
from courses.models import Course, Enrollment, Lesson, Module, LessonMaterial
from users.models import User


class MaterialLibraryTests(TestCase):
    def test_each_pdf_has_its_own_optional_library_cover(self):
        other = Course.objects.create(is_published=True, title='Segundo curso', slug='segundo', creator=self.owner.creator_profile)
        Enrollment.objects.create(student=self.user.student_profile, course=other)
        other_material = models.CourseMaterial.objects.create(course=other, title='Caderno de outro curso', cover='courses/ebooks/outra-capa.png')
        extra = LessonMaterial.objects.create(lesson=self.lesson, title='Leitura complementar', url='https://example.org/leitura.pdf', order=2)
        general = models.CourseMaterial.objects.create(course=self.course, title='Caderno',
            file=SimpleUploadedFile('caderno.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'))
        for kind, material in [('lesson', extra), ('course', general)]:
            url = reverse('painel:material_cover', args=[self.course.pk, kind, material.pk])
            self.assertEqual(self.client.post(url).status_code, 403)
            self.client.force_login(self.owner)
            image = BytesIO()
            Image.new('RGB', (40, 60)).save(image, 'PNG')
            upload = SimpleUploadedFile('capa.png', image.getvalue(), content_type='image/png')
            self.assertEqual(self.client.post(url, {'cover': upload}).status_code, 302)
            material.refresh_from_db()
            self.client.force_login(self.user)
            for path in (reverse('course_ebooks', args=[self.course.slug]), reverse('ebooks')):
                page = self.client.get(path, follow=True)
                if path == reverse('ebooks'):
                    self.assertContains(page, other_material.cover.url)
                else:
                    self.assertEqual(page.redirect_chain, [(f"{reverse('ebooks')}?curso={self.course.slug}", 302)])
                    self.assertNotContains(page, other_material.cover.url)
                self.assertContains(page, material.cover.url)
                self.assertContains(page, self.material.title)
        self.material.refresh_from_db()
        self.assertFalse(self.material.cover)
        self.client.force_login(self.owner)
        invalid = SimpleUploadedFile('foto.png', b'invalid', content_type='image/png')
        self.assertContains(self.client.post(url, {'cover': invalid}), 'errorlist')
        old_name = general.cover.name
        general.refresh_from_db()
        self.assertEqual(general.cover.name, old_name)
        self.assertEqual(self.client.post(url, {'action':'remove'}).status_code, 302)
        general.refresh_from_db()
        self.assertFalse(general.cover)
        self.assertTrue(general.file)

    def test_cover_editor_scopes_lesson_to_course_and_drafts_stay_out_of_library(self):
        other = Course.objects.create(title='Outro curso', slug='outro', creator=self.owner.creator_profile)
        self.client.force_login(self.owner)
        wrong_course = reverse('painel:material_cover', args=[other.pk, 'lesson', self.material.pk])
        self.assertEqual(self.client.post(wrong_course, {'action':'remove'}).status_code, 404)
        self.material.cover = 'courses/ebooks/capa-do-rascunho.png'
        self.material.save(update_fields=['cover'])
        self.lesson.status = 'draft'
        self.lesson.save(update_fields=['status'])
        self.client.force_login(self.user)
        for path in (reverse('course_ebooks', args=[self.course.slug]), reverse('ebooks')):
            self.assertNotContains(self.client.get(path, follow=True), self.material.cover.url)

    def setUp(self):
        self.folder = TemporaryDirectory(); self.addCleanup(self.folder.cleanup)
        self.media = override_settings(MEDIA_ROOT=self.folder.name); self.media.enable(); self.addCleanup(self.media.disable)
        self.owner = User.objects.create_user(username='material-owner', role='CREATOR')
        self.user = User.objects.create_user(username='material-student')
        self.course = Course.objects.create(is_published=True, title='Curso', slug='material-course', creator=self.owner.creator_profile)
        self.lesson = Lesson.objects.create(module=Module.objects.create(course=self.course, title='M'), title='A')
        Enrollment.objects.create(student=self.user.student_profile, course=self.course)
        self.material = LessonMaterial.objects.create(lesson=self.lesson, title='PDF da aula', file=SimpleUploadedFile('aula.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf'))
        self.client.force_login(self.user)

    def test_authenticated_file_response_marks_open_once_and_has_private_cache(self):
        response = self.client.get(f'/materiais/lesson/{self.material.pk}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response['Content-Disposition'].startswith('inline'))
        self.assertIn('no-store', response['Cache-Control'])
        response.close()
        download = self.client.get(f'/materiais/lesson/{self.material.pk}/?download=1')
        self.assertTrue(download['Content-Disposition'].startswith('attachment'))
        self.assertEqual(download['Cache-Control'], 'private, no-store')
        download.close()
        self.assertEqual(models.MaterialOpen.objects.count(), 1)

    def test_outsider_and_draft_cannot_download_or_see_in_library(self):
        outsider = User.objects.create_user(username='material-outsider')
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(f'/materiais/lesson/{self.material.pk}/').status_code, 403)
        self.assertEqual(self.client.get(f'/materiais/lesson/{self.material.pk}/?download=1').status_code, 403)
        self.client.force_login(self.user)
        self.lesson.status = 'draft'; self.lesson.save()
        self.assertEqual(self.client.get(f'/materiais/lesson/{self.material.pk}/').status_code, 403)
        self.assertNotContains(self.client.get('/dashboard/ebooks/'), 'PDF da aula')

    def test_lesson_lists_main_pdf_first_and_links_course_library(self):
        LessonMaterial.objects.create(lesson=self.lesson, title='Leitura extra', order=2, url='https://example.com/extra.pdf')
        url = reverse('lesson_detail', args=[self.course.slug, self.lesson.pk])
        response = self.client.get(url)
        page = response.content.decode()
        self.assertLess(page.index('PDF da aula'), page.index('Materiais adicionais'))
        self.assertLess(page.index('Materiais adicionais'), page.index('Leitura extra'))
        self.assertContains(response, 'Aula 1 · PDF')
        self.assertContains(response, reverse('course_ebooks', args=[self.course.slug]))
        self.assertContains(response, reverse('material_open', args=['lesson', self.material.pk]) + '?download=1')

    def test_course_pdf_has_upload_and_authenticated_library_entry(self):
        model = getattr(models, 'CourseMaterial', None)
        self.assertIsNotNone(model, 'Material do curso ainda não implementado')
        material = model.objects.create(course=self.course, title='PDF do curso', file=SimpleUploadedFile('curso.pdf',b'%PDF-1.4\n%%EOF',content_type='application/pdf'))
        response = self.client.get('/dashboard/ebooks/')
        self.assertContains(response, 'PDF do curso')
        self.assertContains(response, f'/materiais/course/{material.pk}/')
        self.assertNotContains(response, '/media/materials/')

    def test_anonymous_is_redirected_to_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(f'/materiais/lesson/{self.material.pk}/').status_code, 302)

    def test_admin_can_preview_draft_pdf_without_student_enrollment(self):
        self.lesson.status='draft';self.lesson.save()
        self.client.force_login(self.owner)
        response = self.client.get(f'/materiais/lesson/{self.material.pk}/')
        self.assertEqual(response.status_code, 200)
        response.close()

    def test_library_opened_filter_and_course_material_removal(self):
        model = getattr(models, 'CourseMaterial', None)
        self.assertIsNotNone(model, 'Material do curso ainda não implementado')
        material = model.objects.create(course=self.course, title='PDF teste já aberto', file=SimpleUploadedFile('curso.pdf',b'%PDF-1.4\n%%EOF',content_type='application/pdf'))
        self.client.get(f'/materiais/course/{material.pk}/').close()
        self.assertContains(self.client.get('/dashboard/ebooks/?kind=opened'), 'PDF teste já aberto')
        self.client.force_login(self.owner)
        self.client.post(f'/painel/cursos/{self.course.pk}/materiais/', {'action':'remove', 'material_id':material.pk})
        self.client.force_login(self.user)
        self.assertNotContains(self.client.get('/dashboard/ebooks/'), 'PDF teste já aberto')

    def test_direct_media_url_does_not_bypass_authentication(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.material.file.url).status_code, 404)

    def test_scheduled_module_cannot_expose_its_pdf(self):
        self.lesson.module.release_month=2;self.lesson.module.save()
        self.assertEqual(self.client.get(f'/materiais/lesson/{self.material.pk}/').status_code, 403)
        self.assertNotContains(self.client.get('/dashboard/ebooks/'), 'PDF da aula')

    def test_upload_with_fake_pdf_mime_is_refused(self):
        from courses.models import CourseMaterial
        from courses.services import save_course_material
        from django.core.exceptions import ValidationError
        material=CourseMaterial(course=self.course,title='Falso',file=SimpleUploadedFile('falso.pdf',b'HTML ou texto',content_type='application/pdf'))
        with self.assertRaises(ValidationError):
            save_course_material(material,actor=self.owner)
        self.assertFalse(CourseMaterial.objects.exists())
