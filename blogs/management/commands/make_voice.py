from django.core.management.base import BaseCommand, CommandError

from blogs.models import BlogJob, Video
from blogs.video import voice


class Command(BaseCommand):
    help = "Record the voice for every scene of an approved video script (free Edge voices)."

    def add_arguments(self, parser):
        parser.add_argument("job_id", type=int)
        parser.add_argument("--gender", choices=["female", "male"], help="Voice to use (saved on the video, like the page's Female/Male choice).")
        parser.add_argument("--force", action="store_true", help="Record every scene again.")
        parser.add_argument("--allow-unapproved", action="store_true", help="Also work on a script that is not approved yet (for testing).")

    def handle(self, *args, **options):
        try:
            job = BlogJob.objects.get(pk=options["job_id"])
        except BlogJob.DoesNotExist:
            raise CommandError("Job not found.")
        out = self.stdout.write
        if options["gender"]:
            Video.objects.filter(job=job).update(voice_gender=options["gender"])
        gender = voice.gender_of(job)
        out(f"Job {job.pk}: {job.topic}")
        out(f"Voice: {gender} = {voice.voice_name(gender, job.language)} ({job.language}, rate {voice.RATE})")
        try:
            report = voice.make_voice(job, force=options["force"], allow_unapproved=options["allow_unapproved"],
                                      progress=out)
        except voice.VoiceError as e:
            raise CommandError(str(e))
        total = sum(r["seconds"] for r in report)
        out("")
        for r in report:
            out(f"  scene {r['n']:>2}  {r['seconds']:>5.1f} s  {r['state']:<12} {r['heading']}")
        out(f"\nTotal: {total:.0f} seconds ({total / 60:.1f} minutes)")
        out(f"Listen to the files in: {voice.voice_dir(job)}")