import uuid
from contextvars import ContextVar

request_id_context: ContextVar[str] = ContextVar("request_id", default="")
audit_actor_context: ContextVar[uuid.UUID | None] = ContextVar("audit_actor", default=None)


def new_request_id(value: str | None = None) -> str:
    request_id = value or str(uuid.uuid4())
    request_id_context.set(request_id)
    return request_id


def current_request_id() -> str:
    return request_id_context.get()


def set_audit_actor(user_id: uuid.UUID | None) -> None:
    """Bind the authenticated user to audit events created in this request."""
    audit_actor_context.set(user_id)


def current_audit_actor() -> uuid.UUID | None:
    return audit_actor_context.get()


def clear_audit_context() -> None:
    audit_actor_context.set(None)
