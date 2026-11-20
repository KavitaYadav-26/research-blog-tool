from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from blogs import review
from blogs.models import Blog, BlogJob


class Command(BaseCommand):
    help = "Build the publish package (web page, SEO file, image credits) for an APPROVED blog."

    def add_arguments(self, parser):
        parser.add_argument("job_id", type=int)
        parser.add_argument("--site-url", default=None, help="Where the page will live, e.g. https://example.com/blog (default: SITE_URL in .env)")
        parser.add_argument("--author", default=None, help="Author name for the page's structured data (default: AUTHOR_NAME in .env)")

    def handle(self, *args, **options):
        try:
            job = BlogJob.objects.get(pk=options["job_id"])
        except BlogJob.DoesNotExist:
            raise CommandError("Job not found.")
        blog = Blog.objects.filter(job=job).first()
        if not blog:
            raise CommandError("This job has no blog yet.")
        # Same rules as the Publish button on the page. The two options only last for this command.
        if options["site_url"] is not None:
            settings.SITE_URL = options["site_url"].rstrip("/")
        if options["author"] is not None:
            settings.AUTHOR_NAME = options["author"]
        try:
            message = review.apply_action(job, blog, {"action": "publish"})
        except review.ReviewError as e:
            raise CommandError(f"{e} (approve first: py manage.py review_job {job.pk} --approve)")
        self.stdout.write(message)
        self.stdout.write(f"Files are in: published/{blog.slug}/")
