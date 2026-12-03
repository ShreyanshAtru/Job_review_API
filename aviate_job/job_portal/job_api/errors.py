from enum import Enum

from rest_framework.exceptions import APIException, NotFound, ValidationError
from rest_framework.views import exception_handler


class ErrorCode(str, Enum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    CANDIDATE_NOT_FOUND = "CANDIDATE_NOT_FOUND"
    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    RATE_LIMITED = "RATE_LIMITED"
    SERVER_ERROR = "SERVER_ERROR"


class CandidateNotFound(NotFound):
    default_detail = "Candidate not found."
    default_code = ErrorCode.CANDIDATE_NOT_FOUND


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return response

    if isinstance(exc, ValidationError):
        code = ErrorCode.VALIDATION_ERROR
    elif isinstance(exc, CandidateNotFound):
        code = ErrorCode.CANDIDATE_NOT_FOUND
    elif isinstance(exc, APIException) and response.status_code == 401:
        code = ErrorCode.AUTHENTICATION_REQUIRED
    elif isinstance(exc, APIException) and response.status_code == 403:
        code = ErrorCode.PERMISSION_DENIED
    elif isinstance(exc, APIException) and response.status_code == 405:
        code = ErrorCode.METHOD_NOT_ALLOWED
    elif isinstance(exc, APIException) and response.status_code == 429:
        code = ErrorCode.RATE_LIMITED
    else:
        code = ErrorCode.SERVER_ERROR

    response.data = {"code": code.value, "message": response.data}
    return response
