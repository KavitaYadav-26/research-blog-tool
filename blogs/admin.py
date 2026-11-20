from django.contrib import admin

from .models import Blog, BlogJob, Claim, ImageAsset, Source, StageOutput


@admin.register(BlogJob)
class BlogJobAdmin(admin.ModelAdmin):
    list_display = ("topic", "status", "current_stage", "created_at")
    list_filter = ("status",)


@admin.register(StageOutput)
class StageOutputAdmin(admin.ModelAdmin):
    list_display = ("job", "stage_name", "status", "updated_at")
    list_filter = ("stage_name", "status")


@admin.register(Source)
class SourceAdmin(admin.ModelAdmin):
    list_display = ("domain", "title", "credibility_score", "job")


@admin.register(Claim)
class ClaimAdmin(admin.ModelAdmin):
    list_display = ("item", "aspect", "kind", "event_date", "verified", "conflict_flag", "job")
    list_filter = ("verified", "conflict_flag", "kind")

@admin.register(ImageAsset)
class ImageAssetAdmin(admin.ModelAdmin):
    list_display = ("caption", "license", "approved", "job")
    list_filter = ("approved",)


@admin.register(Blog)
class BlogAdmin(admin.ModelAdmin):
    list_display = ("title", "status", "plagiarism_score", "updated_at")
    list_filter = ("status",)