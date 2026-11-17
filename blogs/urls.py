from django.urls import path

from . import views

urlpatterns = [
    path("", views.index, name="index"),
    path("api/generate", views.start, name="start"),
    path("api/status/<str:job_id>", views.status, name="status"),
    path("api/blogs", views.blogs, name="blogs"),
    path("api/blogs/<str:name>", views.blog_detail, name="blog_detail"),
]
