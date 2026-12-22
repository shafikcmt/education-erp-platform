"""Stored files (Phase 6 M3; ADR-064).

One row per object in the bucket. The key is chosen by the server (``tenant_storage_key``)
and never by a client. Lifecycle: ``awaiting_upload`` (a presigned POST was issued) →
``verifying`` (the client says it uploaded; a task checks the object) → ``ready`` or
``rejected``; ``deleted`` is a soft delete (the object is removed by housekeeping). The scan
state is separate: ``unscanned`` until a scanner is configured (Phase 18).
"""

from __future__ import annotations

from django.db import models

from apps.core.tenancy.models import TenantScopedModel


class StoredFile(TenantScopedModel):
    class Status(models.TextChoices):
        AWAITING_UPLOAD = "awaiting_upload", "Awaiting upload"
        VERIFYING = "verifying", "Verifying"
        READY = "ready", "Ready"
        REJECTED = "rejected", "Rejected"
        DELETED = "deleted", "Deleted"

    class Scan(models.TextChoices):
        PENDING = "pending", "Pending"
        CLEAN = "clean", "Clean"
        INFECTED = "infected", "Infected"
        UNSCANNED = "unscanned", "Unscanned"

    purpose = models.CharField(max_length=64)
    key = models.CharField(max_length=512)
    owner_type = models.CharField(max_length=64, blank=True, default="")
    owner_id = models.UUIDField(null=True, blank=True)
    original_name = models.CharField(max_length=200)
    content_type = models.CharField(max_length=100)
    declared_size = models.BigIntegerField()
    size = models.BigIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.AWAITING_UPLOAD)
    scan_state = models.CharField(max_length=16, choices=Scan.choices, default=Scan.PENDING)
    uploaded_by = models.UUIDField(null=True, blank=True)
    upload_expires_at = models.DateTimeField()
    verified_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta(TenantScopedModel.Meta):
        db_table = "files_storedfile"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "key"], name="files_key_unique"),
            models.CheckConstraint(
                condition=models.Q(declared_size__gt=0), name="files_declared_size_positive"
            ),
        ]
        indexes = [models.Index(fields=["tenant", "owner_type", "owner_id"])]

    def __str__(self) -> str:
        return f"{self.purpose}:{self.pk}"


class GeneratedDocument(TenantScopedModel):
    """A PDF the system renders for one requester (Phase 9 M7b; ADR-086). The HTML is built and
    authorised in the request; a tenant task lays it out, stores the file and clears the HTML.
    Documents expire and are rendered again on demand (operation P30 removes them)."""

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        READY = "ready", "Ready"
        FAILED = "failed", "Failed"

    kind = models.CharField(max_length=64)
    name = models.CharField(max_length=200)
    html = models.TextField(blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    error = models.CharField(max_length=200, blank=True)
    file_id = models.UUIDField(null=True, blank=True)
    requested_by = models.UUIDField()
    permission = models.CharField(max_length=80)  # checked again at download
    institution_id = models.UUIDField(null=True, blank=True)
    # What the content was made from, so its module can withdraw it (e.g. unpublished results).
    source_type = models.CharField(max_length=64, blank=True)
    source_id = models.UUIDField(null=True, blank=True)
    expires_at = models.DateTimeField()

    class Meta(TenantScopedModel.Meta):
        db_table = "files_generateddocument"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=["queued", "ready", "failed"]),
                name="files_document_status",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "expires_at"]),
            models.Index(fields=["tenant", "source_type", "source_id"]),
        ]

    def __str__(self) -> str:
        return f"{self.kind}:{self.pk}"
