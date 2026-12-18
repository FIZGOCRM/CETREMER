from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.db import transaction
from django.urls import reverse

from courses.access import has_course_access
from users.models import FirstAccessCode, User
from users.views import PasswordResetConfirmView
from .models import HostedCheckout


def activation_token(checkout_id):
    generator = PasswordResetTokenGenerator()
    generator.key_salt = f"sales.mentorship_activation.{checkout_id}"
    return generator


class MentorshipActivationView(PasswordResetConfirmView):
    template_name = "sales/mentorship_activation.html"
    post_reset_login = True
    post_reset_login_backend = "users.backends.EmailBackend"

    @transaction.atomic
    def dispatch(self, request, *args, **kwargs):
        self.token_generator = activation_token(kwargs["checkout_id"])
        return super().dispatch(request, *args, **kwargs)

    def get_user(self, uidb64):
        user = super().get_user(uidb64)
        if user is None:
            return None
        if self.request.method == "POST":
            user = User.objects.select_for_update().get(pk=user.pk)
        if not user.is_active or user.role != User.Role.STUDENT or user.has_usable_password():
            return None
        self.purchase = HostedCheckout.objects.select_related("course").filter(
            pk=self.kwargs["checkout_id"], buyer=user, email__iexact=user.email,
            mentorship_term_months__gt=0, confirmed_at__isnull=False,
            status__in=[HostedCheckout.Status.PENDING, HostedCheckout.Status.PAID],
        ).first()
        if self.purchase and has_course_access(user.student_profile, self.purchase.course):
            return user
        return None

    def get_context_data(self, **kwargs):
        return super().get_context_data(account=self.user, **kwargs)

    def form_valid(self, form):
        FirstAccessCode.objects.filter(user=self.user).delete()
        response = super().form_valid(form)
        from .operations_email import first_access_completed
        first_access_completed(self.purchase)
        self.request.session["welcome_course_slug"] = self.purchase.course.slug
        return response

    def get_success_url(self):
        return reverse("dashboard")
