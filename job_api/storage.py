from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible


@deconstructible
class PrivateResumeStorage(FileSystemStorage):
    """Store resumes outside MEDIA_ROOT so they are served only by an auth view."""

    def __init__(self):
        super().__init__(location=settings.BASE_DIR / "private_uploads", base_url=None)


private_resume_storage = PrivateResumeStorage()
