from http.client import HTTPResponse
import logging
import time
from urllib.parse import urlsplit

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.conf import settings
from django.core import signing
from asgiref.sync import async_to_sync
from django.http import Http404, HttpResponse, HttpResponseNotAllowed, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from .auth_forms import JobSeekerProfileForm, ResumeUploadForm
from .errors import CandidateNotFound
from .models import Candidate, JobSeekerProfile
from .serializers import CandidateSerializer, StatusSerializer
from .talent_api_client import TalentApiClient, TalentApiError
from .comparison import build_comparison_review
from .job_description import JobDescriptionError, extract_job_description
from .tailored_resume import build_tailored_resume_data, build_tailored_resume_docx
from shared.eval_metrics import evaluate_match, evaluate_profile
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


REVIEW_TOKEN_SALT = "job_api.tailor_review_skills"
REVIEW_TOKEN_MAX_AGE = 60 * 60 * 24
logger = logging.getLogger(__name__)


def _build_review_token(user_id: int, resume_id: str, review_skills: list[str]) -> str:
    cleaned = []
    seen = set()
    for skill in review_skills:
        if not isinstance(skill, str):
            continue
        value = " ".join(skill.split())[:80]
        key = value.casefold()
        if value and key not in seen:
            cleaned.append(value)
            seen.add(key)
    return signing.dumps(
        {"user_id": user_id, "resume_id": resume_id, "review_skills": cleaned},
        salt=REVIEW_TOKEN_SALT,
    )


def _read_review_skills(token: str, user_id: int, resume_id: str) -> dict[str, str] | None:
    if not token:
        return None
    try:
        payload = signing.loads(token, salt=REVIEW_TOKEN_SALT, max_age=REVIEW_TOKEN_MAX_AGE)
    except signing.BadSignature:
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("user_id") != user_id
        or payload.get("resume_id") != resume_id
        or not isinstance(payload.get("review_skills"), list)
    ):
        return None
    allowed = {}
    for skill in payload["review_skills"]:
        if isinstance(skill, str):
            value = " ".join(skill.split())[:80]
            if value:
                allowed[value.casefold()] = value
    return allowed


async def resume_profile_review(request, resume_id):
    user = await request.auser()
    request.user = user
    if not user.is_authenticated:
        from django.contrib.auth.views import redirect_to_login

        return redirect_to_login(request.get_full_path())

    client = TalentApiClient()
    context = {
        "resume": None,
        "profile": None,
        "profile_meta": None,
        "profile_eval": None,
        "reparse_message": None,
        "error": None,
    }
    try:
        if request.method == "POST" and request.POST.get("action") == "reparse":
            await client.retry_resume(user, str(resume_id))
            logger.info("Resume re-parse requested | user_id=%s resume_id=%s", user.pk, resume_id)
            return redirect("dashboard")
        resumes = await client.list_resumes(user)
        resume = next((item for item in resumes if str(item.get("id")) == str(resume_id)), None)
        if resume is None:
            context["error"] = "Resume not found."
            return render(request, "resume_profile_review.html", context, status=404)
        context["resume"] = resume
        if resume.get("status") != "ready":
            context["error"] = "This resume has not finished parsing yet."
            return render(request, "resume_profile_review.html", context)
        profile_response = await client.get_resume_profile(user, str(resume_id))
        context["profile"] = profile_response.get("profile", {})
        context["contact"] = profile_response.get("contact")
        context["profile_meta"] = {
            "version": profile_response.get("version"),
            "schema_version": profile_response.get("schema_version"),
            "parser_version": profile_response.get("parser_version"),
        }
        profile = context["profile"]
        profile_eval = evaluate_profile(profile)
        context["profile_eval"] = profile_eval
        logger.info(
            "Profile review loaded | user_id=%s resume_id=%s parser=%s health=%s skills=%d experience=%d education=%d projects=%d anomalies=%d",
            user.pk,
            resume_id,
            context["profile_meta"]["parser_version"],
            profile_eval["health_status"],
            len(profile.get("skills") or []),
            len(profile.get("experience") or []),
            len(profile.get("education") or []),
            len(profile.get("projects") or []),
            len(profile_eval["anomalies"]),
        )
    except TalentApiError as exc:
        logger.warning("Profile review failed | user_id=%s resume_id=%s status=%s", user.pk, resume_id, exc.status_code)
        context["error"] = str(exc)
    return render(request, "resume_profile_review.html", context)


