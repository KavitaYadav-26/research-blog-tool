from django.core.management.base import BaseCommand, CommandError

from blogs.pipeline import languages


class Command(BaseCommand):
    help = "Download Microsoft Edge's list of voices, so every language it covers can be chosen for a blog and video."

    def handle(self, *args, **options):
        try:
            n = languages.refresh_voices()
        except ImportError:
            raise CommandError("The voice package is missing. Run: pip install edge-tts")
        except Exception as e:
            raise CommandError(f"Could not download the list ({str(e)[:160]}). Check the internet.")
        names = [f"{i['name']}" for c, i in sorted(languages.table().items())]
        self.stdout.write(f"{n} voices saved. {len(names)} languages are available now:")
        self.stdout.write(", ".join(sorted(set(names))))