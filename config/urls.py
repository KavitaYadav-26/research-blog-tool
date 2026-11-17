from django.urls import include, path

urlpatterns = [path("", include("blogs.urls"))]
