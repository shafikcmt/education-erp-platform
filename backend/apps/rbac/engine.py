"""Scope-aware permission engine with pluggable sources (Phase 2 plan §4.4; ADR-032).

``has_perm(actor, code, target=...)`` unions the grants of every configured
:class:`PermissionSource` for the target scope. Phase 2 configures ``SelfServiceSource`` and
``PlatformRoleSource``; Phase 3 appends ``TenantMembershipSource`` and ``SupportSessionSource``
in ``settings.RBAC_PERMISSION_SOURCES``. Views and services don't change.

Rules:
* Default deny. Unknown codes raise :class:`UnknownPermissionError` (a programming error).
* Platform grants apply **only** to platform targets (``tenant_id is None``): a Super Admin has
  no implicit tenant-data access (owner requirement 4).
* Tenant grants (Phase 3) apply only where the assignment scope **covers** the target
  (tenant ⊇ institution ⊇ campus; never sideways): see :meth:`ScopeGrant.covers`.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils.module_loading import import_string

if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractBaseUser, AnonymousUser


class UnknownPermissionError(LookupError):
    """The permission code is not registered (typo or missing ``sync_permissions``)."""


@dataclass(frozen=True)
class ScopeTarget:
    """Where an action happens. ``PLATFORM`` = no tenant (platform host)."""

    tenant_id: uuid.UUID | None = None
    institution_id: uuid.UUID | None = None
    campus_id: uuid.UUID | None = None

    @property
    def is_platform(self) -> bool:
        return self.tenant_id is None

    def cache_key(self) -> str:
        if self.is_platform:
            return "platform"
        # Tenant-prefixed (CLAUDE.md §10.7).
        return f"t:{self.tenant_id}:{self.institution_id or '-'}:{self.campus_id or '-'}"


PLATFORM = ScopeTarget()


@dataclass(frozen=True)
class ScopeGrant:
    """Scope of a tenant role assignment (Phase 3 ``RoleAssignment``)."""

    tenant_id: uuid.UUID
    institution_id: uuid.UUID | None = None
    campus_id: uuid.UUID | None = None

    def covers(self, target: ScopeTarget) -> bool:
        """Tenant scope covers the whole tenant; institution scope its campuses; campus itself."""
        if target.tenant_id != self.tenant_id:
            return False
        if self.institution_id is not None and target.institution_id != self.institution_id:
            return False
        return not (self.campus_id is not None and target.campus_id != self.campus_id)


@runtime_checkable
class PermissionSource(Protocol):
    def grants(self, actor: AbstractBaseUser, target: ScopeTarget) -> frozenset[str]: ...


@dataclass(frozen=True)
class PermissionInfo:
    code: str
    requires_mfa: bool
    requires_step_up: bool
    is_sensitive: bool


# ------------------------------------------------------------------ catalog and cache versioning
_VERSION_KEY = "perm:version"
_CATALOG_KEY = "perm:catalog"


def cache_version() -> str:
    """Random version token (L3). A counter could restart at a value whose cached entries are
    still alive after a Redis eviction; a fresh random token can never match old entries."""
    version = cache.get(_VERSION_KEY)
    if version is None:
        cache.add(_VERSION_KEY, secrets.token_hex(16), timeout=None)
        version = cache.get(_VERSION_KEY)
    return str(version)


def _bump_now_and_after_commit(key: str) -> None:
    """Replace a version token now AND again once the surrounding transaction commits.

    A concurrent request that reads the token after the first bump but the database before the
    commit sees the old grants and would cache them under the new token, so a revoked role kept
    working until the cache TTL (found by the K5 revocation test in CI). The second bump, after
    the commit, orphans anything cached from such pre-commit reads. Outside a transaction
    ``on_commit`` runs at once, which is harmless."""

    def bump() -> None:
        cache.set(key, secrets.token_hex(16), timeout=None)

    bump()
    transaction.on_commit(bump)


def bump_cache_version() -> None:
    """Invalidate every cached permission set (any role/permission/assignment change)."""
    _bump_now_and_after_commit(_VERSION_KEY)


def _tenant_version_key(tenant_id: uuid.UUID) -> str:
    from apps.core.tenancy.keys import tenant_cache_key

    return tenant_cache_key("perm", "version", tenant=tenant_id)  # CLAUDE.md §10.7


def tenant_cache_version(tenant_id: uuid.UUID) -> str:
    """Per-tenant random version token (Phase 3 plan §8.7, §9.6), combined with the global one
    in every cached tenant permission set."""
    key = _tenant_version_key(tenant_id)
    version = cache.get(key)
    if version is None:
        cache.add(key, secrets.token_hex(16), timeout=None)
        version = cache.get(key)
    return str(version)


def bump_tenant_version(tenant_id: uuid.UUID) -> None:
    """Invalidate the cached permission sets of ONE tenant (membership, assignment or tenant
    role change). Other tenants and the platform keep their caches."""
    _bump_now_and_after_commit(_tenant_version_key(tenant_id))


def catalog(*, use_cache: bool = True) -> dict[str, PermissionInfo]:
    """Registered, non-deprecated permissions with their flags (from ``rbac_permission``)."""
    key = f"{_CATALOG_KEY}:v{cache_version()}"
    if use_cache:
        cached = cache.get(key)
        if cached is not None:
            return dict(cached)
    from apps.rbac.models import Permission

    rows = Permission.objects.filter(deprecated_at__isnull=True).values_list(
        "code", "requires_mfa", "requires_step_up", "is_sensitive"
    )
    result = {c: PermissionInfo(c, mfa, step, sens) for c, mfa, step, sens in rows}
    cache.set(key, result, timeout=settings.RBAC_CACHE_TTL_SECONDS)
    return result


def permission_info(code: str) -> PermissionInfo:
    info = catalog().get(code) or catalog(use_cache=False).get(code)
    if info is None:
        raise UnknownPermissionError(code)
    return info


# ------------------------------------------------------------------ sources
@lru_cache(maxsize=8)
def _load_sources(paths: tuple[str, ...]) -> tuple[PermissionSource, ...]:
    return tuple(import_string(path)() for path in paths)


def sources() -> tuple[PermissionSource, ...]:
    return _load_sources(tuple(settings.RBAC_PERMISSION_SOURCES))


def _is_active_user(actor: Any) -> bool:
    return bool(actor is not None and actor.is_authenticated and actor.is_active)


def effective_permissions(
    actor: AbstractBaseUser | AnonymousUser | None,
    target: ScopeTarget = PLATFORM,
    *,
    use_cache: bool = True,
    extra_sources: tuple[PermissionSource, ...] = (),
) -> frozenset[str]:
    """Union of all source grants for ``target`` (cached per user + scope, 300 s, versioned)."""
    if not _is_active_user(actor):
        return frozenset()
    assert actor is not None  # noqa: S101 - narrowed by _is_active_user
    key = f"perm:{target.cache_key()}:{actor.pk}:v{cache_version()}"
    if target.tenant_id is not None:
        key = f"{key}:{tenant_cache_version(target.tenant_id)}"
    if use_cache and not extra_sources:
        cached = cache.get(key)
        if cached is not None:
            return frozenset(cached)
    granted: set[str] = set()
    for source in (*sources(), *extra_sources):
        granted |= source.grants(actor, target)  # type: ignore[arg-type]
    known = catalog(use_cache=use_cache)
    result = frozenset(code for code in granted if code in known)
    if not extra_sources:
        cache.set(key, result, timeout=settings.RBAC_CACHE_TTL_SECONDS)
    return result


# ------------------------------------------------------------------ object policies
ObjectPolicy = Callable[[Any, str, Any, ScopeTarget], bool]
_POLICIES: dict[str, ObjectPolicy] = {}


def register_policy(resource: str, policy: ObjectPolicy) -> None:
    """Register an object-level policy for ``"<app_label>.<model_name>"`` (Phase 7 hook)."""
    _POLICIES[resource] = policy


def _policy_for(obj: Any) -> ObjectPolicy | None:
    meta = getattr(obj, "_meta", None)
    if meta is None:
        return None
    return _POLICIES.get(f"{meta.app_label}.{meta.model_name}")


# ------------------------------------------------------------------ public API
def has_perm(
    actor: AbstractBaseUser | AnonymousUser | None,
    code: str,
    *,
    target: ScopeTarget = PLATFORM,
    obj: Any = None,
    use_cache: bool = True,
    extra_sources: tuple[PermissionSource, ...] = (),
) -> bool:
    permission_info(code)  # raises UnknownPermissionError
    perms = effective_permissions(actor, target, use_cache=use_cache, extra_sources=extra_sources)
    if code not in perms:
        return False
    policy = _policy_for(obj) if obj is not None else None
    return policy(actor, code, obj, target) if policy else True


def require_perm(
    actor: AbstractBaseUser | AnonymousUser | None,
    code: str,
    *,
    target: ScopeTarget = PLATFORM,
    obj: Any = None,
    use_cache: bool = True,
) -> None:
    """Service-layer guard (defense in depth): raise ``PermissionDenied`` unless allowed."""
    if not has_perm(actor, code, target=target, obj=obj, use_cache=use_cache):
        raise PermissionDenied(code)


def assigned_permissions(actor: AbstractBaseUser, target: ScopeTarget = PLATFORM) -> frozenset[str]:
    """Everything the user's assignments grant, **ignoring** ``is_active`` and the cache.

    Used to compare privileges between an actor and a target account (H2), where a deactivated
    Super Admin must still count as a Super Admin."""
    granted: set[str] = set()
    for source in sources():
        granted |= source.grants(actor, target)
    known = catalog(use_cache=False)
    return frozenset(code for code in granted if code in known)


def _scopes_within(actor: AbstractBaseUser, target: ScopeTarget) -> list[ScopeTarget]:
    """``target`` plus every narrower scope in which a source grants ``actor`` something
    (sources may offer ``scope_targets(actor, tenant_id)``; Phase 3: role assignments). An
    institution admin is privileged in the tenant although nothing is granted tenant-wide."""
    scopes = [target]
    for source in sources():
        offer = getattr(source, "scope_targets", None)
        if offer is None or target.tenant_id is None:
            continue
        for scope in offer(actor, target.tenant_id):
            if scope not in scopes:
                scopes.append(scope)
    return scopes


def user_requires_mfa(
    actor: AbstractBaseUser, *, use_cache: bool = True, target: ScopeTarget = PLATFORM
) -> bool:
    """Privileged account (ADR-035): any effective permission flagged ``requires_mfa``, or any
    platform role (all platform roles require MFA, even ones whose Phase 2 permission set is
    empty, such as ``platform_billing``).

    ``target`` (Phase 3): on a tenant host, pass the request's scope so that tenant roles with
    privileged permissions count too. Individual permissions enforce MFA in any case."""
    if not _is_active_user(actor):
        return False
    known = catalog(use_cache=use_cache)
    if any(known[c].requires_mfa for c in effective_permissions(actor, use_cache=use_cache)):
        return True
    if not target.is_platform and any(
        known[c].requires_mfa
        for scope in _scopes_within(actor, target)
        for c in effective_permissions(actor, scope, use_cache=use_cache)
    ):
        return True
    from apps.rbac.models import PlatformRoleAssignment

    return PlatformRoleAssignment.objects.filter(user_id=actor.pk).exists()
