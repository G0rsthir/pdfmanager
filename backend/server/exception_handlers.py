from collections.abc import Callable, Coroutine
from typing import Any, Union

from fastapi import Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from server.exceptions import (
    AuthenticationError,
    DomainError,
    ForbiddenActionError,
    InvalidActionError,
    ResourceNotFoundError,
)


async def authentication_handler(request: Request, exc: AuthenticationError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED, content=jsonable_encoder({"detail": "Invalid username or password"})
    )


async def forbidden_action_handler(request: Request, exc: ForbiddenActionError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content=jsonable_encoder({"detail": str(exc)}))


async def resource_not_found_handler(request: Request, exc: ResourceNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content=jsonable_encoder({"detail": str(exc)}))


async def invalid_action_error_handler(request: Request, exc: InvalidActionError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST, content=jsonable_encoder({"detail": str(exc), "type": exc.rule})
    )


async def domain_error_handler(request: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, content=jsonable_encoder({"detail": str(exc)})
    )


# Custom exception handlers
exception_handlers: dict[Union[int, type[Exception]], Callable[[Request, Any], Coroutine[Any, Any, Response]]] = {
    AuthenticationError: authentication_handler,
    ForbiddenActionError: forbidden_action_handler,
    InvalidActionError: invalid_action_error_handler,
    ResourceNotFoundError: resource_not_found_handler,
    DomainError: domain_error_handler,
}
