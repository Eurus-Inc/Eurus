"""The shared chassis of the AI plane (decision 0015): settings, logs, errors, ids, tenant context, database,
key cache, token checks, permissions, outbox, migrations, outbound HTTP, thread and process pools, health and shutdown.

Modules import from the chassis; the chassis never imports a module (except the module list for readiness details).
"""
