import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Branch, Employee
from app.services.audit import audit


def employee_number() -> str:
    """Create a stable human-readable staff number without a counter race."""
    return f"EMP-{uuid.uuid4().hex[:8].upper()}"


def _json_value(value: Any) -> Any:
    """Convert SQL/Pydantic values used in audit JSON into plain JSON values."""
    if isinstance(value, uuid.UUID):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


async def _validate_branch(
    db: AsyncSession, tenant_id: uuid.UUID, branch_id: Any
) -> uuid.UUID | None:
    if not branch_id:
        return None
    normalized = uuid.UUID(str(branch_id))
    branch = await db.scalar(
        select(Branch).where(
            Branch.id == normalized, Branch.tenant_id == tenant_id, Branch.active.is_(True)
        )
    )
    if not branch:
        raise ValueError("branch is not available")
    return normalized


async def _validate_supervisor(
    db: AsyncSession, tenant_id: uuid.UUID, supervisor_id: Any, employee_id: uuid.UUID | None = None
) -> uuid.UUID | None:
    if not supervisor_id:
        return None
    normalized = uuid.UUID(str(supervisor_id))
    if employee_id and normalized == employee_id:
        raise ValueError("an employee cannot be their own supervisor")
    supervisor = await db.scalar(
        select(Employee).where(
            Employee.id == normalized,
            Employee.tenant_id == tenant_id,
            Employee.employment_status.not_in(["terminated"]),
        )
    )
    if not supervisor:
        raise ValueError("supervisor is not available")
    return normalized


async def create_employee(
    db: AsyncSession, tenant_id: uuid.UUID, payload: dict[str, Any], device_id: str
) -> Employee:
    email = payload["email"].lower()
    if await db.scalar(
        select(Employee).where(Employee.tenant_id == tenant_id, Employee.email == email)
    ):
        raise ValueError("employee email already exists")
    branch_id = await _validate_branch(db, tenant_id, payload.get("branch_id"))
    supervisor_id = await _validate_supervisor(db, tenant_id, payload.get("supervisor_id"))
    staff_number = (payload.get("employee_number") or employee_number()).strip().upper()
    if await db.scalar(
        select(Employee).where(
            Employee.tenant_id == tenant_id, Employee.employee_number == staff_number
        )
    ):
        raise ValueError("employee number already exists")
    status = payload.get("employment_status", "active")
    employee = Employee(
        tenant_id=tenant_id,
        name=payload["name"],
        email=email,
        role=payload.get("role", "cashier"),
        branch_id=branch_id,
        supervisor_id=supervisor_id,
        employee_number=staff_number,
        phone=payload.get("phone"),
        job_title=payload.get("job_title"),
        department=payload.get("department"),
        hire_date=payload.get("hire_date"),
        employment_status=status,
        active=status not in {"suspended", "terminated"},
    )
    db.add(employee)
    await db.flush()
    await audit(
        db,
        tenant_id,
        "employee.created",
        "employee",
        str(employee.id),
        {
            "employee_number": employee.employee_number,
            "name": employee.name,
            "email": employee.email,
            "role": employee.role,
            "job_title": employee.job_title,
            "employment_status": employee.employment_status,
        },
        device_id,
    )
    return employee


async def update_employee(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee: Employee,
    payload: dict[str, Any],
    device_id: str,
) -> Employee:
    before = {
        "name": employee.name,
        "email": employee.email,
        "role": employee.role,
        "branch_id": str(employee.branch_id) if employee.branch_id else None,
        "supervisor_id": str(employee.supervisor_id) if employee.supervisor_id else None,
        "phone": employee.phone,
        "job_title": employee.job_title,
        "department": employee.department,
        "hire_date": employee.hire_date.isoformat() if employee.hire_date else None,
        "employment_status": employee.employment_status,
        "active": employee.active,
    }
    if "email" in payload and payload["email"] is not None:
        normalized_email = payload["email"].lower()
        duplicate = await db.scalar(
            select(Employee).where(
                Employee.tenant_id == tenant_id,
                Employee.email == normalized_email,
                Employee.id != employee.id,
            )
        )
        if duplicate:
            raise ValueError("employee email already exists")
        payload["email"] = normalized_email
    if "branch_id" in payload:
        payload["branch_id"] = await _validate_branch(db, tenant_id, payload["branch_id"])
    if "supervisor_id" in payload:
        payload["supervisor_id"] = await _validate_supervisor(
            db, tenant_id, payload["supervisor_id"], employee.id
        )
    if "employment_status" in payload and payload["employment_status"] is not None:
        payload["active"] = payload["employment_status"] not in {"suspended", "terminated"}
    elif "active" in payload and payload["active"] is not None:
        payload["employment_status"] = "active" if payload["active"] else "suspended"
    for key, value in payload.items():
        setattr(employee, key, value)
    await audit(
        db,
        tenant_id,
        "employee.updated",
        "employee",
        str(employee.id),
        {
            "after": {
                key: _json_value(value)
                for key, value in payload.items()
            },
        },
        device_id,
        before=before,
    )
    return employee
