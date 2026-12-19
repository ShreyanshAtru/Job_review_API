from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth import login
from django.shortcuts import redirect, render

from .auth_forms import JobSeekerRegistrationForm


def register(request):
    if request.user.is_authenticated:
        return redirect("dashboard")

    form = JobSeekerRegistrationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        messages.success(request, "Your personal resume workspace is ready.")
        return redirect("dashboard")

    return render(request, "registration/register.html", {"form": form})
