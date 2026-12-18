from functools import wraps

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.urls import reverse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_safe

from .access import access_decision
from .models import Course, Enrollment
from .services import plan_status


def enrolled_page(view):
    @login_required
    @require_GET
    @wraps(view)
    def wrapped(request, course_slug):
        if request.user.role != "STUDENT":
            return redirect("painel:dashboard")
        course = get_object_or_404(Course, slug=course_slug, is_published=True)
        enrollment = Enrollment.objects.filter(student=request.user.student_profile, course=course
                                                ).select_related("course", "student").prefetch_related("access_periods").first()
        decision = access_decision(enrollment)
        if not decision.allowed:
            return render(request, "courses/access_pending.html", {
                "course": course, "access": decision, "plan": plan_status(enrollment) if enrollment else None
            }, status=403)
        request.session["active_course_slug"] = course.slug
        return view(request, enrollment)
    return wrapped


@login_required
@require_GET
def choose_course(request, section):
    if request.user.role != "STUDENT":
        return redirect("painel:dashboard")
    if section not in {"inicio", "trilha", "minha-lista", "ebooks", "ao-vivo"}:
        raise Http404
    return redirect("my_courses")



@login_required
@require_safe
@never_cache
def catalog(request):
    if request.user.role != "STUDENT":
        return redirect("painel:dashboard")
    return redirect("my_courses")


@enrolled_page
def home(request, enrollment):
    return redirect('dashboard')


@enrolled_page
def news(request, enrollment):
    return redirect("notifications")


@enrolled_page
def saved(request, enrollment):
    return redirect("minha_lista")


@enrolled_page
def live(request, enrollment):
    return redirect(reverse("live_classes", query={"curso": enrollment.course.slug}))


@enrolled_page
def trail(request, enrollment):
    from .area_aluno import detail_url
    return redirect(detail_url(enrollment.course))


@enrolled_page
def ebooks(request, enrollment):
    return redirect(reverse("ebooks", query={"curso": enrollment.course.slug}))
