from django.core.management.base import BaseCommand, CommandError

from blogs import review
from blogs.models import Blog, BlogJob, ImageAsset
from blogs.pipeline.stages import images as image_tools


class Command(BaseCommand):
    help = "Show the fact-check report for a job, and approve or reject its blog."

    def add_arguments(self, parser):
        parser.add_argument("job_id", type=int)
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--approve", action="store_true", help="Approve the blog and its pictures.")
        group.add_argument("--reject", action="store_true", help="Send the blog back to draft.")
        parser.add_argument("--drop-image", type=int, action="append", default=[], metavar="ID",
                            help="Remove a picture (its ID is shown in the list). Can be repeated.")

    def handle(self, *args, **options):
        try:
            job = BlogJob.objects.get(pk=options["job_id"])
        except BlogJob.DoesNotExist:
            raise CommandError("Job not found.")
        blog = Blog.objects.filter(job=job).first()
        stage = job.stages.filter(stage_name="fact_check", status="done").first()
        if not blog or not stage:
            raise CommandError("This job has no checked blog yet. Run the job first.")

        r = stage.output
        out = self.stdout.write
        out(f"Job {job.pk}: {job.topic}")
        out(f"Blog: {blog.title}  [{blog.status}]")
        out(f"Verdict: {r['verdict']} | overlap with sources: {r['plagiarism_percent']}% "
            f"(checked against {r['sources_checked']} pages we read) | issues: {r['issues_total']}")

        for c in r["claim_issues"]:
            out(f"  [claim] {c['section']}: claim {c['claim_id']} {c['problem']}")
        for s in r["sections"]:
            if not (s["flagged_sentences"] or s["overlapping_paragraphs"]):
                continue
            out(f"\n== {s['heading']}")
            for f in s["flagged_sentences"]:
                bits = []
                if f["numbers"]:
                    bits.append("numbers not in claims: " + ", ".join(f["numbers"]))
                if f["names"]:
                    bits.append("names not in claims: " + ", ".join(f["names"]))
                out(f"  - {f['sentence']}\n      ({'; '.join(bits)})")
            for p in s["overlapping_paragraphs"]:
                out(f"  - {p['overlap_percent']}% copied from a source: {p['paragraph']}")

        st = r.get("style", {})
        if st.get("banned_words") or st.get("repeated_phrases"):
            out("\nStyle (repetition):")
            for w, n in st.get("banned_words", {}).items():
                out(f"  - '{w}' used {n} times")
            for p in st.get("repeated_phrases", []):
                out(f"  - '{p['phrase']}' repeated {p['count']} times")

        images = list(ImageAsset.objects.filter(job=job).order_by("id"))
        if images:
            out("\nPictures (AI-generated, they are approved together with the blog):")
            for img in images:
                out(f"  [{img.pk}] {img.caption[:80]}" + ("  (approved)" if img.approved else ""))
            out("  See and regenerate them in the browser: http://127.0.0.1:8000/  (open this blog from Saved blogs)")
            out("  Remove one here with: --drop-image ID")

        out("\nNote: this checks only the pages the tool read, not the whole web, and it is not a substitute for reading the blog.")

        if options["drop_image"]:
            n = sum(1 for pk in options["drop_image"] if image_tools.remove_asset(job, pk))
            out(f"Removed {n} picture(s).")

        try:
            if options["approve"]:
                review.apply_action(job, blog, {"action": "approve"})
                out(f"Approved. Next: py manage.py publish_job {job.pk}")
            elif options["reject"]:
                review.apply_action(job, blog, {"action": "send_back"})
                out("Sent back to draft.")
        except review.ReviewError as e:
            raise CommandError(str(e))
