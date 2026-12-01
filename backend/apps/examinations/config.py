"""The one place where examinations read their Studio settings (plan §11; ADR-083, CLAUDE.md §4).

Values resolve Core defaults -> the institution's preset -> tenant -> institution -> campus
(ADR-057). Code branches on these values, never on the institution type.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from apps.customization.resolver import effective_config
from apps.customization.scopes import ConfigScope


@dataclass(frozen=True)
class ExaminationsConfig:
    merit_ranking: str
    merit_scopes: tuple[str, ...]
    position_for_failed: bool
    show_position_on_card: bool
    absent_counts_as: str
    notify_email: bool
    document_retention_days: int
    marks_workflow: str


def config_for(institution_id: uuid.UUID, campus_id: uuid.UUID | None = None) -> ExaminationsConfig:
    values = effective_config(ConfigScope(institution_id, campus_id))
    return ExaminationsConfig(
        merit_ranking=values["examinations.merit_ranking"],
        merit_scopes=tuple(values["examinations.merit_scopes"]),
        position_for_failed=bool(values["examinations.position_for_failed"]),
        show_position_on_card=bool(values["examinations.show_position_on_card"]),
        absent_counts_as=values["examinations.absent_counts_as"],
        notify_email=bool(values["examinations.notify_email"]),
        document_retention_days=int(values["examinations.document_retention_days"]),
        marks_workflow=str(values["examinations.marks_workflow"] or ""),
    )
