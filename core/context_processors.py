from users.models import SiteSettings


def header_notifications(user):
    from courses.access import access_decision
    from courses.models import Enrollment

    notices = list(user.notifications.all()[:6])
    references = {}
    for notice in notices:
        if notice.kind in {"expiry", "module_release", "new_lesson", "new_ebook"}:
            enrollment_id = notice.reference.partition(":")[0]
            if enrollment_id.isdecimal() and len(enrollment_id) <= 18:
                references[notice.pk] = int(enrollment_id)
    enrollments = Enrollment.objects.filter(
        pk__in=references.values(), student__user=user, course__is_published=True,
    ).select_related("course").prefetch_related("access_periods")
    covers = {row.pk: row.course.cover_image.url for row in enrollments
              if row.course.cover_image and access_decision(row).allowed}
    for notice in notices:
        notice.image_url = covers.get(references.get(notice.pk))
    return notices


def site(request):
    count=request.user.notifications.filter(read_at__isnull=True).count() if request.user.is_authenticated else 0
    context={'site': SiteSettings.load(), 'unread_notification_count':count}
    if request.user.is_authenticated and request.user.role == 'STUDENT':
        context['header_notifications'] = lambda: header_notifications(request.user)
        context['unread_count'] = count
    if request.user.is_authenticated and request.user.role in ('ADMIN','CREATOR') and request.path.startswith('/painel/'):
        from painel.selectors import panel_counts
        from painel.navigation import panel_navigation
        context['panel_counts']=panel_counts()
        if request.resolver_match:
            context.update(panel_navigation(request, context['panel_counts']))
    return context
