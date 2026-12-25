from http.client import HTTPResponse

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.conf import settings
from asgiref.sync import async_to_sync
from django.http import Http404, HttpResponse, HttpResponseNotAllowed, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from .auth_forms import JobSeekerProfileForm, ResumeUploadForm
from .errors import CandidateNotFound
from .models import Candidate, JobSeekerProfile
from .serializers import CandidateSerializer, StatusSerializer
from .talent_api_client import TalentApiClient, TalentApiError
from shared.resume_status_events import ResumeStatusEventBus
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status

# Create your views here.

@login_required
@require_http_methods(["GET", "POST"])
def dashboard(request):
    profile, _ = JobSeekerProfile.objects.get_or_create(user=request.user)
    resume_form = ResumeUploadForm()
    profile_form = JobSeekerProfileForm(instance=profile, user=request.user)

    if request.method == "POST" and request.POST.get("action") == "upload_resume":
        resume_form = ResumeUploadForm(request.POST, request.FILES)
        if resume_form.is_valid():
            try:
                async_to_sync(TalentApiClient().upload_resume)(request.user, request.FILES["file"])
            except TalentApiError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, "Resume uploaded. Parsing and indexing have started in the background.")
                return redirect("dashboard")
    elif request.method == "POST" and request.POST.get("action") == "retry_resume":
        resume_id = request.POST.get("resume_id", "")
        try:
            async_to_sync(TalentApiClient().retry_resume)(request.user, resume_id)
        except TalentApiError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Resume parsing has been queued again.")
        return redirect("dashboard")
    elif request.method == "POST" and request.POST.get("action") == "update_profile_picture":
        profile_form = JobSeekerProfileForm(
            request.POST, request.FILES, instance=profile, user=request.user
        )
        if profile_form.is_valid():
            previous_picture = profile.profile_picture
            profile_form.save()
            if previous_picture and previous_picture.name != profile.profile_picture.name:
                previous_picture.delete(save=False)
            messages.success(request, "Your profile picture has been updated.")
            return redirect("dashboard")
    elif request.method == "POST":
        messages.error(request, "Choose an action and try again.")

    resume_error = None
    try:
        resumes = async_to_sync(TalentApiClient().list_resumes)(request.user)
    except TalentApiError as exc:
        resumes = []
        resume_error = str(exc)

    return render(
        request,
        "dashboard.html",
        {
            "profile": profile,
            "resume_form": resume_form,
            "profile_form": profile_form,
            "resumes": resumes,
            "resume_error": resume_error,
            "display_name": request.user.get_full_name() or request.user.username,
        },
    )


@login_required
@require_GET
async def download_resume(request, resume_id):
    try:
        api_response = await TalentApiClient().download_resume(request.user, resume_id)
    except TalentApiError as exc:
        if exc.status_code == 404:
            raise Http404("Resume not found.") from exc
        return HttpResponse("The resume service is unavailable.", status=503)

    response = HttpResponse(
        api_response.content,
        content_type=api_response.headers.get("content-type", "application/octet-stream"),
    )
    response["Content-Disposition"] = api_response.headers.get(
        "content-disposition", "attachment"
    )
    return response


@login_required
@require_GET
async def resume_statuses(request):
    try:
        resumes = await TalentApiClient().list_resumes(request.user)
    except TalentApiError:
        return JsonResponse({"error": "Resume status is temporarily unavailable."}, status=503)
    return JsonResponse(
        {
            "resumes": [
                {"id": str(resume["id"]), "status": resume["status"]}
                for resume in resumes
            ]
        }
    )


async def resume_status_events(request):
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])

    user = await request.auser()
    if not user.is_authenticated:
        return HttpResponse(status=401)

    response = StreamingHttpResponse(
        ResumeStatusEventBus(settings.REDIS_URL).stream(user.pk),
        content_type="text/event-stream",
    )
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def showall(request):
    return redirect("dashboard")


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def candidate_info(request,pk):
    aplicant = get_object_or_404(Candidate, id=pk, assigned_reviewer=request.user)
    serializer = CandidateSerializer(aplicant, many=False)
    candidate_data = serializer.data
    # return Response(serializer.data)
    return render(request, template_name='candidate_info.html', context={'candidate':candidate_data})


@login_required
def react(request):
    return redirect("dashboard")


def readfile(request):
    f = open('job_portal', 'r')
    if f.mode == 'r':
       contents =f.read()
       print (contents)
    return HTTPResponse()   

@api_view(['PATCH'])
@permission_classes([IsAuthenticated])
def accept_or_reject(request,pk):
    try:
        candidate = Candidate.objects.get(pk=pk, assigned_reviewer=request.user)
    except Candidate.DoesNotExist as exc:
        raise CandidateNotFound() from exc

    serializer = StatusSerializer(candidate, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return Response({"id": candidate.pk, "status": candidate.status}, status=status.HTTP_200_OK)
