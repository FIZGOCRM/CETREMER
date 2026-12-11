from django.conf import settings
from django.db import models


class LandingRevision(models.Model):
    content = models.JSONField()
    source = models.JSONField()
    media_names = models.JSONField(default=dict)
    note = models.CharField(max_length=250, blank=True)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-pk",)


class LandingSite(models.Model):
    draft = models.JSONField(default=dict)
    generation = models.PositiveIntegerField(default=0)
    published_generation = models.PositiveIntegerField(null=True, blank=True)
    published_revision = models.ForeignKey(LandingRevision, null=True, blank=True, on_delete=models.PROTECT)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        permissions = [
            ("change_landing", "Pode editar a landing page"),
            ("publish_landing", "Pode publicar a landing page"),
        ]
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="single_landing_site")]


class LandingMedia(models.Model):
    class Kind(models.TextChoices):
        IMAGE = "image", "Imagem"
        VIDEO = "video", "Vídeo"
        CAPTIONS = "captions", "Legendas"

    label = models.CharField(max_length=120, blank=True)
    alt = models.CharField(max_length=160, blank=True)
    caption = models.CharField(max_length=160, blank=True)
    decorative = models.BooleanField(default=False)
    focal_x = models.PositiveSmallIntegerField(default=50)
    focal_y = models.PositiveSmallIntegerField(default=50)
    file = models.FileField(upload_to="landing/draft/", max_length=255)
    digest = models.CharField(max_length=64)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    size = models.PositiveBigIntegerField()
    removed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-pk",)
