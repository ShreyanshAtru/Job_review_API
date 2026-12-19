from django.conf import settings
from django.db import models
from phonenumber_field.modelfields import PhoneNumberField
from pathlib import Path
from uuid import uuid4

from .storage import PrivateResumeStorage


def profile_picture_path(instance, filename):
    suffix = Path(filename).suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".gif", ".webp"}:
        suffix = ".jpg"
    return f"profile_pictures/{instance.user_id}/{uuid4().hex}{suffix}"


def resume_file_path(instance, filename):
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    return f"resumes/{instance.user_id}/{uuid4().hex}.{suffix}"


class JobSeekerProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        related_name="job_seeker_profile",
        on_delete=models.CASCADE,
    )
    profile_picture = models.ImageField(upload_to=profile_picture_path, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Profile for {self.user.get_username()}"


class ResumeDocument(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="resume_documents",
        on_delete=models.CASCADE,
    )
    file = models.FileField(upload_to=resume_file_path, storage=PrivateResumeStorage())
    original_filename = models.CharField(max_length=255)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-uploaded_at",)

    def __str__(self):
        return f"{self.original_filename} ({self.user.get_username()})"

# Create your models here.

class Candidate(models.Model):
    AP= 'Apply'
    APL = 'APPLIED'
    ACC = 'ACCEPT'
    RJT = 'REJECT'
    first_name = models.CharField(max_length=20)
    last_name = models.CharField(max_length=20)
    email_address = models.EmailField(max_length=100)
    mobile_number = PhoneNumberField()
    image = models.ImageField(upload_to = 'profile_pic' , default='profile_pic/default.png')
    skills_set = models.TextField(max_length=50,null=True)
    professinal_expeience = models.IntegerField(default=0)
    STATUS_CHOICES = [
        (AP, 'APPLY'),
        (APL, 'APPLIED'),
        (ACC, 'ACCEPT'),
        (RJT, 'REJECT'),
    ]
    status = models.CharField(max_length=7, choices=STATUS_CHOICES,default=AP)
    document = models.FileField(upload_to='documents/',blank=True)
    assigned_reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name='assigned_candidates',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )


    def __str__(self):
        return self.first_name

