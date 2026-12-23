from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import Request
from fastapi.responses import JSONResponse

from app.api.schemas.response import Error, ErrorResponse
from app.core.enum import ErrorCode

EXISTS_CODE = {
    "user": ErrorCode.USER_EXISTS,
    "employee": ErrorCode.EMPLOYEE_EXISTS,
    "statutory rule": ErrorCode.STATUTORY_RULE_EXISTS,
    "adjustment": ErrorCode.ADJUSTMENT_EXISTS,
}


class AppException(Exception):
    """Base Exception class"""

    def __init__(self, code: str):
        self.code = code


class ServerError(AppException):
    """Internal Server error."""

    def __init__(self):
        super().__init__(ErrorCode.INTERNAL_ERROR)


class InvalidCursorError(AppException):
    """Pagination cursor could not be decoded"""

    def __init__(self):
        super().__init__(ErrorCode.INVALID_CURSOR)


class ServiceUnavailable(AppException):
    """Service unavailable temporarily"""

    def __init__(self):
        super().__init__(ErrorCode.UPSTREAM_ERROR)


class MaxRetriesError(AppException):
    """Maximum retries exceeded"""

    def __init__(self, error: str):
        super().__init__(ErrorCode.MAXIMUM_RETRY_ERROR)
        self.error = error


class AuthenticationError(AppException):
    """User not authenticated."""

    def __init__(self, code=None, details=None):
        if details is None:
            details = {}
        super().__init__(code or ErrorCode.TOKEN_INVALID)
        self.details = details


class GoogleSignInError(AppException):
    """Google sign in failed"""

    def __init__(self, code=None, details=None):
        if details is None:
            details = {}
        super().__init__(code or ErrorCode.GOOGLE_SIGN_IN_FAILED)
        self.details = details


class OauthSignInError(AppException):
    """Handle likely CSRF attack on tate mismatch"""

    def __init__(self, code=None, details=None):
        if details is None:
            details = {}
        super().__init__(code or ErrorCode.OAUTH_FAILED)
        self.details = details


class TokenExpiredError(AppException):
    """JWT token expired"""

    def __init__(self):
        super().__init__(ErrorCode.TOKEN_EXPIRED)


class AuthorizationError(AppException):
    """User not authorized"""

    def __init__(self, code=None, details=None):
        if details is None:
            details = {}
        super().__init__(code or ErrorCode.NOT_PERMITTED)
        self.details = details


class EntityExistsError(AppException):
    """Entity already exists"""

    def __init__(self, entity: str, entity_property: str, entity_value: str):
        super().__init__(EXISTS_CODE[entity.lower()])
        self.entity = entity
        self.entity_value = entity_value
        self.entity_property = entity_property


class InviteExistsError(AppException):
    """An active invite already exists for the employee"""

    def __init__(self):
        super().__init__(ErrorCode.INVITE_EXISTS)


class InviteExpiredError(AppException):
    """The invite has expired and can no longer be used"""

    def __init__(self):
        super().__init__(ErrorCode.INVITE_EXPIRED)


class InviteUserExistsError(AppException):
    """A user account already exists for the invited employee"""

    def __init__(self):
        super().__init__(ErrorCode.INVITE_USER_EXISTS)


class NotFoundError(AppException):
    """Entity not found"""

    def __init__(self, entity: str):
        super().__init__(ErrorCode.NOT_FOUND)
        self.entity = entity


class InvalidOtpError(AppException):
    """Invalid otp received"""

    def __init__(self):
        super().__init__(ErrorCode.INVALID_OTP)


class OtpAttemptsExceededError(AppException):
    """Too many wrong otp attempts; a new code must be requested."""

    def __init__(self):
        super().__init__(ErrorCode.OTP_ATTEMPTS_EXCEEDED)


class CredentialError(AppException):
    """wrong credentials provided"""

    def __init__(self):
        super().__init__(ErrorCode.INVALID_CREDENTIALS)


class RateLimitExceeded(AppException):
    def __init__(self, retry_after: int):
        super().__init__(ErrorCode.RATE_LIMITED)
        self.retry_after = retry_after
        self.headers = {"Retry-After": str(retry_after)}


class UserLinkedError(AppException):
    def __init__(self):
        super().__init__(ErrorCode.USER_ALREADY_LINKED)


class UserDeactivatedError(AppException):
    """User account is deactivated and must be reactivated"""

    def __init__(self):
        super().__init__(ErrorCode.USER_DEACTIVATED)


class InvalidEmploymentPeriodError(AppException):
    """Employment period dates are invalid or overlap another period"""

    def __init__(self, reason: str = "end_date must be on or after start_date"):
        super().__init__(ErrorCode.INVALID_EMPLOYMENT_PERIOD)
        self.reason = reason


