# Frontend authorization contract

After login, call `GET /api/v1/auth/me/authorization` with the bearer access token.

The response contains:

- `permissions`: permission codes that are safe to use for coarse menu visibility.
- `denied_permissions`: unconditional deny rules that must remain hidden.
- `policies`: the complete allow/deny ABAC policy set, including conditions.
- `role`, `role_id`, `branch_ids`, and actor/membership attributes.

Use permission codes—not role names—for menu decisions. For example, show the inventory menu when `inventory.read` is present and the pharmacy dispensing action when `pharmacy.dispense` is present.

The frontend is only a presentation layer. Every API mutation and protected read still performs server-side RBAC/ABAC authorization. Conditional policies involving a branch, resource, request value, controlled medicine, or approval state must be rechecked by the backend and must not be trusted from a client-side decision.

Refresh this context after login, tenant switching, token refresh, and membership/role changes. Hide unauthorized navigation, but handle a `403` response gracefully because permissions can change while a session is active.
