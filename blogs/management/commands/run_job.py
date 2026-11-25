from django.core.management.base import BaseCommand, CommandError

from blogs.models import Blog, BlogJob
from blogs.pipeline import languages
from blogs.pipeline.export import filename_for
from blogs.pipeline.runner import run_pipeline


class Command(BaseCommand):
    help = "Run the blog pipeline for a job, synchronously (for development)."

    def add_arguments(self, parser):
        parser.add_argument("job_id", nargs="?", type=int, help="Existing job to run or resume.")
        parser.add_argument("--topic", help="Create a new job for this topic and run it.")
        parser.add_argument("--length", choices=["short", "long"], default="short")
        parser.add_argument("--language", default="en", help="Language code of the blog and video: en, hi, mr, gu ... (see LANGUAGES in settings).")

    def handle(self, *args, **options):
        out = self.stdout.write
        if options["job_id"] is not None:
            try:
                job = BlogJob.objects.get(pk=options["job_id"])
            except BlogJob.DoesNotExist:
                raise CommandError("Job not found.")
        elif options["topic"]:
            job = BlogJob.objects.create(topic=options["topic"].strip(), length=options["length"],
                                         language=languages.clean(options["language"]))
        else:
            raise CommandError("Give a job_id or --topic.")

        out(f"Running job {job.pk}: {job.topic}")
        run_pipeline(job.pk)  # skips stages that are already done, so it also resumes failed jobs
        job.refresh_from_db()

        out(f"Job status: {job.status}")
        if job.error:
            out(f"Error: {job.error}")
        for s in job.stages.order_by("id"):
            out(f"  {s.stage_name}: {s.status}" + (f" ({s.error[:100]})" if s.error else ""))

        blog = Blog.objects.filter(job=job).first()
        if job.status == BlogJob.Status.DONE and blog:
            out(f"Blog [{blog.status}] saved: outputs/{filename_for(blog)}")
            out(f"Next: python manage.py review_job {job.pk}")