class ActiveEmploymentPeriodError(AppException):
    """A new period cannot start while the latest one has no end date"""

    def __init__(self):
        super().__init__(ErrorCode.ACTIVE_EMPLOYMENT_PERIOD)


class EmployeeStatusError(AppException):
    """The employee's active state does not allow the action"""

    def __init__(self, reason: str):
        super().__init__(ErrorCode.EMPLOYEE_STATUS_CONFLICT)
        self.reason = reason


class EmployeeEmailMissingError(AppException):
    """The employee has no email for an action that needs one"""

    def __init__(self):
        super().__init__(ErrorCode.EMPLOYEE_EMAIL_MISSING)


class EmployeePayExistsError(AppException):
    """A pay record with the same effective_from already exists for the employee"""

    def __init__(self, effective_from):
        super().__init__(ErrorCode.EMPLOYEE_PAY_EXISTS)
        self.effective_from = effective_from


class InvalidEmployeePayEffectiveFromError(AppException):
    """The pay effective_from is not valid for the employee or organization"""

    def __init__(self, reason: str):
        super().__init__(ErrorCode.INVALID_EMPLOYEE_PAY_EFFECTIVE_FROM)
        self.reason = reason


class EmployeePayVoidNotAllowedError(AppException):
    """The pay record cannot be voided"""

    def __init__(self, reason: str):
        super().__init__(ErrorCode.EMPLOYEE_PAY_VOID_NOT_ALLOWED)
        self.reason = reason


class PayrollRunPeriodConflictError(AppException):
    """A non-cancelled run already exists for the requested period"""

    def __init__(self):
        super().__init__(ErrorCode.RUN_PERIOD_CONFLICT)


class PreviousRunOpenError(AppException):
    """An earlier period's run is still open and must be closed first"""

    def __init__(self, run_id=None):
        super().__init__(ErrorCode.PREVIOUS_RUN_OPEN)
        self.details = {"run_id": str(run_id)} if run_id else None


class PayrollRunLockedError(AppException):
    """Another request currently holds the lock on the payroll run"""

    def __init__(self):
        super().__init__(ErrorCode.RUN_LOCKED)


class PayrollRunStatusError(AppException):
    """The payroll run is not in the status the action requires"""

    def __init__(self, current, required):
        super().__init__(ErrorCode.RUN_INVALID_STATUS)
        self.current = str(current)
        self.required = str(required)
        self.details = {"run_status": self.current, "required_status": self.required}


class PayrollRunNotCalculatedError(AppException):
    """The payroll run has not finished calculating"""

    def __init__(self, computation_status):
        super().__init__(ErrorCode.RUN_NOT_CALCULATED)
        self.details = {"computation_status": str(computation_status)}


class AdjustmentRunNotFinalError(AppException):
    """An adjustment must target an approved or paid payroll run"""

    def __init__(self, run_status):
        super().__init__(ErrorCode.ADJUSTMENT_RUN_NOT_FINAL)
        self.details = {"run_status": str(run_status)}


class AdjustmentEmployeeNotInRunError(AppException):
    """An adjustment corrects a payslip, so the employee must have one in the run"""

    def __init__(self):
        super().__init__(ErrorCode.ADJUSTMENT_EMPLOYEE_NOT_IN_RUN)


class NegativeNetPayError(AppException):
    """One or more employees in the payroll run have a negative net pay"""

    def __init__(self, employee_ids):
        super().__init__(ErrorCode.NEGATIVE_NET_PAY)
        self.details = {
            "reason": "Net pay is negative",
            "employee_ids": [str(employee_id) for employee_id in employee_ids],
        }


class ApproverNotEligibleError(AppException):
    """The admin took part in the payroll run and cannot approve it"""

    def __init__(self):
        super().__init__(ErrorCode.APPROVER_NOT_ELIGIBLE)


class IdempotencyKeyReusedError(AppException):
    """The same idempotency key was reused with a different request payload"""

    def __init__(self):
        super().__init__(ErrorCode.IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_PAYLOAD)


def create_exception_handler(
    status_code: int, detail: dict
) -> Callable[[Request, AppException], Awaitable[JSONResponse]]:
    async def exception_handler(request: Request, exc: AppException):
        message: str = detail.get("message").format(**exc.__dict__)
        error = Error(
            code=exc.code or detail.get("code"),
            message=message,
            request_id=request.state.request_id,
            details=getattr(exc, "details", None),
        )
        content = ErrorResponse(error=error)

        return JSONResponse(
            content=content.model_dump(mode="json"),
            status_code=status_code,
            headers=getattr(exc, "headers", None),
        )

    return exception_handler
