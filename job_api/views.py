from http.client import HTTPResponse

from django.shortcuts import get_object_or_404, render
from django.contrib.auth.decorators import login_required
from .models import Candidate
from .errors import CandidateNotFound
from .serializers import CandidateSerializer, StatusSerializer
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status

# Create your views here.

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def showall(request):
    candidates = Candidate.objects.filter(assigned_reviewer=request.user)
    serializer = CandidateSerializer(candidates, many=True)
    obj = serializer.data
    context = {
        'obj': obj,
        'in_progress_count': sum(item['status'] in (Candidate.AP, Candidate.APL) for item in obj),
        'accepted_count': sum(item['status'] == Candidate.ACC for item in obj),
        'reviewer_name': request.user.first_name or request.user.username,
    }
    return render(request, template_name='homepage.html', context=context)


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
    candidates = Candidate.objects.filter(assigned_reviewer=request.user)
    serializer = CandidateSerializer(candidates, many=True)
    obj = serializer.data
    # return Response(obj)
    return render(request, template_name='homepage.html', context={'obj':obj})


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
