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
    path("published/<int:job_id>/", views.published_file, name="published_page"),
    path("published/<int:job_id>/<path:rest>", views.published_file, name="published_file"),
    path("api/blogs/<int:job_id>/package.zip", views.package, name="package"),
    path("api/blogs/<int:job_id>/video", views.video, name="video"),
    path("api/blogs/<int:job_id>/video/action", views.video_action, name="video_action"),
    path("api/blogs/<int:job_id>/video/voice/<int:n>", views.video_audio, name="video_audio"),
    path("api/blogs/<int:job_id>/video/file", views.video_file, name="video_file"),
    path("api/blogs/<int:job_id>/video/presenter", views.video_presenter, name="video_presenter"),
    path("api/blogs/<int:job_id>/video/thumbnail", views.video_thumb, name="video_thumb"),
]