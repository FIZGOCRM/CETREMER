from unicodedata import normalize

from django import forms
from django.contrib.auth.forms import PasswordResetForm
from django.core.exceptions import ValidationError

from .models import EmailLog, User
from .notifications import PURCHASE_CONFIRMATION_KIND


class PortalPasswordResetForm(PasswordResetForm):
    def __init__(self, *args, portal=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.portal = portal

    def get_users(self, email):
        from core.portal_routing import allows_user

        for user in super().get_users(email):
            if allows_user(self.portal, user):
                yield user

        # A buyer can recover an expired first-access link before setting a password.
        buyers = User.objects.filter(is_active=True, role=User.Role.STUDENT, email__iexact=email,
                                     email_logs__kind=PURCHASE_CONFIRMATION_KIND).distinct()
        for user in buyers:
            if (not user.has_usable_password() and allows_user(self.portal, user)
                and normalize("NFKC", email).casefold() == normalize("NFKC", user.email).casefold()):
                yield user

class AccountForm(forms.Form):
    email=forms.EmailField(label='E-mail')
    username=forms.CharField(required=False,max_length=150)
    avatar=forms.ImageField(required=False,label='Foto')
