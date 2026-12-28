"""Close the temporary files of a multipart request after its response."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

_FORMS = "stackemic.upload_forms"


def close_after_response(request: Any, form: Any) -> None:
    """Let the route of ``request`` close the uploads of ``form`` when its response ended.

    A request that no Stackemic route serves keeps its uploads open: its caller closes them.
    """

    forms = request.scope.get(_FORMS)
    if forms is not None:
        forms.append(form)


class UploadCleanup:
    """An ASGI application that closes the uploads of a request after ``app`` sent the response.

    A streamed response can read its upload until the last item, so the handler that parsed the
    form returns too early to close it.
    """

    def __init__(self, app: Callable[..., Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        forms: list[Any] = []
        scope[_FORMS] = forms
        try:
            await self.app(scope, receive, send)
        finally:
            for form in forms:
                await form.close()


__all__ = ["UploadCleanup", "close_after_response"]
