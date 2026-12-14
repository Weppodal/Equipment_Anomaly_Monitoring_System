import os
import json

from pandas import to_datetime, DataFrame
import plotly.graph_objects as go
from fastapi import FastAPI, File, Request, UploadFile, Depends
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy.orm import Session
from urllib.parse import quote
from sqlalchemy.exc import SQLAlchemyError

from app.validate import validate_telemetry_csv
from app.analyze import detect_anomalies_threshold, detect_anomalies_isolation_forest, compare_events

from db import get_db, init_database
from db.crud import load_file_from_db, save_analysis_to_db, update_event_review_in_db
from db.models import TelemetryFile

app = FastAPI(title="Мониторинг аномалий оборудования")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_PATH = os.path.dirname(BASE_DIR)
REF_EVENTS_PATH = os.path.join(ROOT_PATH, "tests", "fixtures", "reference_events.csv")

CONFIG_PATH = os.path.join(ROOT_PATH, "config.json")

templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

def get_recent_files(db: Session) -> list:
    """Возвращает историю файлов из БД, либо пустой список, если БД недоступна."""
    try:
        return db.query(TelemetryFile).order_by(TelemetryFile.id.desc()).limit(10).all()
    except SQLAlchemyError as ex:
        print(f"[DB Warning] Не удалось получить историю файлов: {ex}")
        return []

# Функция чтения конфига с параметрами чувствительности нахождения аномалий
def load_config() -> dict:
    default = {"z_threshold": 4.5, "contamination": 0.015}
    if not (os.path.exists(CONFIG_PATH)):
        print("Файла конфигурации нет в корневой папке.")
        return default

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as file:
            return default | json.load(file)
    except Exception as ex:
        print(f"Ошибка чтения файла конфигурации: {ex}")
        return default

# Функция генерации красных прямоугольников (shapes) для выбранного датчика и метода
def get_shapes_for(param_name: str, events_list: list[dict]) -> list[dict]:
    return [
        dict(
            type="rect",
            xref="x",
            yref="paper",
            x0=ev["start_time"],
            x1=ev["end_time"],
            y0=0,
            y1=1,
            fillcolor="rgba(220, 38, 38, 0.28)",
            line=dict(color="rgba(220, 38, 38, 0.8)", width=1),
            layer="below",
        )
        for ev in events_list
        if ev["parameter_name"] == param_name
    ]

def render_analysis_response(
    request: Request,
    db: Session,
    df: DataFrame,
    thr_events: list[dict],
    ml_events: list[dict],
    filename: str,
    file_id: int | None = None,
    warning: str | None = None,
):
    """Функция построения и вывода графика, сравнений, событий"""
    # Берём только не ложные события
    active_thr = [e for e in thr_events if e.get("review_status", "confirmed") != "false_alarm"]
    active_ml = [e for e in ml_events if e.get("review_status", "confirmed") != "false_alarm"]

    # Сравниваем оба метода с эталонной разметкой событий
    thr_compare = compare_events(active_thr, df, REF_EVENTS_PATH)
    ml_compare = compare_events(active_ml, df, REF_EVENTS_PATH)

    # Делаем графики параметров из прочтённого файла
    params_info = [
    ("temperature", "Температура (°C)"),
    ("vibration", "Вибрация (мм/с)"),
    ("current", "Ток двигателя (А)"),
    ("pressure", "Давление (бар)"),
    ]

    device_id = str(df["device_id"].iat[0])

    fig = go.Figure() # График

    # Добавляем все 4 линии на график, но видимой оставляем только первую (temperature)
    for idx, (col, label) in enumerate(params_info):
        fig.add_trace(
            go.Scatter(
                x=df["timestamp"],
                y=df[col],
                name=label,
                visible=(idx == 0),
            )
        )

    # Создаем кнопки выпадающего списка внутри самого графика
    param_buttons = []

    for method_offset, (method_name, events_list, default_visible_idx) in enumerate(
        (("Пороговый метод", active_thr, 0), ("ML Isolation Forest", active_ml, None))
    ):
        # Маркеры в центрах аномалий для всплывающих подсказок при наведении
        for idx, (col, _) in enumerate(params_info):
            ev_for_param = [e for e in events_list if e["parameter_name"] == col]
            mid_times = [e["start_time"] + (e["end_time"] - e["start_time"]) / 2 for e in ev_for_param]
            peaks = [e["peak_value"] for e in ev_for_param]
            hover_texts = [
                f"<b>Событие #{e['event_id']} ({method_name})</b><br>"
                f"Начало: {e['start_time']}<br>"
                f"Конец: {e['end_time']} ({e['duration_min']} мин.)<br>"
                f"Пик: {e['peak_value']} (откл. {e['deviation']:+})"
                for e in ev_for_param
            ]
            fig.add_trace(
                go.Scatter(
                    x=mid_times,
                    y=peaks,
                    mode="markers",
                    name="Пик аномалии",
                    marker=dict(size=14, color="rgba(220, 38, 38, 0.75)", symbol="diamond"),
                    text=hover_texts,
                    hoverinfo="text",
                    showlegend=True,
                    visible=(default_visible_idx == idx),
                )
            )

        # Кнопки
        for idx, (col, label) in enumerate(params_info):
            visibility = [False] * 12
            visibility[idx] = True  # линия датчика
            visibility[4 + method_offset * 4 + idx] = True  # маркеры подсказок для этого метода и датчика
            param_buttons.append(
                dict(
                    label=f"{label} [{method_name}]",
                    method="update",
                    args=[
                        {"visible": visibility},
                        {
                            "title": {
                                "text": (f"Показания датчика: {label} - {method_name} (Оборудование: {device_id})"),
                                "y": 0.96
                            },
                            "yaxis": {"title": {"text": label}},
                            "shapes": get_shapes_for(col, events_list),
                        },
                    ],
                )
            )

    fig.update_layout(
        title=dict(
            text=f"Показания датчика: {params_info[0][1]} - Пороговый метод (Оборудование: {device_id})",
            y=0.96,
        ),
        xaxis_title="Время измерения",
        yaxis_title=params_info[0][1],
        height=480,
        margin=dict(l=20, r=20, t=90, b=20),
        showlegend=True,
        shapes = get_shapes_for("temperature", active_thr),
        updatemenus=[
            dict(
                active=0,
                buttons=param_buttons,
                direction="down",
                showactive=True,
                x=0.0,
                xanchor="left",
                y=1.14,
                yanchor="top",
            )
        ],
    )

    plot_html = fig.to_html(full_html=False, include_plotlyjs="cdn", div_id="telemetry-plot")

    summary = {
        "file_id": file_id,
        "filename": filename,
        "rows": len(df),
        "device_id": device_id,
        "start_time": df["timestamp"].min(),
        "end_time": df["timestamp"].max(),
    }

    thr_events_json = [
        {**e, "start_time": str(e["start_time"]), "end_time": str(e["end_time"])}
        for e in thr_events
    ]
    ml_events_json = [
        {**e, "start_time": str(e["start_time"]), "end_time": str(e["end_time"])}
        for e in ml_events
    ]

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "summary": summary,
            "warning": warning,
            "plot_html": plot_html,
            "thr_events": thr_events,
            "ml_events": ml_events,
            "thr_events_json":thr_events_json,
            "ml_events_json":ml_events_json,
            "thr_compare": thr_compare,
            "ml_compare": ml_compare,
            "recent_files": get_recent_files(db),
        },
    )

