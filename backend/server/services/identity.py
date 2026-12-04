from uuid import UUID

from pydantic import SecretStr

from server.const import AuthProviderTypesEnum, RolesEnum
from server.exceptions import ConfigurationError, DomainRule, InvalidActionError
from server.models import ORMAuthProviderOidc, ORMUser
from server.repositories import AuthProviderRepository, RoleRepository, UserRepository
from server.schemas.identity import (
    AuthProviderOidcCreateRequest,
    AuthProviderOidcUpdateRequest,
    OidcGroupRule,
    SetupUser,
    UserCreateRequest,
    UserUpdateRequest,
)
from server.security.password import BcryptPasswordHasher

MIN_PASSWORD_LENGTH = 3


def validate_passwords(password: SecretStr, confirm: SecretStr):
    """
    Check a new password

    Raises:
        InvalidActionError: If a password is too short, or differ
    """
    too_short = f"Password must be at least {MIN_PASSWORD_LENGTH} characters long"
    if len(password.get_secret_value()) < MIN_PASSWORD_LENGTH:
        raise InvalidActionError(msg=too_short, rule=DomainRule.PASSWORD_TOO_SHORT)
    if len(confirm.get_secret_value()) < MIN_PASSWORD_LENGTH:
        raise InvalidActionError(msg=too_short, rule=DomainRule.PASSWORD_CONFIRM_TOO_SHORT)
    if password != confirm:
        raise InvalidActionError(msg="Passwords do not match", rule=DomainRule.PASSWORDS_DO_NOT_MATCH)


