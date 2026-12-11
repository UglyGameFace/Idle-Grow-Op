import os
from collections.abc import Mapping

from neon_scoped_backend import NeonScopedBackend
from scoped_database import ScopedDatabaseManager


IDLE_PERSISTENCE_BACKEND_ENV = "IDLE_PERSISTENCE_BACKEND"
IDLE_NEON_DATABASE_URL_ENV = "IDLE_NEON_DATABASE_URL"


class PersistenceConfigurationError(RuntimeError):
    """Raised when required server-side persistence settings are missing."""


def _required_env(environ: Mapping[str, str], name: str) -> str:
    value = str(environ.get(name, "")).strip()
    if not value:
        raise PersistenceConfigurationError(f"{name} is required")
    return value


async def build_scoped_database(
    *,
    environ: Mapping[str, str] | None = None,
    flush_interval: float = 10,
) -> ScopedDatabaseManager:
    """Build, verify, and start the production scoped database manager.

    Idle Grow persists only to its dedicated Neon PostgreSQL database,
    selected through the dedicated ``IDLE_NEON_DATABASE_URL`` setting so
    other bots cannot accidentally supply database credentials. Neon is
    the sole backend: there is no cross-provider fallback, and any
    other ``IDLE_PERSISTENCE_BACKEND`` value is a configuration error.
    """

    env = environ if environ is not None else os.environ
    selected = str(env.get(IDLE_PERSISTENCE_BACKEND_ENV, "neon")).lower().strip()
    if selected != "neon":
        raise PersistenceConfigurationError(
            "IDLE_PERSISTENCE_BACKEND must be 'neon'"
        )
    backend = NeonScopedBackend(_required_env(env, IDLE_NEON_DATABASE_URL_ENV))
    await backend.start()

    try:
        # Fail closed before anything can serve: if another live process
        # already holds the single-instance lock, startup aborts here —
        # before schema use, command sync, or any background loop.
        await backend.acquire_single_instance_lock()
        await backend.verify_schema()
        manager = ScopedDatabaseManager(backend, flush_interval=flush_interval)
        await manager.start()
        return manager
    except Exception:
        close = getattr(backend, "close", None)
        if callable(close):
            await close()
        raise
