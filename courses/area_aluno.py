"""Presentation data shared by the student home, course sheets and lesson pages."""
from collections import defaultdict
from datetime import timedelta
from math import ceil
import re
from urllib.parse import urlencode

from django.db.models import Prefetch, Q
from django.urls import reverse
from django.utils import timezone

from .access import access_decision, lesson_availability
from .demo_study import is_demo_student
from .services import plan_status
from .models import Enrollment, Lesson, LiveEvent, LiveReminder, Module, Progress, Quiz, SavedLesson

HUES = (356, 18, 200, 280, 160, 34, 8, 262)


def duration_label(seconds):
    hours, minutes = divmod(ceil(max(seconds, 0) / 60), 60)
    if hours:
        return f"{hours} h {minutes:02} min" if minutes else f"{hours} h"
    return f"{minutes} min"


def lesson_title(title):
    clean = re.sub(r"^\s*\d+\s*[-–—.)]\s*", "", title.strip()).rstrip(". ")
    return re.sub(r"\.(pdf|mp4|mov|pptx?)$", "", clean, flags=re.I).rstrip(". ") or title


def cover_url(*fields):
    return next((field.url for field in fields if field), "")


def enrollments_for(student):
    return (Enrollment.objects.filter(student=student, course__is_published=True)
            .select_related("student", "course__category").prefetch_related("access_periods", "access_changes")
            .order_by("-enrolled_at", "pk"))


def _lesson_card(enrollment, lesson, index, number, record, saved, completed, today):
    course = enrollment.course
    availability = lesson_availability(enrollment, lesson, completed_ids=completed, on=today)
    locked = availability.state != "available"
    lock_label = "Acesso bloqueado"
    if availability.state == "scheduled":
        lock_label = availability.release_date.strftime("Libera em %d/%m") if availability.release_date else "Liberação agendada"
    started = bool(record and (record.started_at or record.max_position_seconds or record.last_position_seconds
                               or record.watched_seconds or record.is_completed or record.last_heartbeat_at))
    done = lesson.pk in completed
    duration = lesson.duration_seconds
    pos = max(record.max_position_seconds, record.last_position_seconds) if record else 0
    pct = 100 if done else min(100, round(100 * pos / duration)) if duration else 0
    title = lesson_title(lesson.title)
    dur = duration_label(duration)
    remaining = duration_label(duration - pos)
    stamp = (record.last_heartbeat_at or record.started_at) if record else None
    url = reverse("lesson_detail", args=[course.slug, lesson.pk])
    return {
        "id": lesson.pk, "lesson": lesson, "url": url, "title": title, "n": number, "module_index": index,
        "module_n": index + 1, "kicker": f"M{index + 1} · Aula {number}",
        "aria": f"{title}, {course.title}, módulo {index + 1}" + (f", {lock_label}" if locked else ""),
        "dur_label": dur, "duration_seconds": duration, "left_label": f"restam {remaining}",
        "meta": f"restam {remaining}" if started and not done else dur,
        "hue": HUES[index % len(HUES)], "cover_url": cover_url(lesson.cover, lesson.module.cover, course.cover_image),
        "pct": pct, "is_done": done, "is_locked": locked, "lock_label": lock_label,
        "is_new": bool(not started and lesson.published_at and
                       today - timedelta(days=14) <= timezone.localdate(lesson.published_at) <= today),
        "saved": saved, "save_url": "" if locked else reverse("lesson_reaction", args=[lesson.pk, "saved"]),
        "started": started, "last_activity": stamp, "desc": "" if locked else lesson.description,
        "is_current": False,
    }


