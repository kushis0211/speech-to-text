from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Transcription
from .schemas import TranscriptionCreate, TranscriptionUpdate


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def create_transcription(db: Session, data: TranscriptionCreate) -> Transcription:
    item = Transcription(
        text=data.text,
        language=data.language,
        duration_seconds=data.duration_seconds,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def get_transcription(db: Session, transcription_id: int) -> Transcription | None:
    return db.scalar(select(Transcription).where(Transcription.id == transcription_id))


def list_transcriptions(
    db: Session,
    *,
    search: str | None = None,
    language: str | None = None,
    page: int = 1,
    page_size: int = 10,
) -> dict:
    filters = []
    if search and search.strip():
        pattern = f"%{_escape_like(search.strip())}%"
        filters.append(Transcription.text.ilike(pattern, escape="\\"))
    if language and language.strip():
        filters.append(Transcription.language == language.strip())

    count_stmt = select(func.count()).select_from(Transcription)
    items_stmt = select(Transcription).order_by(
        Transcription.created_at.desc(), Transcription.id.desc()
    )

    if filters:
        count_stmt = count_stmt.where(*filters)
        items_stmt = items_stmt.where(*filters)

    total = db.scalar(count_stmt) or 0
    offset = (page - 1) * page_size
    items = list(db.scalars(items_stmt.offset(offset).limit(page_size)))

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def update_transcription(
    db: Session, transcription_id: int, data: TranscriptionUpdate
) -> Transcription | None:
    item = get_transcription(db, transcription_id)
    if item is None:
        return None

    # Ignore explicit nulls so NOT NULL columns cannot be cleared on partial PUTs.
    updates = {
        field: value
        for field, value in data.model_dump(exclude_unset=True).items()
        if value is not None
    }
    for field, value in updates.items():
        setattr(item, field, value)

    if updates:
        db.commit()
        db.refresh(item)
    return item


def delete_transcription(db: Session, transcription_id: int) -> bool:
    item = get_transcription(db, transcription_id)
    if item is None:
        return False

    db.delete(item)
    db.commit()
    return True
