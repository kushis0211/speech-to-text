from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from .. import crud
from ..database import get_db
from ..schemas import (
    TranscriptionCreate,
    TranscriptionOut,
    TranscriptionPage,
    TranscriptionUpdate,
)

router = APIRouter(prefix="/api/transcriptions", tags=["transcriptions"])


@router.post("", response_model=TranscriptionOut, status_code=status.HTTP_201_CREATED)
def create_transcription(payload: TranscriptionCreate, db: Session = Depends(get_db)):
    return crud.create_transcription(db, payload)


@router.get("", response_model=TranscriptionPage)
def list_transcriptions(
    search: str | None = Query(default=None, max_length=200),
    language: str | None = Query(default=None, max_length=20),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    db: Session = Depends(get_db),
):
    return crud.list_transcriptions(
        db, search=search, language=language, page=page, page_size=page_size
    )


@router.get("/{transcription_id}", response_model=TranscriptionOut)
def get_transcription(transcription_id: int, db: Session = Depends(get_db)):
    item = crud.get_transcription(db, transcription_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Transcription not found")
    return item


@router.put("/{transcription_id}", response_model=TranscriptionOut)
def update_transcription(
    transcription_id: int,
    payload: TranscriptionUpdate,
    db: Session = Depends(get_db),
):
    item = crud.update_transcription(db, transcription_id, payload)
    if item is None:
        raise HTTPException(status_code=404, detail="Transcription not found")
    return item


@router.delete("/{transcription_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_transcription(transcription_id: int, db: Session = Depends(get_db)):
    if not crud.delete_transcription(db, transcription_id):
        raise HTTPException(status_code=404, detail="Transcription not found")
