"""File tasks (Phase 6 M3; ADR-064).

* ``files.verify_upload`` (tenant task): checks the uploaded object (size and type against the
  declaration and the purpose) and scans it, outside any open tenant transaction for the I/O.
* ``files.render_document`` (tenant task, Phase 9): lays out a queued document as a PDF.
* ``files.document_housekeeping`` (platform operation **P30**, mechanism I) fans out
  ``files.purge_documents`` per tenant: expired documents lose their file and their row.
* ``files.housekeeping`` (platform operation **P27**, mechanism I) fans out ``files.purge`` per
  tenant: unconfirmed uploads past their expiry, rejected and deleted files lose their object.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from django.utils import timezone

from apps.core.tasking import platform_task
from apps.files import storage
from apps.files.scanning import scan
from apps.tenancy.rules import TenantStatus
from apps.tenancy.tasking import tenant_task

GRACE = timedelta(hours=24)


@tenant_task(name="files.verify_upload")
def verify_upload(*, tenant_id: uuid.UUID, file_id: str) -> str:
    """Runs inside the tenant's transaction (``TenantTask``); storage I/O is allowed in a task
    body."""
    from apps.files import services
    from apps.files.models import StoredFile

    row = (
        StoredFile.objects.select_for_update()
        .filter(pk=file_id, status=StoredFile.Status.VERIFYING)
        .first()
    )
    if row is None:
        return "skipped"
    observed = storage.head(row.key)
    row = services.verify(row, observed, scan(row.key) if observed else "unscanned")
    if row.status == StoredFile.Status.REJECTED and observed is not None:
        storage.delete(row.key)
    return str(row.status)


@platform_task(name="files.housekeeping", operation="P27")
def housekeeping() -> int:
    from apps.tenancy.models import Tenant

    tenant_ids = list(
        Tenant.objects.filter(status__in=(TenantStatus.ACTIVE, TenantStatus.SUSPENDED)).values_list(
            "id", flat=True
        )
    )
    for tenant_id in tenant_ids:
        purge.delay(tenant_id=str(tenant_id))
    return len(tenant_ids)


@tenant_task(name="files.purge", statuses=(TenantStatus.ACTIVE, TenantStatus.SUSPENDED))
def purge(*, tenant_id: uuid.UUID) -> int:
    """Unconfirmed uploads past their expiry become deleted; deleted and rejected files older
    than the grace period lose their object and their row."""
    from apps.files.models import StoredFile

    now = timezone.now()
    StoredFile.objects.filter(
        status=StoredFile.Status.AWAITING_UPLOAD, upload_expires_at__lt=now - GRACE
    ).update(status=StoredFile.Status.DELETED, deleted_at=now)
    doomed = list(
        StoredFile.objects.filter(
            status__in=(StoredFile.Status.DELETED, StoredFile.Status.REJECTED),
            deleted_at__lt=now - GRACE,
        ).values_list("pk", "key")
    )
    for _, key in doomed:
        storage.delete(key)  # S3 deletes are idempotent: a never-uploaded key is fine
    StoredFile.objects.filter(pk__in=[pk for pk, _ in doomed]).delete()
    return len(doomed)


@tenant_task(name="files.render_document", soft_time_limit=55, time_limit=58)
def render_document(*, tenant_id: uuid.UUID, document_id: str) -> str:
    """The layout must finish within the database's idle-in-transaction limit (60 s); the page
    and size limits of ``apps.core.pdf`` keep it there."""
    from apps.core import pdf
    from apps.core.tenancy.keys import tenant_storage_key
    from apps.files.documents import BASE_CSS, PURPOSE
    from apps.files.models import GeneratedDocument, StoredFile

    row = (
        GeneratedDocument.objects.select_for_update()
        .filter(pk=document_id, status=GeneratedDocument.Status.QUEUED)
        .first()
    )
    if row is None:
        return "skipped"
    try:
        content = pdf.render(row.html, base_css=BASE_CSS)
    except pdf.PdfError as exc:
        row.status, row.error, row.html = GeneratedDocument.Status.FAILED, str(exc)[:200], ""
        row.save(update_fields=["status", "error", "html", "updated_at"])
        return str(row.status)
    key = tenant_storage_key("files", PURPOSE.replace(".", "-"), uuid.uuid4().hex)
    storage.put(key, content, "application/pdf")
    now = timezone.now()
    stored = StoredFile.objects.create(
        purpose=PURPOSE,
        key=key,
        owner_type="files.document",
        owner_id=row.pk,
        original_name=row.name,
        content_type="application/pdf",
        declared_size=len(content),
        size=len(content),
        status=StoredFile.Status.READY,
        scan_state=StoredFile.Scan.UNSCANNED,
        upload_expires_at=now,
        verified_at=now,
    )
    row.status, row.file_id, row.html = GeneratedDocument.Status.READY, stored.pk, ""
    row.save(update_fields=["status", "file_id", "html", "updated_at"])
    return str(row.status)


@platform_task(name="files.document_housekeeping", operation="P30")
def document_housekeeping() -> int:
    from apps.tenancy.models import Tenant

    tenant_ids = list(
        Tenant.objects.filter(status__in=(TenantStatus.ACTIVE, TenantStatus.SUSPENDED)).values_list(
            "id", flat=True
        )
    )
    for tenant_id in tenant_ids:
        purge_documents.delay(tenant_id=str(tenant_id))
    return len(tenant_ids)


@tenant_task(name="files.purge_documents", statuses=(TenantStatus.ACTIVE, TenantStatus.SUSPENDED))
def purge_documents(*, tenant_id: uuid.UUID) -> int:
    from apps.files.models import GeneratedDocument, StoredFile

    expired = GeneratedDocument.objects.filter(expires_at__lte=timezone.now())
    ids = list(expired.values_list("pk", flat=True))
    files = StoredFile.objects.filter(owner_type="files.document", owner_id__in=ids)
    for key in files.values_list("key", flat=True):
        storage.delete(key)
    files.delete()
    GeneratedDocument.objects.filter(pk__in=ids).delete()
    return len(ids)
