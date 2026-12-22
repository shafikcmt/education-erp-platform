"""Generated PDF documents (Phase 9 M7b; ADR-086).

A module builds a document's HTML **in the request**, after its own authorisation, through the
sandboxed template engine, and calls :func:`request_pdf`. The tenant task ``files.render_document``
lays it out with the bundled fonts (no network, ``apps.core.pdf``) and stores the PDF under a
tenant-prefixed key. Only the requester can fetch it, only while they still hold the permission it
was made with and it has not expired or been withdrawn (:func:`withdraw`).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from apps.audit.services import record
from apps.core import pdf
from apps.core.tenancy import require_tenant
from apps.files import storage
from apps.files.models import GeneratedDocument, StoredFile
from apps.rbac.engine import ScopeTarget, has_perm

PURPOSE = "files.document"
DEFAULT_RETENTION_DAYS = 30
BASE_CSS = """
@page { size: A4; margin: 14mm; @bottom-right { content: counter(page) " / " counter(pages);
  font-size: 8pt; } }
body { font-size: 10pt; }
h1 { font-size: 15pt; margin: 0 0 2mm; } h2 { font-size: 12pt; margin: 3mm 0 2mm; }
table { width: 100%; border-collapse: collapse; margin: 2mm 0; }
thead { display: table-header-group; } tr { page-break-inside: avoid; }
th, td { border: 0.4pt solid #444; padding: 1mm 1.5mm; text-align: left; vertical-align: top; }
[dir="rtl"] { direction: rtl; text-align: right; }
[dir="rtl"] th, [dir="rtl"] td { text-align: right; }
.page { page-break-before: always; } .page:first-child { page-break-before: auto; }
"""


def pages(bodies: Iterable[str]) -> str:
    """One document from several rendered bodies, each starting on a new page."""
    return "".join(f'<div class="page">{body}</div>' for body in bodies)


def request_pdf(
    *,
    actor: Any,
    kind: str,
    name: str,
    html: str,
    permission: str,
    institution_id: uuid.UUID | None = None,
    source: tuple[str, uuid.UUID] | None = None,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    request: HttpRequest | None = None,
) -> GeneratedDocument:
    """The caller has authorised ``actor`` for everything in ``html``."""
    if len(html) > pdf.MAX_HTML:
        raise ValidationError({"document": "The document is too large; choose fewer students."})
    with transaction.atomic():
        row = GeneratedDocument.objects.create(
            kind=kind,
            name=name[:200],
            html=html,
            requested_by=actor.pk,
            permission=permission,
            institution_id=institution_id,
            source_type=source[0] if source else "",
            source_id=source[1] if source else None,
            expires_at=timezone.now() + timedelta(days=retention_days),
            created_by=actor.pk,
        )
        record(
            "files.document.requested",
            actor=actor,
            request=request,
            target_type="files.document",
            target_id=row.pk,
            metadata={"kind": kind},
        )
        from apps.files.tasks import render_document

        tenant_id, document_id = str(row.tenant_id), str(row.pk)
        transaction.on_commit(
            lambda: render_document.delay(tenant_id=tenant_id, document_id=document_id)
        )
    return row


def _still_permitted(actor: Any, row: GeneratedDocument) -> bool:
    from apps.tenancy.api.permissions import actor_targets
    from apps.tenancy.models import Campus

    tenant_id = require_tenant().id
    if row.institution_id is None:
        targets = actor_targets(actor, tenant_id)
    else:
        campuses = Campus.objects.filter(institution_id=row.institution_id)
        targets = [ScopeTarget(tenant_id, row.institution_id)] + [
            ScopeTarget(tenant_id, row.institution_id, c)
            for c in campuses.values_list("pk", flat=True)
        ]
    return any(has_perm(actor, row.permission, target=t, use_cache=False) for t in targets)


def visible_document(actor: Any, document_id: Any) -> GeneratedDocument | None:
    try:
        row = GeneratedDocument.objects.filter(
            pk=document_id, requested_by=actor.pk, expires_at__gt=timezone.now()
        ).first()
    except (ValueError, ValidationError):
        return None
    return row if row is not None and _still_permitted(actor, row) else None


def download_url(row: GeneratedDocument) -> str | None:
    """A short-lived link once the PDF is ready."""
    if row.status != GeneratedDocument.Status.READY or row.file_id is None:
        return None
    file = StoredFile.objects.filter(pk=row.file_id, status=StoredFile.Status.READY).first()
    return storage.presigned_get(file.key, row.name) if file else None


def withdraw(source_type: str, source_ids: Iterable[Any]) -> int:
    """Stop serving documents made from these sources at once (P30 removes them)."""
    return GeneratedDocument.objects.filter(
        source_type=source_type, source_id__in=list(source_ids), expires_at__gt=timezone.now()
    ).update(expires_at=timezone.now())
