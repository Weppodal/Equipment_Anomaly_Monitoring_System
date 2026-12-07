from datetime import datetime, date
from typing import Optional
from sqlalchemy import Date, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.database import Base

class UserRole(Base):
    """Роли пользователей"""
    __tablename__ = "user_roles"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(32), unique=True)  # 'operator', 'engineer', 'researcher'

    users: Mapped[list["User"]] = relationship(back_populates="role")

class User(Base):
    """Пользователи системы с разграничением ролей (раздел 3.1 и 6 ТЗ)."""
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("user_roles.id"))
    password_hash: Mapped[str] = mapped_column(String(256))
    created_date: Mapped[date] = mapped_column(Date, default=date.today)

    role: Mapped["UserRole"] = relationship(back_populates="users")

    files: Mapped[list["TelemetryFile"]] = relationship(back_populates="uploader")
    audit_logs: Mapped[list["AuditLog"]] = relationship(back_populates="user")


class TelemetryFile(Base):
    """Реестр загруженных CSV-файлов телеметрии."""
    __tablename__ = "telemetry_files"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    filename: Mapped[str] = mapped_column(String(255))
    device_id: Mapped[str] = mapped_column(String(64))
    row_count: Mapped[int] = mapped_column()
    start_time: Mapped[datetime] = mapped_column(DateTime)
    end_time: Mapped[datetime] = mapped_column(DateTime)
    #warning_message: Mapped[str] = mapped_column(Text, nullable=True)
    uploader_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=True)
    upload_datetime: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    uploader: Mapped[Optional["User"]] = relationship(back_populates="files")
    series: Mapped[list["TelemetrySeries"]] = relationship(
        back_populates="file", cascade="all, delete-orphan"
    )
    jobs: Mapped[list["ProcessingJob"]] = relationship(
        back_populates="file", cascade="all, delete-orphan"
    )


class TelemetrySeries(Base):
    """Содержимое файлов."""
    __tablename__ = "telemetry_series"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("telemetry_files.id", ondelete="CASCADE"))
    timestamp: Mapped[datetime] = mapped_column(DateTime)
    temperature: Mapped[float] = mapped_column()
    vibration: Mapped[float] = mapped_column()
    current: Mapped[float] = mapped_column()
    pressure: Mapped[float] = mapped_column()

    file: Mapped["TelemetryFile"] = relationship(back_populates="series")

    __table_args__ = (
        Index("ix_telemetry_series_file_ts", "file_id", "timestamp"),
    )

class AnalyzingMethod(Base):
    __tablename__ = "analyzing_methods"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(64), unique=True) # 'threshold' или 'isolation_forest'

    jobs: Mapped[list["ProcessingJob"]] = relationship(back_populates="method")

class ProcessingJob(Base):
    """Запуски алгоритмов анализа аномалий."""
    __tablename__ = "processing_jobs"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("telemetry_files.id", ondelete="CASCADE"))
    method_id: Mapped[int] = mapped_column(ForeignKey("analyzing_methods.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(32), default="completed")
    error_code: Mapped[str] = mapped_column(String(32), nullable=True)
    created_datetime: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    method: Mapped["AnalyzingMethod"] = relationship(back_populates="jobs")

    file: Mapped["TelemetryFile"] = relationship(back_populates="jobs")
    events: Mapped[list["AnomalyEvent"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )

class Parameter(Base):
    __tablename__ = "parameters"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)

    events: Mapped[list["AnomalyEvent"]] = relationship(back_populates="parameter")

class Review(Base):
    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(32), unique=True, default="confirmed")  # 'confirmed' или 'false_alarm'

    events: Mapped[list["AnomalyEvent"]] = relationship(back_populates="review")

class AnomalyEvent(Base):
    """Найденные аномальные события (карточки отклонений Ф-06 и статус проверки Ф-07)."""
    __tablename__ = "anomaly_events"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("processing_jobs.id", ondelete="CASCADE"))
    local_event_id: Mapped[int] = mapped_column()
    parameter_id: Mapped[int] = mapped_column(ForeignKey("parameters.id", ondelete="CASCADE"))
    start_time: Mapped[datetime] = mapped_column(DateTime)
    end_time: Mapped[datetime] = mapped_column(DateTime)
    peak_value: Mapped[float] = mapped_column()
    deviation: Mapped[float] = mapped_column()
    review_id: Mapped[int] = mapped_column(ForeignKey("reviews.id"))

    parameter: Mapped["Parameter"] = relationship(back_populates="events")

    review: Mapped["Review"] = relationship(back_populates="events")

    job: Mapped["ProcessingJob"] = relationship(back_populates="events")


class AuditLog(Base):
    """Журнал действий пользователей и системных событий (раздел 6 ТЗ)."""
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(128))
    details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    time: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    user: Mapped[Optional["User"]] = relationship(back_populates="audit_logs")
