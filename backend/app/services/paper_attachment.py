"""Associate an uploaded PDF with its paper without overwriting reading notes."""
from sqlalchemy import select

from app.models import Resource


def attach(paper, pdf):
    if paper.user_id != pdf.user_id or paper.source_type != "paper" or pdf.source_type != "pdf":
        raise ValueError("invalid paper attachment")
    meta = dict(paper.resource_metadata)
    if pdf.ingestion_status == "completed":
        meta.pop("pending_pdf", None)
        meta["reading"] = {"notes": "", "tags": [], "status": "unread",
                           **(meta.get("reading") or {}), "attached_pdf": pdf.id}
    else:
        meta["pending_pdf"] = pdf.id
    paper.resource_metadata = meta


def finish_attachments(db, pdf):
    # Called under the same owner lock and transaction as indexing.
    papers = db.scalars(select(Resource).where(
        Resource.user_id == pdf.user_id, Resource.source_type == "paper",
        Resource.resource_metadata["pending_pdf"].as_string() == pdf.id,
    ).with_for_update().execution_options(populate_existing=True))
    for paper in papers:
        attach(paper, pdf)
