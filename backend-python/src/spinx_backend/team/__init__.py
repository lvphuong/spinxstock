"""The optional team server (ADR 0011, docs/team-server.md).

Nothing in this package runs unless the user signed in: :meth:`Runtime.team` is ``None`` and every
hook elsewhere returns at once. Signed in, a server that does not answer costs at most one
connect timeout (circuit breaker in :mod:`.client`) and the app carries on with local data.
"""
