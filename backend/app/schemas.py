from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, field_validator


ALLOWED_LANGUAGES = {"auto", "en", "hi", "kn", "hinglish"}


def _clean_text(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be blank")
    return cleaned


def _validate_language(value: str) -> str:
    cleaned = _clean_text(value, "language").lower()
    if cleaned not in ALLOWED_LANGUAGES:
        allowed = ", ".join(sorted(ALLOWED_LANGUAGES))
        raise ValueError(f"language must be one of: {allowed}")
    return cleaned


class TranscriptionCreate(BaseModel):
    text: str = Field(..., min_length=1, max_length=20000)
    language: str = Field(default="auto", min_length=1, max_length=20)
    duration_seconds: float = Field(default=0.0, ge=0.0)

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        return _clean_text(value, "text")

    @field_validator("language", mode="before")
    @classmethod
    def default_language(cls, value: str | None) -> str:
        return "auto" if value is None else value

    @field_validator("language")
    @classmethod
    def validate_language(cls, value: str) -> str:
        return _validate_language(value)

    @field_validator("duration_seconds", mode="before")
    @classmethod
    def default_duration(cls, value: float | None) -> float:
        return 0.0 if value is None else value


class TranscriptionUpdate(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=20000)
    language: str | None = Field(default=None, min_length=1, max_length=20)

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str | None) -> str | None:
        return None if value is None else _clean_text(value, "text")

    @field_validator("language")
    @classmethod
    def validate_language(cls, value: str | None) -> str | None:
        return None if value is None else _validate_language(value)


class TranscriptionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    text: str
    language: str
    duration_seconds: float
    created_at: datetime
    updated_at: datetime


class TranscriptionPage(BaseModel):
    items: list[TranscriptionOut]
    total: int
    page: int
    page_size: int
