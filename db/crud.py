import pandas as pd
from sqlalchemy.orm import Session

from db.models import AnalyzingMethod, AnomalyEvent, AuditLog, Parameter, ProcessingJob, Review, TelemetryFile, TelemetrySeries, User

def save_analysis_to_db(
    db: Session,
    filename: str,
    df: pd.DataFrame,
    thr_events: list[dict],
    ml_events: list[dict],
    username: str = "engineer_1",
) -> TelemetryFile:
    """Сохраняет загруженный файл, временной ряд, запуски анализа и найденные события в БД."""
    user = db.query(User).filter(User.username == username).first()

    # 1. Создаём запись о загруженном файле
    db_file = TelemetryFile(
        filename=filename,
        device_id=str(df["device_id"].iat[0]),
        row_count=len(df),
        start_time=df["timestamp"].min().to_pydatetime(),
        end_time=df["timestamp"].max().to_pydatetime(),
        uploader_id=user.id if user else None,
    )
    db.add(db_file)
    db.flush()

    # 2. Массово сохраняем временной ряд (10 080 строк)
    series_records = [
        {
            "file_id": db_file.id,
            "timestamp": row.timestamp.to_pydatetime(),
            "temperature": float(row.temperature),
            "vibration": float(row.vibration),
            "current": float(row.current),
            "pressure": float(row.pressure),
        }
        for row in df.itertuples(index=False)
    ]
    db.bulk_insert_mappings(TelemetrySeries, series_records)

    methods_map = {m.name: m.id for m in db.query(AnalyzingMethod).all()}
    params_map = {p.name: p.id for p in db.query(Parameter).all()}
    confirmed_review = db.query(Review).filter(Review.name == "confirmed").first()

    # 3. Сохраняем запуски и события для обоих методов
    for method_name, events_list in (("threshold", thr_events), ("isolation_forest", ml_events)):
        job = ProcessingJob(
            file_id=db_file.id,
            method_id=methods_map[method_name],
            status="completed",
        )
        db.add(job)
        db.flush()

        for ev in events_list:
            db_ev = AnomalyEvent(
                job_id=job.id,
                local_event_id=ev["event_id"],
                parameter_id=params_map[ev["parameter_name"]],
                start_time=ev["start_time"].to_pydatetime(),
                end_time=ev["end_time"].to_pydatetime(),
                peak_value=float(ev["peak_value"]),
                deviation=float(ev["deviation"]),
                review_id=confirmed_review.id,
            )
            db.add(db_ev)
            db.flush()
            ev["db_id"] = db_ev.id
            ev["review_status"] = "confirmed"

    # 4. Пишем запись в журнал аудита
    db.add(
        AuditLog(
            user_id=user.id if user else None,
            action="UPLOAD_AND_ANALYZE",
            details=f"Загружен файл '{filename}' (ID={db_file.id}), найдено событий: ПОРОГ={len(thr_events)}, ML={len(ml_events)}",
        )
    )

    db.commit()
    db.refresh(db_file)
    return db_file

def load_file_from_db(db: Session, file_id: int):
    """Загружает сохранённый файл, временной ряд и события из БД по его ID."""
    db_file = db.query(TelemetryFile).filter(TelemetryFile.id == file_id).first()
    if not db_file:
        return None

    rows = (
        db.query(TelemetrySeries)
        .filter(TelemetrySeries.file_id == file_id)
        .order_by(TelemetrySeries.timestamp)
        .all()
    )
    df = pd.DataFrame(
        [
            {
                "timestamp": r.timestamp,
                "device_id": db_file.device_id,
                "temperature": r.temperature,
                "vibration": r.vibration,
                "current": r.current,
                "pressure": r.pressure,
            }
            for r in rows
        ]
    )

    thr_events, ml_events = [], []
    for job in db_file.jobs:
        target_list = thr_events if job.method.name == "threshold" else ml_events
        sorted_events = sorted(job.events, key=lambda x: x.local_event_id)
        for ev in sorted_events:
            target_list.append({
                "db_id": ev.id,
                "event_id": ev.local_event_id,
                "device_id": db_file.device_id,
                "parameter_name": ev.parameter.name,
                "start_time": pd.Timestamp(ev.start_time),
                "end_time": pd.Timestamp(ev.end_time),
                "duration_min": int((ev.end_time - ev.start_time).total_seconds() // 60),
                "peak_value": ev.peak_value,
                "deviation": ev.deviation,
                "review_status": ev.review.name,
            })

    return db_file, df, thr_events, ml_events

def update_event_review_in_db(db: Session, db_event_id: int, new_status: str, username: str = "engineer_1") -> bool:
    """Обновляет статус проверки события ('confirmed' или 'false_alarm') в БД."""
    db_ev = db.query(AnomalyEvent).filter(AnomalyEvent.id == db_event_id).first()
    review = db.query(Review).filter(Review.name == new_status).first()
    if not db_ev or not review:
        return False

    db_ev.review_id = review.id
    user = db.query(User).filter(User.username == username).first()
    db.add(
        AuditLog(
            user_id=user.id if user else None,
            action="UPDATE_EVENT_REVIEW",
            details=f"Событие ID={db_event_id} (локальный №{db_ev.local_event_id}) отмечено как '{new_status}'",
        )
    )
    db.commit()
    return True

