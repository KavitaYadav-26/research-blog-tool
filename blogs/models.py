from django.db import models


class BlogJob(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    topic = models.CharField(max_length=200)
    length = models.CharField(max_length=10, default="short")
    language = models.CharField(max_length=40, default="en")  # a language code ("hi") or any language name the client typed
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    current_stage = models.CharField(max_length=50, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.topic} [{self.status}]"


class StageOutput(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    job = models.ForeignKey(BlogJob, on_delete=models.CASCADE, related_name="stages")
    stage_name = models.CharField(max_length=50)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    output = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["job", "stage_name"], name="unique_stage_per_job"),
        ]

    def __str__(self):
        return f"{self.job_id}:{self.stage_name} [{self.status}]"


class Source(models.Model):
    job = models.ForeignKey(BlogJob, on_delete=models.CASCADE, related_name="sources")
    url = models.URLField(max_length=1000)
    title = models.CharField(max_length=300, blank=True)
    domain = models.CharField(max_length=200, blank=True)
    published_date = models.DateField(null=True, blank=True)
    credibility_score = models.PositiveSmallIntegerField(default=0)  # 0 to 100
    content = models.TextField(blank=True)  # fetched page text, plagiarism check ke liye

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["job", "url"], name="unique_source_per_job"),
        ]

    def __str__(self):
        return self.domain or self.url


class Claim(models.Model):
    job = models.ForeignKey(BlogJob, on_delete=models.CASCADE, related_name="claims")
    item = models.CharField(max_length=200, blank=True, default="", db_index=True)
    kind = models.CharField(max_length=30, blank=True, default="")  # jaise "origin_date"
    aspect = models.CharField(max_length=50, blank=True, default="", db_index=True)
    text = models.TextField()
    event_date = models.CharField(max_length=50, blank=True)  # "5th century CE", "circa 1600"
    year_from = models.IntegerField(null=True, blank=True)  # BCE ke liye negative
    year_to = models.IntegerField(null=True, blank=True)
    sources = models.ManyToManyField(Source, related_name="claims", blank=True)
    verified = models.BooleanField(default=False)
    conflict_flag = models.BooleanField(default=False)
    note = models.TextField(blank=True)

    def __str__(self):
        return self.text[:80]

class ImageAsset(models.Model):
    job = models.ForeignKey(BlogJob, on_delete=models.CASCADE, related_name="images")
    image_url = models.URLField(max_length=1000)
    source_page = models.URLField(max_length=1000)
    author = models.CharField(max_length=200, blank=True)
    license = models.CharField(max_length=100, blank=True)
    caption = models.CharField(max_length=300, blank=True)
    approved = models.BooleanField(default=False)

    def __str__(self):
        return self.caption or self.image_url


class Blog(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        REVIEW = "review", "In review"
        APPROVED = "approved", "Approved"
        PUBLISHED = "published", "Published"

    job = models.OneToOneField(BlogJob, on_delete=models.CASCADE, related_name="blog")
    title = models.CharField(max_length=200, blank=True)
    slug = models.SlugField(max_length=200, blank=True)
    meta_description = models.CharField(max_length=300, blank=True)
    content = models.TextField(blank=True)  # markdown
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    plagiarism_score = models.FloatField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)  # set the first time the package is published
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title or f"Blog for job {self.job_id}"


class Video(models.Model):
    """Phase 2: the video made from a published blog. One per blog job."""

    class Status(models.TextChoices):
        GENERATING = "generating", "Writing the script"
        FAILED = "failed", "Failed"
        SCRIPT_REVIEW = "script_review", "Script in review"
        SCRIPT_APPROVED = "script_approved", "Script approved"
        VOICING = "voicing", "Making the voice"
        BUILDING = "building", "Building the video"
        VIDEO_READY = "video_ready", "Video ready"

    job = models.OneToOneField(BlogJob, on_delete=models.CASCADE, related_name="video")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.GENERATING)
    error = models.TextField(blank=True)
    script = models.JSONField(default=dict, blank=True)  # {"scenes": [...]}
    render = models.JSONField(default=dict, blank=True)  # the built video: {"file", "seconds", "bytes"} or {"progress"}
    voice_gender = models.CharField(max_length=10, choices=[("female", "Female"), ("male", "Male")], default="female")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Video for job {self.job_id} [{self.status}]"


class VideoEvent(models.Model):
    """Audit log of the video (the video's counterpart of StageOutput): one row for each thing that happened."""

    class Level(models.TextChoices):
        INFO = "info", "Info"
        OK = "ok", "Done"
        WARN = "warn", "Warning"
        ERROR = "error", "Error"

    job = models.ForeignKey(BlogJob, on_delete=models.CASCADE, related_name="video_events")
    stage = models.CharField(max_length=30)  # script, claim, approve, voice, assembly, qa, final, publish, settings, system
    level = models.CharField(max_length=10, choices=Level.choices, default=Level.INFO)
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"[{self.level}] {self.stage}: {self.message[:60]}"