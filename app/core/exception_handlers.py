from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.schemas.response import Error, ErrorResponse
from app.core.exceptions import (
    ActiveEmploymentPeriodError,
    AdjustmentEmployeeNotInRunError,
    AdjustmentRunNotFinalError,
    ApproverNotEligibleError,
    AuthenticationError,
    AuthorizationError,
    CredentialError,
    EmployeeEmailMissingError,
    EmployeePayExistsError,
    EmployeePayVoidNotAllowedError,
    EmployeeStatusError,
    EntityExistsError,
    ErrorCode,
    GoogleSignInError,
    IdempotencyKeyReusedError,
    InvalidCursorError,
    InvalidEmployeePayEffectiveFromError,
    InvalidEmploymentPeriodError,
    InvalidOtpError,
    InviteExistsError,
    InviteExpiredError,
    InviteUserExistsError,
    NegativeNetPayError,
    NotFoundError,
    OauthSignInError,
    OtpAttemptsExceededError,
    PayrollRunLockedError,
    PayrollRunNotCalculatedError,
    PayrollRunPeriodConflictError,
    PayrollRunStatusError,
    PreviousRunOpenError,
    RateLimitExceeded,
    ServerError,
    ServiceUnavailable,
    UserDeactivatedError,
    UserLinkedError,
    create_exception_handler,
)


