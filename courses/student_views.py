from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from community.models import CommunityPost
from community.selectors import visible_posts
from core.http import json_error

from .access import access_decision, accessible_courses, lesson_availability
from .models import Course, Enrollment, Lesson, Module, Progress
from .selectors import ordered_lessons, progress_info, course_modules, member_summary, lesson_quiz_state
from .services import set_lesson_progress, plan_status


@login_required
def dashboard(request):
    if request.user.role != "STUDENT":
        return redirect("painel:dashboard")
    from .area_aluno import enrollments_for, home_context
    enrollments = sorted(
        enrollments_for(request.user.student_profile),
        key=lambda e: e.last_accessed_at or e.enrolled_at, reverse=True,
    )
    active = [e for e in enrollments if access_decision(e).allowed]
    if not active:
        request.session.pop("active_course_slug", None)
        return redirect("my_courses")
    selected = request.session.get("active_course_slug")
    enrollment = next((e for e in active if e.course.slug == selected), active[0])
    request.session["active_course_slug"] = enrollment.course.slug
    return render(request, "area_aluno/inicio.html", home_context(request, active, enrollment))



@login_required
def member_course(request, course_slug):
    course = get_object_or_404(Course, slug=course_slug, is_published=True)
    if request.user.role != "STUDENT":
        return redirect("painel:dashboard")
    enrollment = Enrollment.objects.filter(student=request.user.student_profile, course=course).first()
    decision = access_decision(enrollment)
    if not decision.allowed:
        return render(request, "courses/access_pending.html", {"course": course, "access": decision, "plan": plan_status(enrollment) if enrollment else None}, status=403)
    from .area_aluno import detail_url
    return redirect(detail_url(course))


@login_required
def member_section(request, section):
    if request.user.role != "STUDENT":
        return redirect("painel:dashboard")
    redirects={'notificacoes':'notifications','ajuda':'support'}
    if section in redirects:return redirect(redirects[section])
    if section != 'progresso':raise Http404
    if section == "progresso":
        summary = member_summary(request.user.student_profile)
        items = summary['items']
        return render(request, "courses/member_progress.html", {
            'summary': summary, "progress_items": items, "completed_count": summary['completed'],
        })
    raise Http404


@login_required
def lesson_detail(request, course_slug, lesson_id):
    course = get_object_or_404(Course, slug=course_slug, is_published=True)
    lesson = get_object_or_404(Lesson, id=lesson_id, module__course=course)
    if request.user.role != "STUDENT":
        return redirect("course_preview", course_slug=course.slug)
    student = request.user.student_profile
    enrollment = Enrollment.objects.filter(student=student, course=course).first()
    if not enrollment:
        return render(request,"courses/access_pending.html",{"course":course,"access":access_decision(None)},status=403)
    decision = access_decision(enrollment)
    if not decision.allowed:
        return render(
            request,
            "courses/access_pending.html",
            {"course": course, "access": decision, "plan": plan_status(enrollment)},
            status=403,
        )
    availability = lesson_availability(enrollment, lesson)
    if availability.state == 'draft':
        raise Http404
    if availability.state != 'available':
        return render(request, 'courses/lesson_locked.html', {'course': course, 'availability': availability}, status=403)
    if not getattr(request,"member_preview",False):
        enrollment.last_accessed_at = timezone.now()
        enrollment.last_lesson = lesson
        enrollment.save(update_fields=["last_accessed_at", "last_lesson"])
    from .area_aluno import course_context
    from .models import LessonLike
    content = course_context(enrollment, detail_slug=request.GET.get("detalhe"))
    cards = content["cards"]
    index = next(i for i, card in enumerate(cards) if card["id"] == lesson.pk)
    current = cards[index]
    module = content["modules"][current["module_index"]]
    for card in module["lessons"]:
        card["is_current"] = card["id"] == lesson.pk
    sheet = content["sheet"]
    sheet["module_index"] = module["index"]
    previous = next((card for card in reversed(cards[:index]) if not card["is_locked"]), None)
    following = next((card for card in cards[index + 1:] if not card["is_locked"]), None)
    # Keep the previous lesson object for integrations that use its primary key.
    previous_lesson = previous["lesson"] if previous else None
    if previous_lesson:
        previous_lesson.url = previous["url"]
    progress = Progress.objects.filter(student=student, lesson=lesson).first()
    return render(request, "area_aluno/aula.html", {
        "course": course, "lesson": lesson, "lesson_title": current["title"],
        "progress": progress, "is_completed": current["is_done"], "is_saved": current["saved"],
        "module": module, "sheet": sheet, "prev_lesson": previous_lesson, "next_lesson": following,
        "next_lesson_nav": following["lesson"] if following else None,
        "is_liked": LessonLike.objects.filter(student=student, lesson=lesson).exists(),
        "kicker": f"{course.title} · Módulo {module['n']} · Aula {current['n']}",
        "lesson_index": index + 1, "total": len(cards),
        "watched_pct": min(100, round(100 * progress.watched_seconds / lesson.duration_seconds))
            if progress and lesson.duration_seconds else 0,
        "notes": lesson.notes.filter(student=student).order_by("-created_at", "-pk"),
        "materials": lesson.materials.order_by("order", "pk"),
        "nav_current": "", **lesson_quiz_state(student, lesson),
    })


@login_required
@require_POST
def complete_lesson(request, lesson_id):
    return _progress_response(request, lesson_id, completed=True)


@login_required
@require_POST
def toggle_progress(request, lesson_id):
    return _progress_response(request, lesson_id)


def _progress_response(request, lesson_id, *, completed=None):
    lesson = get_object_or_404(
        Lesson.objects.select_related("module__course"), id=lesson_id
    )
    if request.user.role != "STUDENT":
        return json_error("Acesso negado.", status=403, code="student_required")
    try:
        result = set_lesson_progress(
            request.user.student_profile, lesson, completed=completed
        )
    except PermissionDenied as exc:
        return json_error(str(exc), status=403, code="enrollment_required")
    return JsonResponse(result)


@login_required
def live_classes(request):
    if request.user.role != "STUDENT":
        return redirect("painel:dashboard")
    courses = accessible_courses(request.user.student_profile).select_related(
        "category"
    )
    return render(
        request,
        "courses/live_classes.html",
        {
            "live_courses": [
                c for c in courses if c.live_meet_url or c.live_calendar_url
            ],
            "other_enrolled": [
                c for c in courses if not c.live_meet_url and not c.live_calendar_url
            ],
        },
    )


@login_required
def my_courses(request):
    if request.user.role!='STUDENT':return redirect('painel:courses')
    from .selectors import member_course_items
    return render(request,'courses/my_courses.html',{'my_courses':member_course_items(request.user.student_profile)})

@login_required
def search(request):
    if request.user.role!='STUDENT':return redirect('painel:courses')
    from .selectors import search_lessons
    term=request.GET.get('q','').strip()[:100]
    return render(request,'courses/search.html',{'results':search_lessons(request.user.student_profile,term) if term else [],'term':term})
