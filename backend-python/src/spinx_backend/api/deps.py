"""FastAPI dependencies that expose the :class:`Runtime`."""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import Depends, Request

from spinx_backend.runtime import Runtime


def get_runtime(request: Request) -> Runtime:
    return cast(Runtime, request.app.state.runtime)


RuntimeDep = Annotated[Runtime, Depends(get_runtime)]
