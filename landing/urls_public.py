from django.urls import include, path

from . import views

app_name = "landing"
public_patterns = [
    path("", views.public_page, name="home"),
    path("robots.txt", views.robots, name="robots"),
    path("lp-media/v/<str:name>", views.published_media, name="public_video"),
    path("lp-media/<str:name>", views.published_media, name="public_media"),
]
urlpatterns = [path("", include((public_patterns, app_name)))]
