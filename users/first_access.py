import secrets
from datetime import timedelta

from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone

from users.models import FirstAccessCode


def issue_code(user, *, replace_existing=True):
    """Return the new code for delivery, leaving existing codes intact if requested."""
    code = f'{secrets.randbelow(10**10):010d}'
    defaults = {
        'code_hash': make_password(code),
        'expires_at': timezone.now() + timedelta(days=7),
        'failed_attempts': 0,
    }
    if replace_existing:
        FirstAccessCode.objects.update_or_create(user=user, defaults=defaults)
        return code
    _, created = FirstAccessCode.objects.get_or_create(user=user, defaults=defaults)
    return code if created else None


def verify_code(credential, code):
    if credential.expires_at <= timezone.now() or credential.failed_attempts >= 5:
        return False
    if not check_password(code, credential.code_hash):
        credential.failed_attempts += 1
        credential.save(update_fields=['failed_attempts'])
        return False
    return True