async def tailor_workspace(request):
    user = await request.auser()
    request.user = user
    if not user.is_authenticated:
        from django.contrib.auth.views import redirect_to_login

        return redirect_to_login(request.get_full_path())

    client = TalentApiClient()
    try:
        resumes = await client.list_resumes(user)
        resume_error = None
    except TalentApiError as exc:
        resumes = []
        resume_error = str(exc)
    ready_resumes = [resume for resume in resumes if resume.get("status") == "ready"]
    context = {
        "resumes": resumes,
        "ready_resumes": ready_resumes,
        "resume_error": resume_error,
        "selected_resume_id": "",
        "input_mode": "text",
        "job_description": "",
        "job_url": "",
        "job_title": "",
        "company_name": "",
        "analysis_error": None,
        "match": None,
        "profile": None,
        "review": None,
        "preview": None,
        "profile_eval": None,
        "match_eval": None,
        "source_title": "",
        "source_url": "",
        "extracted_preview": False,
        "review_token": "",
    }
    requested_resume = request.GET.get("resume", "")
    if any(str(resume.get("id")) == requested_resume for resume in ready_resumes):
        context["selected_resume_id"] = requested_resume

    if request.method == "POST" and request.POST.get("action") == "export":
        resume_id = request.POST.get("resume_id", "")
        if not any(str(resume.get("id")) == resume_id for resume in ready_resumes):
            return HttpResponse("Resume not found.", status=404)
        try:
            profile_response = await client.get_resume_profile(user, resume_id)
        except TalentApiError:
            return HttpResponse("The parsed resume profile is unavailable.", status=503)
        profile = profile_response.get("profile", {})
        contact = profile_response.get("contact")
        skills = profile.get("skills", [])
        allowed_skills = {
            (skill.get("canonical_name") or skill.get("raw_name", "")).casefold()
            for skill in skills
        }
        prioritized = [
            value for value in request.POST.getlist("prioritized_skills")
            if value.casefold() in allowed_skills
        ]
        allowed_confirmed = _read_review_skills(
            request.POST.get("review_token", ""),
            user.pk,
            resume_id,
        )
        if allowed_confirmed is None:
            logger.warning("DOCX export rejected | user_id=%s resume_id=%s reason=invalid_review_token", user.pk, resume_id)
            return HttpResponse("Invalid export confirmation.", status=400)
        confirmed = []
        seen_confirmed = set()
        for value in request.POST.getlist("confirmed_skills"):
            key = " ".join(value.split())[:80].casefold()
            if key in allowed_confirmed and key not in seen_confirmed:
                confirmed.append(allowed_confirmed[key])
                seen_confirmed.add(key)
        custom_summary = None
        if request.POST.get("apply_summary") == "1":
            candidate_summary = " ".join(request.POST.get("custom_summary", "").split())[:2400]
            if candidate_summary:
                custom_summary = candidate_summary
        document = build_tailored_resume_docx(
            profile,
            user.get_full_name() or user.get_username(),
            user.email or "",
            prioritized,
            confirmed,
            job_title=request.POST.get("job_title", "").strip()[:160],
            custom_summary=custom_summary,
            contact=contact,
        )
        logger.info(
            "DOCX export ok | user_id=%s resume_id=%s prioritized=%d confirmed=%d custom_summary=%s bytes=%d",
            user.pk,
            resume_id,
            len(prioritized),
            len(confirmed),
            bool(custom_summary),
            len(document),
        )
        response = HttpResponse(
            document,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        response["Content-Disposition"] = 'attachment; filename="tailored-resume.docx"'
        return response

    if request.method == "POST" and request.POST.get("action") == "extract":
        context["selected_resume_id"] = request.POST.get("resume_id", "")
        context["input_mode"] = "url"
        context["job_url"] = request.POST.get("job_url", "").strip()
        context["job_title"] = request.POST.get("job_title", "").strip()[:160]
        context["company_name"] = request.POST.get("company_name", "").strip()[:160]
        context["source_url"] = request.POST.get("source_url", "").strip()
        context["source_title"] = request.POST.get("source_title", "").strip()[:200]
        if not any(str(item.get("id")) == context["selected_resume_id"] for item in ready_resumes):
            context["analysis_error"] = "Choose a completed resume before importing the job page."
        else:
            try:
                extract_started = time.perf_counter()
                source_title, job_text = await extract_job_description(context["job_url"])
                context["source_title"] = source_title
                context["source_url"] = context["job_url"]
                context["job_description"] = job_text
                context["extracted_preview"] = True
                logger.info(
                    "JD URL extract ok | user_id=%s host=%s chars=%d duration_ms=%d",
                    user.pk,
                    urlsplit(context["job_url"]).hostname or "unknown",
                    len(job_text),
                    int((time.perf_counter() - extract_started) * 1000),
                )
            except JobDescriptionError as exc:
                logger.warning(
                    "JD URL extract failed | user_id=%s host=%s reason=%s",
                    user.pk,
                    urlsplit(context["job_url"]).hostname or "unknown",
                    str(exc),
                )
                context["analysis_error"] = str(exc)

    if request.method == "POST" and request.POST.get("action") == "analyze":
        context["selected_resume_id"] = request.POST.get("resume_id", "")
        context["input_mode"] = request.POST.get("input_mode", "text")
        context["job_description"] = request.POST.get("job_description", "").strip()
        context["job_url"] = request.POST.get("job_url", "").strip()
        context["job_title"] = request.POST.get("job_title", "").strip()[:160]
        context["company_name"] = request.POST.get("company_name", "").strip()[:160]
        context["source_url"] = request.POST.get("source_url", "").strip()
        context["source_title"] = request.POST.get("source_title", "").strip()[:200]
        resume_id = context["selected_resume_id"]
        resume = next((item for item in ready_resumes if str(item.get("id")) == resume_id), None)
        if resume is None:
            context["analysis_error"] = "Choose a completed resume to compare with this job."
        else:
            try:
                job_text = context["job_description"]
                if len(job_text) < 80:
                    raise JobDescriptionError("Add the full job description so the comparison has enough context.")
                if len(job_text) > 24_000:
                    raise JobDescriptionError("The job description is too long. Keep it under 24,000 characters.")

                analyze_started = time.perf_counter()
                match_response = await client.match_job_description(user, resume_id, job_text)
                result = next(
                    (
                        item for item in match_response.get("results", [])
                        if str(item.get("resume_id")) == resume_id
                    ),
                    None,
                )
                if result is None:
                    raise JobDescriptionError(
                        "This resume has no searchable parsed content yet. Try parsing it again or choose another resume."
                    )
                context["match"] = result
                context["job_description"] = job_text
                context["review_token"] = _build_review_token(
                    user.pk, resume_id, result.get("skills_to_review", [])
                )
                profile_response = await client.get_resume_profile(user, resume_id)
                profile = profile_response.get("profile", {})
                contact = profile_response.get("contact")
                context["profile"] = profile
                context["review"] = build_comparison_review(profile, result)
                context["profile_eval"] = evaluate_profile(profile)
                context["match_eval"] = evaluate_match(
                    profile,
                    result.get("matched_skills") or [],
                    result.get("skills_to_review") or [],
                    result.get("evidence") or [],
                    result.get("ai_review"),
                    score_breakdown=result.get("score_breakdown"),
                )
                context["preview"] = build_tailored_resume_data(
                    profile,
                    user.get_full_name() or user.get_username(),
                    user.email or "",
                    result.get("matched_skills", []),
                    [],
                    job_title=context["job_title"] or context["source_title"],
                    contact=contact,
                )
                ai_status = result.get("ai_review_status", "skipped")
                if ai_status == "ok":
                    logger.info(
                        "Tailor analyze ok | user_id=%s resume_id=%s mode=ai matched=%d missing=%d duration_ms=%d",
                        user.pk,
                        resume_id,
                        len(result.get("matched_skills") or []),
                        len(result.get("skills_to_review") or []),
                        int((time.perf_counter() - analyze_started) * 1000),
                    )
                else:
                    logger.warning(
                        "Tailor analyze fallback | user_id=%s resume_id=%s mode=rule_based ai_review_status=%s matched=%d missing=%d duration_ms=%d",
                        user.pk,
                        resume_id,
                        ai_status,
                        len(result.get("matched_skills") or []),
                        len(result.get("skills_to_review") or []),
                        int((time.perf_counter() - analyze_started) * 1000),
                    )
            except (JobDescriptionError, TalentApiError) as exc:
                logger.warning(
                    "Tailor analyze failed | user_id=%s resume_id=%s error=%s",
                    user.pk,
                    resume_id,
                    type(exc).__name__,
                )
                context["analysis_error"] = str(exc)
                if context["source_url"]:
                    context["extracted_preview"] = True

    return render(request, "tailor_workspace.html", context)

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
