from collections.abc import Mapping
from typing import NoReturn

from fastapi.exceptions import RequestValidationError

from server.exceptions import DomainRule, InvalidActionError, InvalidActionGroupError

type FieldRules = Mapping[DomainRule, str | tuple[str, ...]]


def raise_as_field_error(e: InvalidActionError, field_rules: FieldRules) -> NoReturn:
    errors = e.errors if isinstance(e, InvalidActionGroupError) else (e,)
    field_errors: list[dict[str, object]] = []
    for error in errors:
        fields = _fields_for(error, field_rules)
        if not fields:
            raise e
        field_errors.extend(_field_error(field, error) for field in fields)
    raise RequestValidationError(field_errors) from e


def _field_error(field: str, error: InvalidActionError) -> dict[str, object]:
    return {"type": error.rule, "loc": ("body", *field.split(".")), "msg": error.msg}


def _fields_for(error: InvalidActionError, field_rules: FieldRules) -> tuple[str, ...]:

    fields = field_rules.get(error.rule, ())
    if isinstance(fields, str):
        fields = (fields,)
    if error.item is None and any("{item}" in field for field in fields):
        return ()
    return tuple(field.format(item=error.item) for field in fields)


def password_field_rules(
    password: str = "password", confirm: str = "password_confirm"
) -> dict[DomainRule, str | tuple[str, ...]]:
    return {
        DomainRule.PASSWORD_TOO_SHORT: password,
        DomainRule.PASSWORD_CONFIRM_TOO_SHORT: confirm,
        DomainRule.PASSWORDS_DO_NOT_MATCH: (password, confirm),
    }
