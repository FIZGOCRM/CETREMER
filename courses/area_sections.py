"""Courses, saved lessons, study progress and lesson search in the student area."""

from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from .access import access_decision
from .area_aluno import course_contexts, duration_label, enrollments_for
from .models import SavedLesson, StudyDay
from .selectors import member_course_items, search_lessons


def _saved(student):
    return SavedLesson.objects.filter(
        student=student, lesson__module__course__enrollments__student=student,
        lesson__module__course__is_published=True, lesson__module__status='published', lesson__status='published',
    )


@login_required
def my_courses(request):
    if request.user.role != 'STUDENT':
        return redirect('painel:courses')
    contexts = course_contexts(enrollments_for(request.user.student_profile), request.GET.get('detalhe'),
                               request.GET.get('modulo'))
    for ctx in contexts:
        card = ctx['course_card']
        if card['access_blocked']:
            card.update(resume_url=reverse('member_course', args=[card['course'].slug]), resume_label='Ver situação')
    return render(request, 'area_aluno/cursos.html', {
        'nav_current': 'cursos', 'courses': [ctx['course_card'] for ctx in contexts],
        'sheets': [ctx['sheet'] for ctx in contexts if ctx['sheet']],
    })


@login_required
def saved_lessons(request):
    if request.user.role != 'STUDENT':
        return redirect('painel:dashboard')
    student = request.user.student_profile
    saved = list(_saved(student).order_by('-created_at', '-pk').values_list('lesson_id', 'lesson__module__course_id'))
    enrollments = enrollments_for(student).filter(course_id__in={course_id for _, course_id in saved})
    cards = {card['id']: card for ctx in course_contexts(enrollments) for card in ctx['cards']}
    return render(request, 'area_aluno/minha_lista.html', {
        'nav_current': 'lista', 'items': [cards[pk] for pk, _ in saved if pk in cards],
    })


def _requirement(label, ok, state=None):
    return {'label': label, 'ok': ok, 'state': state or ('Concluído' if ok else 'Pendente')}


def _progress_course(item):
    course = item['course']
    done, total = item['completed'], item['total']
    requirements = [_requirement('Concluir todas as aulas', item['all_lessons'], f'{done}/{total}')]
    if item['has_final']:
        best = item['final_best_score']
        requirements.append(_requirement('Obter 70% na avaliação final', best is not None and best >= 70))
    requirements.append(_requirement('Informar nome completo e CPF', item['certificate_data_ok']))
    if not item['access'].allowed:
        requirements.append(_requirement('Cumprir os requisitos durante o acesso', item['certificate_access_ok']))
    next_lesson = item['next_lesson']
    resume_url = reverse('member_course', args=[course.slug])
    if next_lesson and item['access'].allowed:
        resume_url = reverse('lesson_detail', args=[course.slug, next_lesson.pk])
    return {
        'course': course, 'pct': item['pct'], 'done': done, 'total': total,
        'duration_label': duration_label(item['duration_seconds']), 'requirements': requirements,
        'can_issue': item['certificate_ready'], 'certificate': item['certificate'],
        'certificate_url': reverse('issue_certificate', args=[course.slug]),
        'resume_url': resume_url, 'access_blocked': not item['access'].allowed,
        'needs_assessment': item['status'] == 'exam', 'data_ok': item['certificate_data_ok'],
    }


@login_required
def member_section(request, section):
    if request.user.role != 'STUDENT':
        return redirect('painel:dashboard')
    redirects = {'notificacoes': 'notifications', 'ajuda': 'support'}
    if section in redirects:
        return redirect(redirects[section])
    if section != 'progresso':
        raise Http404
    student = request.user.student_profile
    items = member_course_items(student)
    done = sum(item['completed'] for item in items)
    total = sum(item['total'] for item in items)
    seconds = StudyDay.objects.filter(student=student).aggregate(seconds=Sum('seconds'))['seconds'] or 0
    stats = [
        {'label': 'Aulas concluídas', 'value': done, 'note': f'de {total} aulas'},
        {'label': 'Horas de estudo', 'value': f'{seconds / 3600:.1f}'.replace('.', ','), 'note': 'horas estudadas'},
        {'label': 'Em andamento', 'value': sum(item['in_progress'] for item in items), 'note': 'aulas iniciadas'},
        {'label': 'Na sua lista', 'value': _saved(student).count(), 'note': 'aulas guardadas'},
    ]
    return render(request, 'area_aluno/progresso.html', {
        'nav_current': 'progresso', 'stats': stats, 'courses': [_progress_course(item) for item in items],
        'completed_count': done,
    })


@login_required
def search(request):
    if request.user.role != 'STUDENT':
        return redirect('painel:courses')
    student = request.user.student_profile
    term = request.GET.get('q', '').strip()[:100]
    enrollments = list(enrollments_for(student))
    allowed = [enrollment for enrollment in enrollments if access_decision(enrollment).allowed]
    active = next((enrollment for enrollment in allowed
                   if enrollment.course.slug == request.session.get('active_course_slug')), None)
    if active is None and allowed:
        active = max(allowed, key=lambda enrollment: enrollment.last_accessed_at or enrollment.enrolled_at)
    matches = search_lessons(student, term) if term else []
    needed = {match['lesson'].module.course_id for match in matches}
    if active:
        needed.add(active.course_id)
    contexts = {ctx['course_card']['course'].pk: ctx for ctx in course_contexts(e for e in enrollments if e.course_id in needed)}
    active_context = contexts.get(active.course_id, {}) if active else {}
    suggestions = list(dict.fromkeys(module['title'] for module in active_context.get('modules', [])))[:6]
    if term:
        cards = {card['id']: card for ctx in contexts.values() for card in ctx['cards']}
        results = [dict(cards[lesson.pk], kicker=f'{lesson.module.course.title} · M{cards[lesson.pk]["module_n"]}')
                   for match in matches if (lesson := match['lesson']).pk in cards]
    else:
        results = [card for card in active_context.get('cards', []) if not card['is_done']][:8]
    return render(request, 'area_aluno/busca.html', {
        'nav_current': 'busca', 'term': term, 'results': results, 'suggestions': suggestions,
    })