class IdentityService:
    def __init__(
        self,
        user_repo: UserRepository,
        role_repo: RoleRepository,
        provider_repo: AuthProviderRepository,
    ):
        self.password_hasher = BcryptPasswordHasher()
        self.user_repo = user_repo
        self.role_repo = role_repo
        self.provider_repo = provider_repo

    async def create_initial_user(self, data: SetupUser):
        if await self.user_repo.is_initial_user_exists():
            raise InvalidActionError(msg="Initial user already created", rule=DomainRule.INITIAL_USER_ALREADY_CREATED)

        role = await self.role_repo.get_by_name(role_name=RolesEnum.ADMIN)
        provider = await self.provider_repo.get_by_name(provider_name=AuthProviderTypesEnum.LOCAL)

        if role is None:
            raise ConfigurationError(f'Role "{RolesEnum.ADMIN}" not found')

        if provider is None:
            raise ConfigurationError(f'Auth provider "{AuthProviderTypesEnum.LOCAL}" not found')

        validate_passwords(data.password, data.password_confirm)

        password_hash = self.password_hasher.hash(data.password.get_secret_value())

        new_user = ORMUser(
            name=data.name,
            email=data.email,
            password_hash=password_hash,
            auth_provider_id=provider.id,
            role_id=role.id,
        )

        self.user_repo.create(new_user)
        await self.user_repo.commit()

    async def patch_local_user_details(self, user_id: UUID, name: str | None = None, email: str | None = None):
        user = await self.user_repo.get_by_id(user_id)

        if user.is_external:
            raise InvalidActionError(
                rule=DomainRule.EXTERNAL_USER_DETAILS_UPDATE_FORBIDDEN,
                msg="You cannot update details of an external user",
            )

        if name is not None:
            user.name = name

        if email is not None:
            user_wth_same_email = await self.user_repo.get_by_email(email=email)
            if user_wth_same_email and user_wth_same_email.id != user_id:
                raise InvalidActionError(rule=DomainRule.EMAIL_ALREADY_IN_USE, msg="Email is already in use")
            user.email = email

        await self.user_repo.commit()

    async def change_user_password(
        self, user_id: UUID, password_old: SecretStr, password_new: SecretStr, password_confirm: SecretStr
    ):
        user = await self.user_repo.get_by_id(user_id)

        if not user.can_authenticate_by_local_password():
            raise InvalidActionError(
                rule=DomainRule.ACCOUNT_DOES_NOT_SUPPORT_LOCAL_AUTHENTICATION,
                msg="User account is disabled or does not support local authentication",
            )

        is_valid = self.password_hasher.verify(password_old.get_secret_value(), user.password_hash)

        if not is_valid:
            raise InvalidActionError(rule=DomainRule.INVALID_OLD_PASSWORD, msg="Invalid current password")

        validate_passwords(password_new, password_confirm)

        user.password_hash = self.password_hasher.hash(password_new.get_secret_value())
        await self.user_repo.commit()

    async def reset_user_password(self, user_id: UUID, password: SecretStr, password_confirm: SecretStr):
        user = await self.user_repo.get_by_id(user_id)

        if not user.can_authenticate_by_local_password():
            raise InvalidActionError(
                rule=DomainRule.ACCOUNT_DOES_NOT_SUPPORT_LOCAL_AUTHENTICATION,
                msg="User account is disabled or does not support local authentication",
            )

        validate_passwords(password, password_confirm)

        user.password_hash = self.password_hasher.hash(password.get_secret_value())
        await self.user_repo.commit()

    async def delete_user(self, request_user_id: UUID, user_id: UUID):
        if user_id == request_user_id:
            raise InvalidActionError(
                "You cannot delete your own account", rule=DomainRule.SELF_ACCOUNT_DELETION_FORBIDDEN
            )
        user = await self.user_repo.get_by_id(user_id)
        await self.user_repo.delete(user)
        await self.user_repo.commit()

    async def create_local_user(self, data: UserCreateRequest):

        is_email_in_use = await self.user_repo.get_by_email(email=data.email)
        if is_email_in_use is not None:
            raise InvalidActionError(rule=DomainRule.EMAIL_ALREADY_IN_USE, msg="Email is already in use")

        role = await self.role_repo.get_by_id(data.role_id)
        provider = await self.provider_repo.get_by_name(provider_name=AuthProviderTypesEnum.LOCAL)

        if provider is None:
            raise ConfigurationError(f'Auth provider "{AuthProviderTypesEnum.LOCAL}" not found')

        validate_passwords(data.password, data.password_confirm)

        password_hash = self.password_hasher.hash(data.password.get_secret_value())

        new_user = ORMUser(
            name=data.name,
            email=data.email,
            password_hash=password_hash,
            auth_provider_id=provider.id,
            role_id=role.id,
            is_enabled=data.is_enabled,
        )

        self.user_repo.create(new_user)
        await self.user_repo.commit()

    async def update_user(self, user_id: UUID, data: UserUpdateRequest):
        user = await self.user_repo.get_by_id(user_id)

        is_email_in_use = await self.user_repo.get_by_email(email=data.email)
        if is_email_in_use and is_email_in_use.id != user_id:
            raise InvalidActionError(rule=DomainRule.EMAIL_ALREADY_IN_USE, msg="Email is already in use")

        if user.is_external:
            raise InvalidActionError(
                rule=DomainRule.EXTERNAL_USER_DETAILS_UPDATE_FORBIDDEN,
                msg="You cannot update details of an external user",
            )

        if not data.is_enabled:
            # Check if we are trying to disable the last admin account
            current_role = await self.role_repo.get_by_id(user.role_id)
            if current_role.name == RolesEnum.ADMIN:
                count = await self.user_repo.count_by_role_id(role_id=current_role.id, only_enabled=True)
                if count == 1:
                    raise InvalidActionError(
                        rule=DomainRule.LAST_ADMIN_ACCOUNT_DISABLE_FORBIDDEN,
                        msg="You cannot disable the last admin account",
                    )

        role = await self.role_repo.get_by_id(data.role_id)

        user.name = data.name
        user.email = data.email
        user.role_id = role.id
        user.is_enabled = data.is_enabled
        await self.user_repo.commit()

    async def create_oidc_provider(self, data: AuthProviderOidcCreateRequest):
        """
        Creates an empty OIDC provider.

        We need to create empty provider first, because OIDC configuration can be tricky and we want to allow users to fill in correct data before enabling the provider.
        """
        provider = await self.provider_repo.get_by_name(provider_name=data.name)
        if provider is not None:
            raise InvalidActionError(
                rule=DomainRule.PROVIDER_NAME_ALREADY_IN_USE, msg="Auth provider name is already in use"
            )
        roles = await self.role_repo.get_list()

        # Future: In future replace with proper implementation
        default_rules = [OidcGroupRule(group=f"PDF_{role.name}", role_id=role.id).model_dump() for role in roles]

        new_provider = ORMAuthProviderOidc(
            name=data.name,
            entity_type=AuthProviderTypesEnum.OIDC,
            is_enabled=False,
            client_id="",
            client_secret="",
            auto_discovery_url="",
            group_claim_name="groups",
            additional_scopes="",
            auto_login=False,
            group_claim_rules=default_rules,
        )

        self.provider_repo.create(new_provider)
        await self.provider_repo.commit()

    async def update_oidc_provider(self, provider_id: UUID, data: AuthProviderOidcUpdateRequest):
        provider = await self.provider_repo.get_oidc_by_id(provider_id)

        provider_with_same_name = await self.provider_repo.get_by_name(provider_name=data.name)
        if provider_with_same_name and provider_with_same_name.id != provider_id:
            raise InvalidActionError(
                rule=DomainRule.PROVIDER_NAME_ALREADY_IN_USE, msg="Auth provider name is already in use"
            )
        if data.client_secret.get_secret_value() != "" and not data.client_secret.get_secret_value().startswith("****"):
            provider.client_secret = data.client_secret.get_secret_value()

        provider.name = data.name
        provider.is_enabled = data.is_enabled
        provider.client_id = data.client_id
        provider.auto_discovery_url = str(data.auto_discovery_url)
        provider.group_claim_name = data.group_claim_name
        provider.additional_scopes = data.additional_scopes
        provider.auto_login = data.auto_login
        provider.group_claim_rules = [rule.model_dump() for rule in data.group_claim_rules]

        if data.auto_login is True:
            if not provider.is_valid:
                raise InvalidActionError(
                    rule=DomainRule.INVALID_PROVIDER_CONFIGURATION,
                    msg="Provider configuration is invalid. Please fill in all required fields before enabling auto login",
                )

            # Only one provider can have auto_login enabled, so we need to disable it for all other providers
            await self.provider_repo.disable_auto_login_for_all_providers(except_provider_id=provider_id)

        await self.provider_repo.commit()
