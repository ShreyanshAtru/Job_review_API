from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth import login
from django.shortcuts import redirect, render

from .auth_forms import ReviewerRegistrationForm


def register(request):
    if request.user.is_authenticated:
        return redirect("show-all-candidate")

    form = ReviewerRegistrationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        messages.success(request, "Your reviewer account is ready.")
        return redirect("show-all-candidate")

    return render(request, "registration/register.html", {"form": form})
