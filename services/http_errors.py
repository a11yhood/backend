"""Server-side error helpers.

Raise these instead of putting an exception's text in an HTTPException detail:
the real error is logged for us, and the client gets only a fixed message.
"""

import logging

from fastapi import HTTPException

logger = logging.getLogger(__name__)


def server_error(message: str, exc: BaseException | None = None, status_code: int = 500) -> HTTPException:
    """Log `exc` (with traceback) and return an HTTPException that carries only `message`."""
    logger.error("%s", message, exc_info=exc)
    return HTTPException(status_code=status_code, detail=message)