def course_contexts(enrollments, detail_slug=None, module_index=None):
    """Load one student's curricula together, keeping query count independent of lesson count."""
    enrollments = list(enrollments)
    if not enrollments:
        return []
    student_id = enrollments[0].student_id
    course_ids = [e.course_id for e in enrollments]
    lessons = Lesson.objects.filter(status="published").order_by("order", "pk")
    modules = (Module.objects.filter(course_id__in=course_ids, status="published")
               .select_related("course").order_by("course_id", "order", "pk")
               .prefetch_related(Prefetch("lessons", queryset=lessons, to_attr="published_lessons")))
    groups = defaultdict(list)
    for module in modules:
        groups[module.course_id].append(module)
    records = {p.lesson_id: p for p in Progress.objects.filter(student_id=student_id, lesson__module__course_id__in=course_ids)}
    completed = {pk for pk, p in records.items() if p.is_completed}
    saved = set(SavedLesson.objects.filter(student_id=student_id, lesson__module__course_id__in=course_ids)
                .values_list("lesson_id", flat=True))
    finals = set(Quiz.objects.filter(course_id__in=course_ids, kind="final", is_active=True, questions__is_active=True)
                 .values_list("course_id", flat=True))
    today = timezone.localdate()
    contexts = []
    for enrollment in enrollments:
        course = enrollment.course
        decision = access_decision(enrollment, on=today)
        modules = []
        cards = []
        for index, module in enumerate(groups[course.pk]):
            items = [_lesson_card(enrollment, lesson, index, n, records.get(lesson.pk), lesson.pk in saved, completed, today)
                     for n, lesson in enumerate(module.published_lessons, 1)]
            done = sum(c["is_done"] for c in items)
            modules.append({"id": module.pk, "index": index, "n": index + 1, "title": module.title,
                            "cover_url": cover_url(module.cover, course.cover_image), "hue": HUES[index % len(HUES)],
                            "lessons": items, "done_count": done, "total_count": len(items),
                            "pct": round(100 * done / len(items)) if items else 0})
            cards.extend(items)
        available = [c for c in cards if not c["is_locked"]]
        resume = next((c for c in available if c["id"] == enrollment.last_lesson_id), None)
        if resume is None:
            resume = next((c for c in available if not c["is_done"]), available[0] if available else None)
        started = any(c["started"] for c in cards) or bool(resume and resume["id"] == enrollment.last_lesson_id)
        if resume:
            resume["is_current"] = True
        done = sum(c["is_done"] for c in cards)
        pct = round(100 * done / len(cards)) if cards else 0
        duration = duration_label(sum(c["duration_seconds"] for c in cards))
        meta = f"{len(modules)} módulos · {len(cards)} aulas · {duration}"
        base = {"course": course, "cover_url": cover_url(course.cover_image), "hue": HUES[0],
                "eyebrow": f"Curso · {course.category.name}" if course.category else "Curso",
                "meta": meta, "pct": pct, "badge": "Certificado", "done": done, "total": len(cards),
                "duration_label": duration, "resume_url": resume["url"] if resume else "",
                "resume_label": "Continuar" if started else "Começar"}
        selected = resume["module_index"] if resume else 0
        if detail_slug == course.slug and str(module_index).isascii() and str(module_index).isdigit() and len(str(module_index)) <= 6:
            requested = int(module_index)
            if requested < len(modules):
                selected = requested
        access_until = plan_status(enrollment, on=today).get("access_last_day") if enrollment.access_policy == "periods" else None
        sheet = dict(base, access_until=access_until, module_index=selected, modules=modules, open=detail_slug == course.slug, facts=[
            {"label": "Carga horária", "value": f"{course.workload_hours} h" if course.workload_hours else duration},
            {"label": "Formato", "value": "Online"},
            {"label": "Certificado", "value": "Concluir as aulas" + (" e atingir 70% na avaliação final" if course.pk in finals else "")},
        ])
        course_card = dict(base, access_blocked=not decision.allowed,
                           access_message="Plano encerrado" if decision.state == "expired" else "Acesso aguardando liberação")
        hero = dict(base, meta=f"{meta} · {pct}% concluído", subtitle=next(iter(course.target_audience.splitlines()), ""),
                    synopsis=course.description, resume=resume if started else None,
                    save_url=resume["save_url"] if resume else "", saved=bool(resume and resume["saved"]))
        contexts.append({"cards": cards, "modules": modules, "sheet": sheet if decision.allowed else None,
                         "hero": hero, "course_card": course_card})
    return contexts


def course_context(enrollment, detail_slug=None, module_index=None):
    return course_contexts([enrollment], detail_slug, module_index)[0]


def home_context(request, enrollments, active):
    contexts = course_contexts(enrollments, request.GET.get("detalhe"), request.GET.get("modulo"))
    current = next(ctx for ctx in contexts if ctx["hero"]["course"].pk == active.course_id)
    course = active.course
    interrupted = [c for ctx in contexts for c in ctx["cards"] if c["started"] and not c["is_done"] and not c["is_locked"]]
    interrupted.sort(key=lambda c: (c["last_activity"] is not None, c["last_activity"], c["id"]), reverse=True)
    rail_modules = []
    for m in current["modules"]:
        url = "?" + urlencode({"detalhe": course.slug, "modulo": m["index"]})
        rail_modules.append(dict(m, kicker=f"Módulo {m['n']}", meta=f"{m['done_count']} de {m['total_count']} aulas",
                                 sheet_slug=course.slug, sheet_module=m["index"], url=url,
                                 aria=f"Ver módulo {m['n']}, {m['title']}"))
    rails = [
        {"title": "Continue assistindo", "kind": "wide", "items": interrupted[:12]},
        {"title": f"Seus próximos passos em {course.title}", "kind": "rank",
         "items": [c for c in current["cards"] if not c["is_done"]][:5]},
        {"title": f"Módulos de {course.title}", "kind": "wide", "items": rail_modules},
    ]
    other = next((ctx for ctx in contexts if ctx is not current), None)
    if other:
        rails.append({"title": f"Também no seu acesso: {other['hero']['course'].title}", "kind": "wide",
                      "items": [c for c in other["cards"] if not c["is_done"]][:12]})
    live = (LiveEvent.objects.filter(Q(course=course) | Q(course__isnull=True), is_active=True, starts_at__gt=timezone.now())
            .order_by("starts_at", "pk").first())
    return {"is_demo": is_demo_student(request.user), "hero": current["hero"], "rails": rails, "sheets": [ctx["sheet"] for ctx in contexts],
            "switcher": [dict(slug=ctx["hero"]["course"].slug, title=ctx["hero"]["course"].title,
                              cover_url=ctx["hero"]["cover_url"], hue=ctx["hero"]["hue"]) for ctx in contexts],
            "live": live, "live_reminded": bool(live and LiveReminder.objects.filter(event=live, student_id=active.student_id).exists()),
            "nav_current": "inicio"}

def detail_url(course):
    return reverse("dashboard") + "?" + urlencode({"detalhe": course.slug})
