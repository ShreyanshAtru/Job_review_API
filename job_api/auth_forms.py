from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django import forms
from django.core.exceptions import ValidationError
from pathlib import Path
from PIL import Image, UnidentifiedImageError

from .models import JobSeekerProfile


class JobSeekerRegistrationForm(UserCreationForm):
    email = forms.EmailField(required=True)

    class Meta(UserCreationForm.Meta):
        model = get_user_model()
        fields = ("username", "email")


class JobSeekerProfileForm(forms.ModelForm):
    first_name = forms.CharField(max_length=150, required=False, label="First name")
    last_name = forms.CharField(max_length=150, required=False, label="Last name")
    email = forms.EmailField(required=False, label="Email address")

    class Meta:
        model = JobSeekerProfile
        fields = ("profile_picture",)
        widgets = {
            "profile_picture": forms.FileInput(attrs={"accept": "image/*"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user or self.instance.user
        for field_name in ("first_name", "last_name", "email"):
            self.fields[field_name].initial = getattr(self.user, field_name)

    def clean_profile_picture(self):
        picture = self.cleaned_data.get("profile_picture")
        if picture and picture.size > 3 * 1024 * 1024:
            raise ValidationError("Choose an image smaller than 3 MB.")
        if picture:
            try:
                with Image.open(picture) as image:
                    image_format = image.format
                    dimensions = image.size
                    image.verify()
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
                raise ValidationError("Upload a valid image file.") from exc
            if not dimensions:
                raise ValidationError("Upload a valid image file.")
            extensions = {"JPEG": "jpg", "PNG": "png", "GIF": "gif", "WEBP": "webp"}
            extension = extensions.get(image_format)
            if extension is None:
                raise ValidationError("Upload a JPEG, PNG, GIF, or WebP image.")
            picture.name = f"{Path(picture.name).stem}.{extension}"
            picture.seek(0)
        return picture

    def save(self, commit=True):
        profile = super().save(commit=commit)
        self.user.first_name = self.cleaned_data["first_name"].strip()
        self.user.last_name = self.cleaned_data["last_name"].strip()
        self.user.email = self.cleaned_data["email"].strip()
        if commit:
            self.user.save(update_fields=("first_name", "last_name", "email"))
        return profile


class ResumeUploadForm(forms.Form):
    file = forms.FileField()

    def clean_file(self):
        uploaded_file = self.cleaned_data.get("file")
        if not uploaded_file:
            return uploaded_file
        filename = uploaded_file.name.lower()
        if not filename.endswith((".pdf", ".docx")):
            raise ValidationError("Upload your resume as a PDF or DOCX file.")
        if uploaded_file.size > 10 * 1024 * 1024:
            raise ValidationError("Choose a resume smaller than 10 MB.")
        signature = uploaded_file.read(4)
        uploaded_file.seek(0)
        if filename.endswith(".pdf") and not signature.startswith(b"%PDF"):
            raise ValidationError("This file does not look like a valid PDF.")
        if filename.endswith(".docx") and signature != b"PK\x03\x04":
            raise ValidationError("This file does not look like a valid DOCX document.")
        return uploaded_file
