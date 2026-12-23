import secrets
from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid7

import sentry_sdk
import sentry_sdk.logger as sentry_logger

from app.api.models.user import User
from app.api.repo.email import EmailRepository
from app.api.repo.organization import OrganizationRepository
from app.api.repo.redis import RedisRepository
from app.api.repo.role import RoleRepository
from app.api.repo.uow import UnitOfWorkRepository
from app.api.repo.user import UserRepository
from app.api.schemas.auth import (
    EmailLogin,
    EmailSignUp,
    EmailVerify,
    GoogleSignUp,
    ReactivateAccount,
    ResendOtp,
    TokenData,
)
from app.api.schemas.organization import OrganizationInDB
from app.api.schemas.user import (
    UserInDB,
    UserResponse,
)
from app.api.services.email import EmailService
from app.api.services.organization import OrganizationService
from app.api.services.otp import OtpService
from app.api.services.role import RoleService
from app.api.services.user import UserService
from app.core.config import get_settings
from app.core.enum import OtpPurpose, Role
from app.core.exceptions import (
    AuthenticationError,
    CredentialError,
    EntityExistsError,
    ErrorCode,
    GoogleSignInError,
    InvalidOtpError,
    ServerError,
    TokenExpiredError,
    UserDeactivatedError,
)
from app.core.security import Security
from app.email_texts import verification_message

SETTINGS = get_settings()


def _session_key(user_id: UUID) -> str:
    return f"sessions:{user_id!s}"


def _google_sign_in_key(code: str) -> str:
    return f"google:{code}"


def _refresh_expire() -> int:
    return SETTINGS.REFRESH_TOKEN_EXPIRE_TIME * 24 * 3600


