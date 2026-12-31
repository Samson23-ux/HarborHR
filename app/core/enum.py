from enum import StrEnum


class EmailStatus(StrEnum):
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"


class OauthFailure(StrEnum):
    OAUTH_FAILED = "oauth_failed"
    ACCESS_DENIED = "access_denied"


class Role(StrEnum):
    STAFF = "staff"
    ADMIN = "admin"
    EMPLOYEE = "employee"
    PAYROLL_OFFICER = "payroll_officer"


class InviteStatus(StrEnum):
    USED = "used"
    ACTIVE = "active"
    EXPIRED = "expired"
    REJECTED = "rejected"


class OtpPurpose(StrEnum):
    EMAIL_VERIFICATION = "email_verification"
    ACCOUNT_REACTIVATION = "account_reactivation"
    ACCOUNT_LINK = "account_link"


class PayrollRunStatus(StrEnum):
    PAID = "paid"
    DRAFT = "draft"
    APPROVED = "approved"
    CANCELLED = "cancelled"
    IN_REVIEW = "in_review"


class ComputationStatus(StrEnum):
    FAILED = "failed"
    CALCULATED = "calculated"
    CALCULATING = "calculating"


class ParticipantAction(StrEnum):
    PAID = "paid"
    STARTED = "started"
    APPROVED = "approved"
    ADJUSTED = "adjusted"
    SUBMITTED = "submitted"
    SENT_BACK = "sent_back"
    CANCELLED = "cancelled"
    RECALCULATED = "recalculated"
    # ONE_OFF_ENTERED = "one_off_entered"


class AdjustmentComponent(StrEnum):
    BASIC = "basic"
    BONUS = "bonus"
    HOUSING = "housing"
    TRANSPORT = "transport"
    REIMBURSEMENT = "reimbursement"
    OTHER_ALLOWANCE = "other_allowance"


class AdjustmentStatus(StrEnum):
    APPLIED = "applied"
    PENDING = "pending"
    CANCELLED = "cancelled"


class AppLog(StrEnum):
    EMPLOYEE_LOG = "employee_log"
    ADJUSTMENT_LOG = "adjustment_log"
    RUN_VALUE_LOG = "run_value_log"
    RUN_STATE_LOG = "run_state_log"


class AdjustmentType(StrEnum):
    INCREMENT = "increment"
    DECREMENT = "decrement"


class LineItemCategory(StrEnum):
    EARNING = "earning"
    DEDUCTION = "deduction"
    EMPLOYER_CONTRIBUTION = "employer_contribution"


class EventType(StrEnum):
    RUN_FAILED = "run_failed"
    RUN_COMPLETED = "run_completed"
    RUN_IN_PROGRESS = "run_in_progress"


class ErrorCode(StrEnum):
    """Machine-readable error codes returned to clients. Single source of truth."""

    # server
    INTERNAL_ERROR = "INTERNAL_ERROR"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    MAXIMUM_RETRY_ERROR = "MAXIMUM_RETRY_ERROR"

    # access token
    TOKEN_MISSING = "TOKEN_MISSING"
    TOKEN_EXPIRED = "TOKEN_EXPIRED"
    TOKEN_INVALID = "TOKEN_INVALID"

    # refresh token
    REFRESH_TOKEN_INVALID = "REFRESH_TOKEN_INVALID"
    REFRESH_TOKEN_EXPIRED = "REFRESH_TOKEN_EXPIRED"
    REFRESH_TOKEN_REUSED = "REFRESH_TOKEN_REUSED"

    # authorization
    NOT_PERMITTED = "NOT_PERMITTED"
    USER_INACTIVE = "USER_INACTIVE"

    # oauth
    GOOGLE_SIGN_IN_FAILED = "GOOGLE_SIGN_IN_FAILED"
    OAUTH_FAILED = "OAUTH_FAILED"
    OAUTH_ACCESS_DENIED = "OAUTH_ACCESS_DENIED"
    OAUTH_STATE_MISMATCH = "OAUTH_STATE_MISMATCH"

    # user / account
    UNVERIFIED_EMAIL = "UNVERIFIED_EMAIL"
    USER_EXISTS = "USER_EXISTS"
    NOT_FOUND = "NOT_FOUND"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    USER_ALREADY_LINKED = "USER_ALREADY_LINKED"
    USER_DEACTIVATED = "USER_DEACTIVATED"

    # otp
    INVALID_OTP = "INVALID_OTP"
    OTP_ATTEMPTS_EXCEEDED = "OTP_ATTEMPTS_EXCEEDED"

    # validation
    VALIDATION_ERROR = "VALIDATION_ERROR"
    INVALID_CURSOR = "INVALID_CURSOR"

    # rate limit
    RATE_LIMITED = "RATE_LIMITED"

    # Employee
    EMPLOYEE_EXISTS = "EMPLOYEE_EXISTS"
    EMPLOYEE_STATUS_CONFLICT = "EMPLOYEE_STATUS_CONFLICT"
    EMPLOYEE_EMAIL_MISSING = "EMPLOYEE_EMAIL_MISSING"
    EMPLOYEE_PAY_EXISTS = "EMPLOYEE_PAY_EXISTS"
    EMPLOYEE_PAY_VOID_NOT_ALLOWED = "EMPLOYEE_PAY_VOID_NOT_ALLOWED"
    INVALID_EMPLOYEE_PAY_EFFECTIVE_FROM = "INVALID_EMPLOYEE_PAY_EFFECTIVE_FROM"
    INVALID_EMPLOYMENT_PERIOD = "INVALID_EMPLOYMENT_PERIOD"
    ACTIVE_EMPLOYMENT_PERIOD = "ACTIVE_EMPLOYMENT_PERIOD"

    # Statutory rule
    STATUTORY_RULE_EXISTS = "STATUTORY_RULE_EXISTS"

    # Payroll run
    RUN_PERIOD_CONFLICT = "RUN_PERIOD_CONFLICT"
    PREVIOUS_RUN_OPEN = "PREVIOUS_RUN_OPEN"
    RUN_LOCKED = "RUN_LOCKED"
    RUN_INVALID_STATUS = "RUN_INVALID_STATUS"
    RUN_NOT_CALCULATED = "RUN_NOT_CALCULATED"
    NEGATIVE_NET_PAY = "NEGATIVE_NET_PAY"
    APPROVER_NOT_ELIGIBLE = "APPROVER_NOT_ELIGIBLE"

    # Adjustment
    ADJUSTMENT_EXISTS = "ADJUSTMENT_EXISTS"
    ADJUSTMENT_RUN_NOT_FINAL = "ADJUSTMENT_RUN_NOT_FINAL"
    ADJUSTMENT_EMPLOYEE_NOT_IN_RUN = "ADJUSTMENT_EMPLOYEE_NOT_IN_RUN"

    # Idempotency
    IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_PAYLOAD = (
        "IDEMPOTENCY_KEY_REUSED_WITH_DIFFERENT_PAYLOAD"
    )
    IDEMPOTENCY_REQUEST_IN_PROGRESS = "IDEMPOTENCY_REQUEST_IN_PROGRESS"

    # Invite
    INVITE_EXISTS = "INVITE_EXISTS"
    INVITE_EXPIRED = "INVITE_EXPIRED"
    INVITE_USER_EXISTS = "INVITE_USER_EXISTS"
