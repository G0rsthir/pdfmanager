from __future__ import annotations

from enum import StrEnum
from typing import ClassVar
from uuid import UUID

from fastapi import HTTPException, status

InvalidCredentialsException = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Invalid credentials",
    headers={"WWW-Authenticate": "Bearer"},
)

InsufficientPermissionsException = HTTPException(
    status_code=status.HTTP_403_FORBIDDEN,
    detail="Insufficient permissions",
    headers={"WWW-Authenticate": "Bearer"},
)

InvalidBasicCredentialsException = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Invalid credentials",
    headers={"WWW-Authenticate": 'Basic realm="PDF Manager"'},
)


class DomainError(Exception):
    """
    Base class for all domain-level errors
    """

    pass


class ForbiddenActionError(DomainError):
    pass


class AuthenticationError(ForbiddenActionError):
    def __init__(self, msg: str, rule: DomainRule | None = None):
        super().__init__(msg)
        self.rule = rule


class InfrastructureError(Exception):
    """
    Base class for internal/system errors
    """

    pass


class DataIntegrityError(InfrastructureError):
    pass


class UnsupportedOperationError(InfrastructureError):
    pass


class ResourceLimitExceededError(InfrastructureError):
    pass


class ConfigurationError(InfrastructureError):
    pass


class ResourceNotFoundError(DomainError):
    resource: ClassVar[str]

    def __init__(self, identifier: UUID | str):
        self.identifier = str(identifier)
        super().__init__(f"{self.resource} not found: {self.identifier}")


class InsufficientPermissionError(ForbiddenActionError):
    def __init__(self, action: str, resource: str, identifier, user: UUID | None = None):
        self.action = action
        self.resource = resource
        self.identifier = str(identifier)
        self.user = user
        msg = f"Insufficient permissions to {action} {resource} with identifier {identifier}"
        super().__init__(msg)


class UserNotFoundError(ResourceNotFoundError):
    resource = "User"


class AuthProviderNotFoundError(ResourceNotFoundError):
    resource = "AuthProvider"


class RoleNotFoundError(ResourceNotFoundError):
    resource = "Role"


class SessionNotFoundError(ResourceNotFoundError):
    resource = "Session"


class CredentialProfileNotFoundError(ResourceNotFoundError):
    resource = "CredentialProfile"


class CollectionNotFoundError(ResourceNotFoundError):
    resource = "Collection"


class AnnotationNotFoundError(ResourceNotFoundError):
    resource = "Annotation"


class FolderNotFoundError(ResourceNotFoundError):
    resource = "Folder"


class LibraryFileNotFoundError(ResourceNotFoundError):
    resource = "LibraryFile"


class TagNotFoundError(ResourceNotFoundError):
    resource = "Tag"


class ThumbnailNotFoundError(ResourceNotFoundError):
    resource = "Thumbnail"


def _violation_note(rule: DomainRule, item: str | int | None) -> str:
    note = f"Domain rule violated: {rule}"
    return note if item is None else f"{note}, item {item!r}"


class InvalidActionError(DomainError):
    def __init__(self, msg: str, rule: DomainRule, item: str | int | None = None):
        self.rule = rule
        self.msg = msg
        self.item = item
        super().__init__(msg)
        self.add_note(_violation_note(rule, item))


class InvalidActionGroupError(InvalidActionError):
    def __init__(self, *errors: InvalidActionError):
        self.errors = errors
        super().__init__(msg="; ".join(error.msg for error in errors), rule=DomainRule.INVALID_ACTION_GROUP)
        for error in errors:
            self.add_note(_violation_note(error.rule, error.item))


class OAuthError(Exception):
    def __init__(
        self,
        description: str,
    ):

        self.description = description
        super().__init__(self.description)


class DomainRule(StrEnum):
    """
    The domain rules that can refuse an action, by area
    """

    # Identity
    ACCOUNT_DISABLED = "account_disabled"
    INVALID_PROVIDER_CONFIGURATION = "invalid_provider_configuration"
    PASSWORD_CONFIRM_TOO_SHORT = "password_confirm_too_short"
    PASSWORD_TOO_SHORT = "password_too_short"
    PASSWORDS_DO_NOT_MATCH = "passwords_do_not_match"
    EMAIL_ALREADY_IN_USE = "email_already_in_use"
    INVALID_OLD_PASSWORD = "invalid_old_password"
    PROVIDER_NAME_ALREADY_IN_USE = "provider_name_already_in_use"
    INITIAL_USER_ALREADY_CREATED = "initial_user_already_created"
    EXTERNAL_USER_DETAILS_UPDATE_FORBIDDEN = "external_user_details_update_forbidden"
    ACCOUNT_DOES_NOT_SUPPORT_LOCAL_AUTHENTICATION = "account_does_not_support_local_authentication"
    SELF_ACCOUNT_DELETION_FORBIDDEN = "self_account_deletion_forbidden"
    LAST_ADMIN_ACCOUNT_DISABLE_FORBIDDEN = "last_admin_account_disable_forbidden"

    # Personal API keys
    SCOPE_NOT_GRANTED_TO_USER = "scope_not_granted_to_user"

    # Library: collections
    COLLECTION_PARENT_SELF = "collection_parent_self"
    COLLECTION_PARENT_DESCENDANT = "collection_parent_descendant"
    COLLECTION_PARENT_MUST_BE_GROUP = "collection_parent_must_be_group"
    COLLECTION_ROOT_OWNER_ONLY = "collection_root_owner_only"
    COLLECTION_MOVE_SHARED_ROOT = "collection_move_shared_root"
    MOVE_CROSS_OWNER = "move_cross_owner"

    # Library: files and annotations
    FILE_COLLECTION_MUST_BE_FOLDER = "file_collection_must_be_folder"
    UPLOAD_PDF_ONLY = "upload_pdf_only"
    FILE_ANNOTATION_MISMATCH = "file_annotation_mismatch"
    NOTE_BODY_REQUIRED = "note_body_required"

    # Library: permissions
    PERMISSION_ASSIGNMENT_MISMATCH = "permission_assignment_mismatch"
    DELETE_OWNER_PERMISSION = "delete_owner_permission"
    UPDATE_OWNER_PERMISSION = "update_owner_permission"
    INVITE_USER_NOT_FOUND = "invite_user_not_found"
    INVITE_SELF = "invite_self"
    INVITE_OWNER = "invite_owner"

    # Other
    INVALID_ACTION_GROUP = "invalid_action_group"