class ExceptionHandler:
    def __init__(self, app: FastAPI):
        self._app = app

    def add_handlers(self):
        @self._app.exception_handler(RequestValidationError)
        async def validation_exception_handler(req, exc):
            details = {
                ".".join(str(field) for field in err["loc"]): err["msg"]
                for err in exc.errors()
            }

            return JSONResponse(
                content=ErrorResponse(
                    error=Error(
                        code=ErrorCode.VALIDATION_ERROR,
                        message="Some fields are missing or invalid. See details.",
                        request_id=req.state.request_id,
                        details=details,
                    )
                ).model_dump(mode="json"),
                status_code=422,
            )

        self._app.add_exception_handler(
            ServerError,
            create_exception_handler(
                status_code=500,
                detail={
                    "status": "error",
                    "message": "Oops! Something went wrong.",
                },
            ),
        )

        self._app.add_exception_handler(
            ServiceUnavailable,
            create_exception_handler(
                status_code=503,
                detail={
                    "status": "error",
                    "message": "Service unavailable! Try again after a few minutes",
                },
            ),
        )

        self._app.add_exception_handler(
            AuthenticationError,
            create_exception_handler(
                status_code=401,
                detail={
                    "status": "error",
                    "message": "User not authenticated.",
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=AuthorizationError,
            handler=create_exception_handler(
                status_code=403,
                detail={
                    "status": "error",
                    "message": "User is not authorized to make the requested action",
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=GoogleSignInError,
            handler=create_exception_handler(
                status_code=403,
                detail={
                    "status": "error",
                    "message": (
                        "Google sign-in failed or was denied. Please try again or "
                        "use another sign-in method."
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=OauthSignInError,
            handler=create_exception_handler(
                status_code=403,
                detail={
                    "status": "error",
                    "message": "Failed to sign-in with oauth",
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=EntityExistsError,
            handler=create_exception_handler(
                status_code=409,
                detail={
                    "status": "error",
                    "message": (
                        "{entity} already exists with the provided "
                        "{entity_property} {entity_value}"
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=UserLinkedError,
            handler=create_exception_handler(
                status_code=409,
                detail={
                    "status": "error",
                    "message": "User linked to an existing employee",
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=UserDeactivatedError,
            handler=create_exception_handler(
                status_code=409,
                detail={
                    "status": "error",
                    "message": (
                        "This account is deactivated. Reactivate your account "
                        "to continue."
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=InvalidOtpError,
            handler=create_exception_handler(
                detail={
                    "status": "error",
                    "message": "Invalid otp received",
                },
                status_code=400,
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=InvalidEmploymentPeriodError,
            handler=create_exception_handler(
                detail={
                    "status": "error",
                    "message": "{reason}",
                },
                status_code=400,
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=InvalidEmployeePayEffectiveFromError,
            handler=create_exception_handler(
                detail={
                    "status": "error",
                    "message": "{reason}",
                },
                status_code=400,
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=EmployeePayExistsError,
            handler=create_exception_handler(
                detail={
                    "status": "error",
                    "message": (
                        "Only one pay record can exist for an employee with the "
                        "same effective_from date."
                    ),
                },
                status_code=409,
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=EmployeeEmailMissingError,
            handler=create_exception_handler(
                detail={
                    "status": "error",
                    "message": (
                        "Employee has no email. Add one before sending an invite"
                    ),
                },
                status_code=422,
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=EmployeeStatusError,
            handler=create_exception_handler(
                detail={
                    "status": "error",
                    "message": "{reason}",
                },
                status_code=409,
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=EmployeePayVoidNotAllowedError,
            handler=create_exception_handler(
                detail={
                    "status": "error",
                    "message": "{reason}",
                },
                status_code=409,
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=ActiveEmploymentPeriodError,
            handler=create_exception_handler(
                detail={
                    "status": "error",
                    "message": (
                        "An active employment period already exists. Update its "
                        "end_date before creating a new one."
                    ),
                },
                status_code=409,
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=InviteExistsError,
            handler=create_exception_handler(
                detail={
                    "status": "error",
                    "message": "An active invite already exists for this employee.",
                },
                status_code=409,
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=InviteExpiredError,
            handler=create_exception_handler(
                detail={
                    "status": "error",
                    "message": "This invite has expired.",
                },
                status_code=410,
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=InviteUserExistsError,
            handler=create_exception_handler(
                detail={
                    "status": "error",
                    "message": "A user account already exists for this invite.",
                },
                status_code=409,
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=InvalidCursorError,
            handler=create_exception_handler(
                status_code=422,
                detail={
                    "status": "error",
                    "message": "Invalid pagination cursor. Restart from the first page",
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=NotFoundError,
            handler=create_exception_handler(
                status_code=404,
                detail={
                    "status": "error",
                    "message": "{entity} not found",
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=PayrollRunPeriodConflictError,
            handler=create_exception_handler(
                status_code=409,
                detail={
                    "status": "error",
                    "message": (
                        "A payroll run already exists for this period. A draft "
                        "run can be cancelled to start over; an approved or paid "
                        "run cannot."
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=PreviousRunOpenError,
            handler=create_exception_handler(
                status_code=409,
                detail={
                    "status": "error",
                    "message": (
                        "A previous payroll run is still open. "
                        "Close it before starting a new run."
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=PayrollRunLockedError,
            handler=create_exception_handler(
                status_code=409,
                detail={
                    "status": "error",
                    "message": (
                        "The payroll run is being updated by another request. "
                        "Try again shortly."
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=PayrollRunStatusError,
            handler=create_exception_handler(
                status_code=409,
                detail={
                    "status": "error",
                    "message": (
                        "The payroll run is {current}; this action requires "
                        "the run to be {required}."
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=PayrollRunNotCalculatedError,
            handler=create_exception_handler(
                status_code=409,
                detail={
                    "status": "error",
                    "message": (
                        "The payroll run has not finished calculating. "
                        "Wait for it to complete before submitting."
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=NegativeNetPayError,
            handler=create_exception_handler(
                status_code=422,
                detail={
                    "status": "error",
                    "message": (
                        "The payroll run can't be submitted because some employees "
                        "have a negative net pay. See details."
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=AdjustmentEmployeeNotInRunError,
            handler=create_exception_handler(
                status_code=422,
                detail={
                    "status": "error",
                    "message": (
                        "The employee has no payslip in this payroll run, so "
                        "there is nothing to correct."
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=AdjustmentRunNotFinalError,
            handler=create_exception_handler(
                status_code=409,
                detail={
                    "status": "error",
                    "message": (
                        "An adjustment can only correct an approved or paid "
                        "payroll run."
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=ApproverNotEligibleError,
            handler=create_exception_handler(
                status_code=403,
                detail={
                    "status": "error",
                    "message": (
                        "You took part in this payroll run, so you can't approve it. "
                        "Another admin must approve it. If no other admin is "
                        "eligible, add an admin to the organization."
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=IdempotencyKeyReusedError,
            handler=create_exception_handler(
                status_code=409,
                detail={
                    "status": "error",
                    "message": (
                        "This idempotency key was already used with a different "
                        "request payload."
                    ),
                },
            ),
        )

        self._app.add_exception_handler(
            exc_class_or_status_code=OtpAttemptsExceededError,
            handler=create_exception_handler(
                status_code=400,
                detail={
                    "message": "Too many wrong attempts. Request a new code to continue."
                },
            ),
        )

        self._app.add_exception_handler(
            CredentialError,
            create_exception_handler(
                detail={
                    "status": "error",
                    "message": "Invalid credentials!",
                },
                status_code=401,
            ),
        )

        self._app.add_exception_handler(
            RateLimitExceeded,
            create_exception_handler(
                429,
                {"message": "Too many requests. Try again in {retry_after} seconds."},
            ),
        )