class AuthService:
    def __init__(self, redis_repo: RedisRepository):
        self._uow: UnitOfWorkRepository | None = None
        self._user_service: UserService | None = None
        self._redis_repo = redis_repo

    # SETTINGS = get_settings()

    async def _setup_uow(self, uow: UnitOfWorkRepository):
        self._uow = uow

    async def _uow_user_otp_email(self, uow: UnitOfWorkRepository):
        await self._setup_uow(uow)

        user_repo = self._uow.repo(UserRepository)
        email_repo = self._uow.repo(EmailRepository)
        organization_repo = self._uow.repo(OrganizationRepository)
        role_repo = self._uow.repo(RoleRepository)

        self._user_service = UserService(
            user_repo=user_repo, redis_repo=self._redis_repo
        )
        self._email_service = EmailService(email_repo=email_repo)
        self._organization_service = OrganizationService(
            organization_repo=organization_repo
        )
        self._role_service = RoleService(role_repo=role_repo)

    async def _uow_google_sign_in(self, uow: UnitOfWorkRepository):
        await self._setup_uow(uow)

        user_repo = self._uow.repo(UserRepository)
        role_repo = self._uow.repo(RoleRepository)
        organization_repo = self._uow.repo(OrganizationRepository)

        self._user_service = UserService(
            user_repo=user_repo, redis_repo=self._redis_repo
        )
        self._organization_service = OrganizationService(
            organization_repo=organization_repo
        )
        self._role_service = RoleService(role_repo=role_repo)

    async def _get_tokens(
        self, user_id: UUID, organization_id: UUID | None, security: Security
    ):
        token_data: TokenData = TokenData(
            user_id=user_id, organization_id=organization_id, session_id=uuid4()
        )
        access_token, refresh_token_payload = await security.prepare_tokens(token_data)

        try:
            await self._redis_repo.create_hset(
                _session_key(user_id),
                {
                    str(token_data.session_id): refresh_token_payload.get(
                        "refresh_token_id"
                    )
                },
                _refresh_expire(),
            )

            sentry_logger.info(
                "Access and refresh tokens created for user {user_id}",
                user_id=user_id,
            )

            return access_token, refresh_token_payload.get("refresh_token")
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error("Error occurred while saving refresh token to redis")
            raise ServerError() from exc

    async def _revoke_session(self, refresh_token: str, security: Security):
        try:
            claims = await security.decode_token(
                refresh_token, SETTINGS.REFRESH_TOKEN_SECRET_KEY, "refresh"
            )

            if not claims:
                sentry_logger.warning(
                    "Invalid refresh token received while revoking session"
                )
                raise AuthenticationError(
                    code=ErrorCode.REFRESH_TOKEN_INVALID,
                    details={"reason": "Invalid Refresh Token"},
                )

            await self._redis_repo.delete_session(
                _session_key(claims.get("sub")), claims.get("sid")
            )
        except TokenExpiredError as exc:
            sentry_logger.warning("Refresh token expired while revoking session")
            raise AuthenticationError(
                code=ErrorCode.REFRESH_TOKEN_EXPIRED,
                details={"reason": "Refresh Token Expired"},
            ) from exc
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while revoking user {user_id} session",
                user_id=claims.get("sub"),
            )
            raise ServerError() from exc

    async def _revoke_all_sessions(self, refresh_token: str, security: Security):
        try:
            claims = await security.decode_token(
                refresh_token, SETTINGS.REFRESH_TOKEN_SECRET_KEY, "refresh"
            )

            if not claims:
                sentry_logger.warning(
                    "Invalid refresh token received while revoking all sessions"
                )
                raise AuthenticationError(
                    code=ErrorCode.REFRESH_TOKEN_INVALID,
                    details={"reason": "Invalid Refresh Token"},
                )

            await self._redis_repo.delete_key(_session_key(claims.get("sub")))
        except TokenExpiredError as exc:
            sentry_logger.warning("Refresh token expired while revoking all sessions")
            raise AuthenticationError(
                code=ErrorCode.REFRESH_TOKEN_EXPIRED,
                details={"reason": "Refresh Token Expired"},
            ) from exc
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while revoking all user {user_id} sessions",
                user_id=claims.get("sub"),
            )
            raise ServerError() from exc

    async def _prepare_email(
        self,
        otp_service: OtpService,
        email_subject: str,
        recipient_email: str,
        user_id: UUID,
        otp_purpose: str,
        otp_payload: dict | None = None,
        *,
        commit: bool = False,
    ) -> dict:
        email_id = await self._email_service.create_email(recipient_email, commit)
        payload: dict = {
            "email_id": str(email_id),
            "email_subject": email_subject,
            "email_message": verification_message(
                await otp_service.create_otp(user_id, otp_purpose, otp_payload)
            ),
            "recipient_email": recipient_email,
        }

        return payload

    async def sign_up_with_email(
        self,
        signup: EmailSignUp,
        otp_service: OtpService,
        security: Security,
        uow: UnitOfWorkRepository,
    ) -> None:
        await self._uow_user_otp_email(uow)

        try:
            existing_user: User | None = await self._user_service.get_existing_user(
                signup.email, with_role=True
            )

            if existing_user and existing_user.is_verified:
                if not existing_user.is_active:
                    sentry_logger.warning(
                        "Deactivated user {user_id} attempted to sign up with the "
                        "email provided",
                        user_id=existing_user.id,
                    )
                    raise UserDeactivatedError()

                if existing_user.email:
                    sentry_logger.warning(
                        "User {user_id} exists with the email provided for sign-up",
                        user_id=existing_user.id,
                    )
                    raise EntityExistsError(
                        entity="User",
                        entity_property="email",
                        entity_value=signup.email,
                    )
        except EntityExistsError, UserDeactivatedError:
            raise
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while retrieving existing user for email sign-up"
            )
            raise ServerError() from exc

        try:
            hashed_password: str = await security.hash_password(signup.password)

            """Link an existing verified google signup account"""

            # nothing is written until the google inbox confirms the link; the
            # pending hash lives with the otp and is consumed on verification
            if existing_user and existing_user.is_verified:
                payload = await self._prepare_email(
                    otp_service,
                    OtpPurpose.ACCOUNT_LINK,
                    existing_user.google_email,
                    existing_user.id,
                    OtpPurpose.ACCOUNT_LINK,
                    {"pending_password": hashed_password},
                )

                await self._uow.commit()
                await self._email_service.send_email(payload)

                sentry_logger.info(
                    "Account link requested for user {user_id}",
                    user_id=existing_user.id,
                )
                return

            # an unverified account is left untouched; a repeat sign-up only
            # resends the code, so it cannot reset the pending password

            # a new user
            if not existing_user:
                org = await self._organization_service.create_organization(
                    OrganizationInDB(
                        id=uuid7(),
                        name=signup.organization_name,
                        country=signup.organization_country,
                    )
                )

                role_id: UUID | None = await self._role_service.select_role_id(
                    name=Role.ADMIN
                )

                user = UserInDB(
                    id=uuid7(),
                    email=signup.email,
                    role_id=role_id,
                    is_active=True,
                    organization_id=org.id,
                    hashed_password=hashed_password,
                )

                await self._user_service.create_user(user, signup.email)

            user_id = existing_user.id if existing_user else user.id

            payload = await self._prepare_email(
                otp_service,
                OtpPurpose.EMAIL_VERIFICATION,
                signup.email,
                user_id,
                OtpPurpose.EMAIL_VERIFICATION,
            )

            await self._uow.commit()
            await self._email_service.send_email(payload)

            sentry_logger.info(
                "Email and password sign-up completed for user {user_id}",
                user_id=user_id,
            )
        except Exception as exc:
            await self._uow.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while creating user",
            )
            raise ServerError() from exc

    async def google_sign_in(self, signup: GoogleSignUp, security: Security) -> str:
        try:
            code = security.hash_value_256(
                secrets.token_urlsafe(32), SETTINGS.GOOGLE_SIGN_IN_SECRET
            )

            await self._redis_repo.create_hset(
                _google_sign_in_key(code),
                signup.model_dump(),
                SETTINGS.GOOGLE_SIGN_IN_EXPIRE * 60 * 60,
            )
            return code
        except Exception as exc:
            await self._uow.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred signing in with google account",
            )
            raise ServerError() from exc

    async def google_callback(
        self,
        code: str,
        payload: dict,
        security: Security,
        uow: UnitOfWorkRepository,
    ) -> tuple[str, str]:
        await self._uow_user_otp_email(uow)

        try:
            user_info: dict = payload.get("userinfo")

            google_id: str = user_info.get("sub")
            user_email: str = user_info.get("email")

            if user_info.get("email_verified") is not True:
                sentry_logger.warning(
                    "Google sign-in rejected for unverified email {google_id}",
                    google_id=google_id,
                )
                raise GoogleSignInError(
                    code=ErrorCode.OAUTH_FAILED,
                    details={"reason": "Google account email is not verified"},
                )

            existing_user: User | None = await self._user_service.get_existing_user(
                user_email, with_role=True
            )

            """Link an existing email signup account"""

            if existing_user:
                if not existing_user.is_active:
                    sentry_logger.warning(
                        "Deactivated user {user_id} attempted to sign up with the "
                        "email provided",
                        user_id=existing_user.id,
                    )
                    raise UserDeactivatedError()

                if existing_user.email:
                    if not existing_user.is_verified:
                        existing_user.email = None
                        existing_user.hashed_password = None
                        existing_user.is_verified = True

                    existing_user.google_id = google_id
                    existing_user.google_email = user_email

                    existing_user.updated_at = datetime.now(UTC)
                    await self._user_service.update_user(existing_user)

            if not existing_user:
                saved_user = await self._redis_repo.get_hset(_google_sign_in_key(code))

                if not saved_user:
                    raise GoogleSignInError(
                        code=ErrorCode.OAUTH_ACCESS_DENIED,
                        details={"reason": "Saved data not found"},
                    )

                saved_user = GoogleSignUp(**saved_user)
                org = await self._organization_service.create_organization(
                    OrganizationInDB(
                        id=uuid7(),
                        name=saved_user.organization_name,
                        country=saved_user.organization_country,
                    )
                )

                role_id: UUID | None = await self._role_service.select_role_id(
                    name=Role.ADMIN
                )

                user = UserInDB(
                    id=uuid7(),
                    is_active=True,
                    is_verified=True,
                    role_id=role_id,
                    organization_id=org.id,
                    google_id=google_id,
                    google_email=user_email,
                )
                await self._user_service.create_user(user, user_email)

            user_id = existing_user.id if existing_user else user.id

            organization_id = (
                existing_user.organization_id if existing_user else user.organization_id
            )

            await self._uow.commit()

            access_token, refresh_token = await self._get_tokens(
                user_id, organization_id, security
            )

            sentry_logger.info(
                "Google sign-in completed for user {user_id}",
                user_id=user_id,
            )

            return access_token, refresh_token
        except GoogleSignInError:
            raise
        except Exception as exc:
            await self._uow.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error("Error occurred while creating google user")
            raise ServerError() from exc

    async def verify_account(
        self,
        otp_service: OtpService,
        user_service: UserService,
        email_verify: EmailVerify,
    ):
        is_link = email_verify.otp_purpose == OtpPurpose.ACCOUNT_LINK

        # a google-only account has no email yet, so it is found by google_email
        existing_user: User | None = (
            await user_service.get_existing_user(email_verify.email, with_role=True)
            if is_link
            else await user_service.get_user_or_none(
                email=email_verify.email, with_role=True
            )
        )

        if not existing_user or (is_link and existing_user.email):
            sentry_logger.warning(
                "User not found with email in an attempt to verify account"
            )
            raise InvalidOtpError()

        pending_password: str | None = await otp_service.verify_otp(
            existing_user.id,
            email_verify.otp_purpose,
            email_verify.otp_code,
            payload_name="pending_password" if is_link else "",
        )

        if is_link and not pending_password:
            raise InvalidOtpError()

        try:
            if is_link:
                existing_user.email = email_verify.email
                existing_user.hashed_password = pending_password
                err_msg = "Error occurred while trying to link user {user_id} account"

            if email_verify.otp_purpose == OtpPurpose.EMAIL_VERIFICATION:
                existing_user.is_verified = True
                err_msg = "Error occurred while trying to verify user {user_id} account"

            if email_verify.otp_purpose == OtpPurpose.ACCOUNT_REACTIVATION:
                existing_user.is_active = True
                err_msg = (
                    "Error occurred while trying to reactivate user {user_id} account"
                )

            existing_user.updated_at = datetime.now(UTC)
            await user_service.update_user(existing_user, commit=True)

            sentry_logger.info(
                "User {user_id} {otp_purpose} completed",
                user_id=existing_user.id,
                otp_purpose=email_verify.otp_purpose,
            )
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                err_msg,
                user_id=existing_user.id,
            )
            raise ServerError() from exc

    async def resend_otp(
        self,
        otp_resend: ResendOtp,
        otp_service: OtpService,
        uow: UnitOfWorkRepository,
    ):
        await self._uow_user_otp_email(uow)

        filters = {"email": otp_resend.email}

        if otp_resend.otp_purpose == OtpPurpose.EMAIL_VERIFICATION:
            filters["is_verified"] = False

        if otp_resend.otp_purpose == OtpPurpose.ACCOUNT_REACTIVATION:
            filters["is_active"] = False

        existing_user: User | None = await self._user_service.get_user_or_none(
            **filters
        )

        if not existing_user:
            sentry_logger.warning("User not found for resend otp")
            return

        try:
            payload = await self._prepare_email(
                otp_service,
                otp_resend.otp_purpose,
                otp_resend.email,
                existing_user.id,
                otp_resend.otp_purpose,
            )

            await self._uow.commit()
            await self._email_service.send_email(payload)

            sentry_logger.info(
                "OTP code resent to user {user_id}",
                user_id=existing_user.id,
            )
        except Exception as exc:
            await self._uow.rollback()

            sentry_sdk.capture_exception(exc)
            sentry_logger.error(
                "Error occurred while resending otp to user {user_id}",
                user_id=existing_user.id,
            )
            raise ServerError() from exc

    async def login(
        self, email_login: EmailLogin, user_service: UserService, security: Security
    ):
        user_email: str = email_login.email
        existing_user: User | None = await user_service.get_user_or_none(
            email=user_email, is_verified=True, is_active=True
        )

        if not existing_user:
            sentry_logger.warning(
                "Invalid credentials received from user in an attempt to login. User not found",
            )
            raise CredentialError()

        if not await security.verify_password(
            email_login.password, existing_user.hashed_password
        ):
            sentry_logger.warning(
                "Invalid credentials received from user in an attempt to login. Wrong password",
            )
            raise CredentialError()

        access_token, refresh_token = await self._get_tokens(
            existing_user.id, existing_user.organization_id, security
        )

        sentry_logger.info(
            "Login completed for user {user_id}",
            user_id=existing_user.id,
        )

        return access_token, refresh_token

    async def create_auth_tokens(
        self, refresh_token: str, user_service: UserService, security: Security
    ):
        try:
            claims = await security.decode_token(
                refresh_token, SETTINGS.REFRESH_TOKEN_SECRET_KEY, "refresh"
            )

            if not claims:
                sentry_logger.warning(
                    "Invalid refresh token received in an attempt to refresh tokens"
                )
                raise AuthenticationError(
                    code=ErrorCode.REFRESH_TOKEN_INVALID,
                    details={"reason": "Invalid Refresh Token"},
                )
        except TokenExpiredError as exc:
            sentry_logger.warning("Refresh token expired for token refresh")
            raise AuthenticationError(
                code=ErrorCode.REFRESH_TOKEN_EXPIRED,
                details={"reason": "Refresh Token Expired"},
            ) from exc

        user_id = claims.get("sub")

        existing_user: User | None = await user_service.get_user_or_none(
            id=user_id, is_verified=True, is_active=True
        )

        if not existing_user:
            sentry_logger.warning(
                "User {user_id} not found during refresh", user_id=user_id
            )
            raise AuthenticationError(
                code=ErrorCode.REFRESH_TOKEN_INVALID,
                details={"reason": "User not found"},
            )

        token_data: TokenData = TokenData(
            user_id=user_id,
            organization_id=existing_user.organization_id,
            session_id=claims.get("sid"),
        )
        access_token, refresh_token_payload = await security.prepare_tokens(token_data)

        try:
            refresh_state = await self._redis_repo.rotate_refresh_token(
                _session_key(user_id),
                claims.get("sid"),
                claims.get("jti"),
                refresh_token_payload.get("refresh_token_id"),
                _refresh_expire(),
            )
        except Exception as exc:
            sentry_sdk.capture_exception(exc)
            sentry_logger.error("Error occurred while rotating refresh token")
            raise ServerError() from exc

        if refresh_state == 0:
            sentry_logger.warning(
                "Refresh token for an ended session received for user {user_id}",
                user_id=user_id,
            )
            raise AuthenticationError(
                code=ErrorCode.REFRESH_TOKEN_INVALID,
                details={"reason": "Invalid Refresh Token"},
            )

        if refresh_state == -1:
            sentry_logger.error(
                "Reused refresh token received for user {user_id}", user_id=user_id
            )
            raise AuthenticationError(
                code=ErrorCode.REFRESH_TOKEN_REUSED,
                details={"reason": "Refresh Token Used"},
            )

        sentry_logger.info(
            "Access and refresh tokens created for user {user_id}",
            user_id=user_id,
        )

        return access_token, refresh_token_payload.get("refresh_token")

    async def get_current_user(self, curr_user: User) -> UserResponse:
        user_id = curr_user.id
        sentry_logger.info("User {user_id} account retrieved", user_id=user_id)
        return UserResponse.model_validate(curr_user)

    async def logout(
        self,
        curr_user: User,
        refresh_token: str,
        security: Security,
    ):
        user_id = curr_user.id
        await self._revoke_session(refresh_token, security)

        sentry_logger.info("User {user_id} account logout completed", user_id=user_id)

    async def deactivate_account(
        self,
        curr_user: User,
        user_service: UserService,
        refresh_token: str,
        security: Security,
    ):
        user_id = curr_user.id
        curr_user.is_active = False
        curr_user.updated_at = datetime.now(UTC)

        await user_service.update_user(curr_user, commit=True)
        await self._revoke_all_sessions(refresh_token, security)

        sentry_logger.info("User {user_id} account deactivated", user_id=user_id)

    async def reactivate_account(
        self,
        otp_service: OtpService,
        user_service: UserService,
        email_service: EmailService,
        reactivate: ReactivateAccount,
    ):
        self._email_service = email_service

        user: User | None = await user_service.get_existing_user(
            reactivate.email, is_active=False
        )

        if user:
            payload = await self._prepare_email(
                otp_service,
                OtpPurpose.ACCOUNT_REACTIVATION,
                user.email,
                user.id,
                OtpPurpose.ACCOUNT_REACTIVATION,
                commit=True,
            )
            await self._email_service.send_email(payload)

            sentry_logger.info(
                "Reactivation email sent for user {user_id}", user_id=user.id
            )
