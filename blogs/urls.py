from django.urls import path

from . import views

urlpatterns = [
    path("", views.index, name="index"),
    path("api/generate", views.start, name="start"),
    path("api/status/<int:job_id>", views.status, name="status"),
    path("api/blogs", views.blogs, name="blogs"),
    path("api/blogs/<int:job_id>", views.blog_detail, name="blog_detail"),
    path("api/blogs/<int:job_id>/action", views.blog_action, name="blog_action"),
    path("api/blogs/<int:job_id>/image/<int:slot>", views.image_file, name="image_file"),
    path("api/blogs/<int:job_id>/package.zip", views.package, name="package"),
]
