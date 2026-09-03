# Security, privacy, and operational controls

This project provides technical controls; it is not a regulatory certification. The operator must complete a jurisdiction-specific review before processing real patient, medicine, or financial data.

## Required production controls

- Set a strong `JWT_SECRET` and a separate `MFA_ENCRYPTION_KEY`; do not use development defaults.
- Set `AUTO_CREATE_SCHEMA=false` and deploy migrations through Alembic.
- Use PostgreSQL over TLS, encrypted backups, secret-manager supplied credentials, and least-privilege database roles.
- Set `REDIS_URL` for shared rate limiting when running more than one API instance.
- Set `ALLOWED_HOSTS`, `METRICS_TOKEN`, and the production CORS policy at the edge.
- Restrict clinical access by role and purpose; review `clinical_access_events` and `audit_events` regularly.
- Define retention, deletion, legal hold, breach response, subject-access, correction, and consent procedures with the privacy officer.
- Run `scripts/verify_backup.sh` for every backup artifact and perform periodic restore drills into an isolated PostgreSQL database.

## Security review checklist

- [ ] Threat model and tenant-isolation review completed.
- [ ] Dependency, container, and secret scans completed.
- [ ] MFA, password reset, session rotation, lockout, and authorization tests completed.
- [ ] PostgreSQL migration and rollback test completed.
- [ ] Backup restore and disaster-recovery recovery-time objective tested.
- [ ] Clinical least-privilege and audit-log review approved by the responsible officer.
- [ ] Penetration test and external security review completed before production launch.
