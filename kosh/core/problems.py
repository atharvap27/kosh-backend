"""Errors that a person may read on the screen. They leave the server as RFC 9457 "problem" documents."""

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException

log = structlog.get_logger("kosh")


class Problem(Exception):
    """`detail` is shown to the person, so it is a plain sentence. `code` is for the app."""

    # What else the app needs to know, such as what a manager has to agree to.
    more: dict[str, object] | None = None

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


def refused(detail: str) -> Problem:
    """Something that the rules do not allow now, such as a mobile number that someone else has."""
    return Problem(409, "refused", detail)


def not_found(what: str) -> Problem:
    return Problem(404, "not-found", f"{what} is not there any more.")


def signed_out() -> Problem:
    return Problem(401, "signed-out", "Sign in again.")


def not_allowed() -> Problem:
    return Problem(403, "not-allowed", "You may not do this. Ask the owner.")


def too_many(detail: str) -> Problem:
    return Problem(429, "too-many", detail)


def _answer(status: int, code: str, detail: str, more: dict[str, object] | None = None) -> JSONResponse:
    content = {"status": status, "code": code, "detail": detail, **(more or {})}
    return JSONResponse(content, status, media_type="application/problem+json")


def answer_to(problem: Problem) -> JSONResponse:
    return _answer(problem.status, problem.code, problem.detail, problem.more)


async def _problem(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, Problem)  # noqa: S101
    return answer_to(error)


async def _wrong_input(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)  # noqa: S101
    # Only the names of the fields: the values may hold a PIN or a mobile number.
    fields = [".".join(str(part) for part in each["loc"]) for each in error.errors()]
    log.info("wrong input", path=request.url.path, fields=fields)
    return _answer(422, "wrong-input", "Kosh did not understand this. Check what you typed.")


async def _http_error(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, HTTPException)  # noqa: S101
    return _answer(error.status_code, "http", str(error.detail))


async def _database_refused(request: Request, error: Exception) -> JSONResponse:
    """The wall between restaurants: someone sent an ID that belongs to another one."""
    if getattr(getattr(error, "orig", None), "sqlstate", None) != "42501":
        return await _crash(request, error)
    log.warning("wall", path=request.url.path)
    return answer_to(not_found("This"))


async def _crash(request: Request, error: Exception) -> JSONResponse:
    log.error("crash", path=request.url.path, exc_info=error)
    return _answer(500, "crash", "Something went wrong in Kosh. Try again.")


def install_problem_answers(app: FastAPI) -> None:
    app.add_exception_handler(Problem, _problem)
    app.add_exception_handler(RequestValidationError, _wrong_input)
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(DBAPIError, _database_refused)
    app.add_exception_handler(Exception, _crash)