class RecalculateRequest(BaseModel):
    active_events: list[dict]
    total_rows: int
    toggled_db_id: int | None = None
    new_status: str | None = None

@app.on_event("startup")
def on_startup():
    try:
        init_database()
    except Exception as ex:
        print(f"[DB Warning] Ошибка инициализации базы данных: {ex}")

@app.post("/api/recalculate-compare")
async def recalculate_metrics(payload: RecalculateRequest, db: Session = Depends(get_db)):
    """Честный пересчёт метрик сравнения с эталоном через compare_events после ручной фильтрации."""
    if payload.toggled_db_id is not None and payload.new_status in ("confirmed", "false_alarm"):
        try:
            update_event_review_in_db(db, payload.toggled_db_id, payload.new_status)
        except SQLAlchemyError:
            db.rollback()

    events_for_eval = [
        {
            **ev,
            "start_time": to_datetime(ev["start_time"]),
            "end_time": to_datetime(ev["end_time"]),
        }
        for ev in payload.active_events
    ]

    # Создаём пустой DataFrame нужной длины только для расчёта длительности в часах (total_rows / 60)
    dummy_df = DataFrame(index=range(payload.total_rows))
    metrics = compare_events(events_for_eval, dummy_df, REF_EVENTS_PATH)
    return metrics or {}

@app.get("/", response_class=HTMLResponse)
async def index(request: Request, session: Session = Depends(get_db)):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"recent_files": get_recent_files(session)}
    )


@app.get("/files/{file_id}", response_class=HTMLResponse)
async def view_file(
    file_id: int,
    request: Request,
    warning : str | None = None,
    db: Session = Depends(get_db),
):
    try:
        loaded = load_file_from_db(db, file_id)
    except SQLAlchemyError:
        loaded = None

    if not loaded:
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "recent_files": get_recent_files(db),
                "error":f"Файл с ID={file_id} не найден.",
            }
        )

    db_file, df, thr_events, ml_events = loaded

    return render_analysis_response(
        request=request,
        db=db,
        df=df,
        thr_events=thr_events,
        ml_events=ml_events,
        filename=db_file.filename,
        file_id=db_file.id,
        warning=warning,
    )

@app.post("/upload", response_class=HTMLResponse)
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    recent_files = get_recent_files(db)

    if not file.filename.endswith(".csv"):
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context = {
                "recent_files": recent_files,
                "error": "Некорректное расширение файла. Загрузите файл в формате .csv",
            },
        )

    content = await file.read()
    df, error, warning = validate_telemetry_csv(content)

    if error:
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "recent_files": recent_files,
                "error": error,
                "filename": file.filename,
            },
        )

    # Чтение конфига с параметрами чувствительности нахождения аномалий
    cfg = load_config()

    # Делаем поиск аномалий 2-мя способами и сохраняем их
    thr_events = detect_anomalies_threshold(df, z_threshold=cfg["z_threshold"])
    ml_events = detect_anomalies_isolation_forest(df, contamination=cfg["contamination"])

    try:
        db_file = save_analysis_to_db(db, file.filename, df, thr_events, ml_events)
        redirect_url = f"/files/{db_file.id}"
        if warning:
            redirect_url += f"?warning={quote(warning)}"

        return RedirectResponse(url=redirect_url, status_code=303)
    except SQLAlchemyError as ex:
        db.rollback()
        print(f"[DB Warning] Ошибка сохранения в базу данных: {ex}")

        db_note = "База данных недоступна: анализ выполнен в автономном режиме (данные не сохранены в историю)."
        combined_warning = f"{warning}\n{db_note}" if warning else db_note

        return render_analysis_response(
            request=request,
            db=db,
            df=df,
            thr_events=thr_events,
            ml_events=ml_events,
            filename=file.filename,
            file_id=None,
            warning=combined_warning,
        )
