import logging
import threading

from django.db import connection

from blogs.models import Blog, BlogJob, StageOutput

from .export import export_blog
from .stages import STAGES

logger = logging.getLogger(__name__)


def _claim_job(job_id):
    """Atomically move a job to running. False if it is already running or done."""
    updated = BlogJob.objects.filter(
        pk=job_id,
        status__in=[BlogJob.Status.PENDING, BlogJob.Status.FAILED],
    ).update(status=BlogJob.Status.RUNNING, error="")
    return updated == 1


def run_pipeline(job_id):
    if not _claim_job(job_id):
        logger.warning("Job %s is not pending/failed; not started.", job_id)
        return

    job = BlogJob.objects.get(pk=job_id)
    ctx = {}
    try:
        for name, label, func in STAGES:
            stage, _ = StageOutput.objects.get_or_create(job=job, stage_name=name)
            if stage.status == StageOutput.Status.DONE:
                logger.info("Job %s: skipping done stage '%s'", job.pk, name)
                ctx[name] = stage.output
                continue

            logger.info("Job %s: running stage '%s'", job.pk, name)
            job.current_stage = name
            job.save(update_fields=["current_stage", "updated_at"])
            try:
                output = func(job, ctx)
            except Exception as e:
                stage.status = StageOutput.Status.FAILED
                stage.error = str(e)[:1000]
                stage.save(update_fields=["status", "error", "updated_at"])
                raise

            stage.output = output
            stage.status = StageOutput.Status.DONE
            stage.error = ""
            stage.save(update_fields=["output", "status", "error", "updated_at"])
            ctx[name] = output
    except (Exception, KeyboardInterrupt) as e:
        logger.exception("Job %s failed", job.pk)
        job.status = BlogJob.Status.FAILED
        job.error = str(e)[:500]
        job.save(update_fields=["status", "error", "updated_at"])
        return

    job.status = BlogJob.Status.DONE
    job.current_stage = ""
    job.save(update_fields=["status", "current_stage", "updated_at"])

    blog = Blog.objects.filter(job=job).first()
    if blog:
        try:
            export_blog(blog)
        except OSError:
            logger.exception("Job %s: could not save the blog file", job.pk)


def start_job(job_id):
    """Run the pipeline in a background thread (used by the web view later)."""
    def target():
        try:
            run_pipeline(job_id)
        finally:
            connection.close()  # har thread apna DB connection khud band kare

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread