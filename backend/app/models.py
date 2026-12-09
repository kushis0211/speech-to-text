from sqlalchemy import Column, Integer, String, Text, Float, DateTime, func
from .database import Base


class Transcription(Base):
    __tablename__ = "transcriptions"

    id = Column(Integer, primary_key=True, index=True)
    text = Column(Text, nullable=False)
    language = Column(String(20), default="auto")
    duration_seconds = Column(Float, default=0.0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
<<<<<<< HEAD
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
=======
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
>>>>>>> fcf29003c71ad4ebd3d3bd21c0561a1f720c1c92
