"""Unify employee profiles with optional tenant user accounts."""

import uuid

import sqlalchemy as sa

from alembic import op

revision = "0026_employee_user_management"
down_revision = "0025_tenant_subscription_plan"
branch_labels = None
depends_on = None


def _staff_number(value: object) -> str:
    return f"EMP-{str(value).replace('-', '')[:8].upper()}"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("employees"):
        return
    columns = {column["name"] for column in inspector.get_columns("employees")}
    added_employee_number = "employee_number" not in columns
    with op.batch_alter_table("employees") as batch:
        if "user_id" not in columns:
            batch.add_column(sa.Column("user_id", sa.Uuid(), nullable=True))
            batch.create_foreign_key("fk_employees_user", "users", ["user_id"], ["id"])
            batch.create_index("ix_employees_user_id", ["user_id"])
        if "supervisor_id" not in columns:
            batch.add_column(sa.Column("supervisor_id", sa.Uuid(), nullable=True))
            batch.create_foreign_key(
                "fk_employees_supervisor", "employees", ["supervisor_id"], ["id"]
            )
            batch.create_index("ix_employees_supervisor_id", ["supervisor_id"])
        if "employee_number" not in columns:
            batch.add_column(sa.Column("employee_number", sa.String(length=40), nullable=True))
        if "phone" not in columns:
            batch.add_column(sa.Column("phone", sa.String(length=50), nullable=True))
        if "job_title" not in columns:
            batch.add_column(sa.Column("job_title", sa.String(length=120), nullable=True))
        if "department" not in columns:
            batch.add_column(sa.Column("department", sa.String(length=120), nullable=True))
        if "hire_date" not in columns:
            batch.add_column(sa.Column("hire_date", sa.Date(), nullable=True))
        if "employment_status" not in columns:
            batch.add_column(
                sa.Column(
                    "employment_status",
                    sa.String(length=20),
                    nullable=False,
                    server_default="active",
                )
            )

    employees = sa.table(
        "employees",
        sa.column("id", sa.Uuid()),
        sa.column("tenant_id", sa.Uuid()),
        sa.column("user_id", sa.Uuid()),
        sa.column("employee_number", sa.String()),
        sa.column("name", sa.String()),
        sa.column("email", sa.String()),
        sa.column("role", sa.String()),
        sa.column("active", sa.Boolean()),
        sa.column("employment_status", sa.String()),
    )
    rows = (
        bind.execute(
            sa.select(
                employees.c.id,
                employees.c.tenant_id,
                employees.c.user_id,
                employees.c.employee_number,
                employees.c.email,
                employees.c.active,
            )
        )
        .mappings()
        .all()
    )
    used_numbers: dict[object, set[str]] = {}
    for row in rows:
        tenant_numbers = used_numbers.setdefault(row["tenant_id"], set())
        number = (row["employee_number"] or "").upper()
        if not number or number in tenant_numbers:
            number = _staff_number(row["id"])
            suffix = 1
            candidate = number
            while candidate in tenant_numbers:
                suffix += 1
                candidate = f"{number}-{suffix}"
            number = candidate
        tenant_numbers.add(number)
        values: dict[str, object] = {"employee_number": number}
        if not row["active"]:
            values["employment_status"] = "suspended"
        op.execute(employees.update().where(employees.c.id == row["id"]).values(**values))

    # Existing logins receive an employee profile, while pre-existing employee
    # records with the same tenant email are linked in place.  Nothing is
    # deleted, so sales and cash-session history continue to point to the same
    # employee IDs.
    user_rows = (
        bind.execute(
            sa.text("""
        SELECT membership.tenant_id, membership.user_id, membership.role,
               membership.active AS membership_active, user_record.email, user_record.full_name
        FROM tenant_memberships AS membership
        JOIN users AS user_record ON user_record.id = membership.user_id
    """)
        )
        .mappings()
        .all()
    )
    current_rows = (
        bind.execute(
            sa.select(
                employees.c.id,
                employees.c.tenant_id,
                employees.c.user_id,
                employees.c.email,
            )
        )
        .mappings()
        .all()
    )
    by_email = {(row["tenant_id"], row["email"].lower()): row for row in current_rows}
    by_user = {(row["tenant_id"], row["user_id"]): row for row in current_rows if row["user_id"]}
    for member in user_rows:
        key = (member["tenant_id"], member["user_id"])
        if key in by_user:
            continue
        employee = by_email.get((member["tenant_id"], member["email"].lower()))
        if employee:
            op.execute(
                employees.update()
                .where(employees.c.id == employee["id"])
                .values(user_id=member["user_id"])
            )
            by_user[key] = employee
            continue
        employee_id = uuid.uuid4()
        number = _staff_number(employee_id)
        tenant_numbers = used_numbers.setdefault(member["tenant_id"], set())
        while number in tenant_numbers:
            number = f"EMP-{uuid.uuid4().hex[:8].upper()}"
        tenant_numbers.add(number)
        values = {
            "id": employee_id,
            "tenant_id": member["tenant_id"],
            "user_id": member["user_id"],
            "employee_number": number,
            "name": member["full_name"],
            "email": member["email"].lower(),
            "role": member["role"],
            "active": bool(member["membership_active"]),
            "employment_status": "active" if member["membership_active"] else "suspended",
        }
        op.execute(employees.insert().values(**values))

    inspector = sa.inspect(bind)
    constraints = {item["name"] for item in inspector.get_unique_constraints("employees")}
    with op.batch_alter_table("employees") as batch:
        if added_employee_number:
            batch.alter_column("employee_number", nullable=False)
        if "uq_employees_tenant_number" not in constraints:
            batch.create_unique_constraint(
                "uq_employees_tenant_number", ["tenant_id", "employee_number"]
            )
        if "uq_employees_tenant_user" not in constraints:
            batch.create_unique_constraint("uq_employees_tenant_user", ["tenant_id", "user_id"])


def downgrade() -> None:
    with op.batch_alter_table("employees") as batch:
        batch.drop_constraint("uq_employees_tenant_user", type_="unique")
        batch.drop_constraint("uq_employees_tenant_number", type_="unique")
        batch.drop_index("ix_employees_supervisor_id")
        batch.drop_constraint("fk_employees_supervisor", type_="foreignkey")
        batch.drop_column("employment_status")
        batch.drop_column("hire_date")
        batch.drop_column("department")
        batch.drop_column("job_title")
        batch.drop_column("phone")
        batch.drop_column("employee_number")
        batch.drop_index("ix_employees_user_id")
        batch.drop_constraint("fk_employees_user", type_="foreignkey")
        batch.drop_column("supervisor_id")
        batch.drop_column("user_id")
