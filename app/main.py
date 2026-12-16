import os
import json

from pandas import to_datetime, DataFrame
import plotly.graph_objects as go
from fastapi import FastAPI, File, Request, UploadFile, Depends, Cookie, Form
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy.orm import Session
from urllib.parse import quote
from sqlalchemy.exc import SQLAlchemyError
from datetime import datetime

from app.validate import validate_telemetry_csv
from app.analyze import detect_anomalies_threshold, detect_anomalies_isolation_forest, compare_events

from db import get_db, init_database
from db.crud import load_file_from_db, save_analysis_to_db, update_event_review_in_db
from db.models import TelemetryFile, AuditLog, User

app = FastAPI(title="Мониторинг аномалий оборудования")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_PATH = os.path.dirname(BASE_DIR)
REF_EVENTS_PATH = os.path.join(ROOT_PATH, "tests", "fixtures", "reference_events.csv")

CONFIG_PATH = os.path.join(ROOT_PATH, "config.json")

templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

def get_current_user(db: Session, username: str | None) -> dict:
    """Возвращает словарь с данными активного пользователя из БД (по умолчанию engineer_1)."""
    target_name = username or "engineer_1"
    try:
        user = db.query(User).filter(User.username == target_name).first()
        if not user:
            user = db.query(User).first()
        if user:
            return {"id": user.id, "username": user.username, "role": user.role.name}
    except SQLAlchemyError:
        pass
    return {"id": None, "username": "engineer_1", "role": "engineer"}

def get_all_users(db: Session) -> list[dict]:
    """Список всех пользователей из БД для переключателя в шапке."""
    try:
        users = db.query(User).order_by(User.id).all()
        return [{"username": u.username, "role": u.role.name} for u in users]
    except SQLAlchemyError:
        return [{"username": "engineer_1", "role": "engineer"}]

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
    active_username: str | None = None,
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
            "current_user": get_current_user(db, active_username),
            "all_users": get_all_users(db),
            "config": load_config(),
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
async def recalculate_metrics(
    payload: RecalculateRequest,
    db: Session = Depends(get_db),
    active_username: str | None = Cookie(default="engineer_1"),
):
    """Честный пересчёт метрик сравнения с эталоном через compare_events после ручной фильтрации."""
    current_user = get_current_user(db, active_username)

    if payload.toggled_db_id is not None:
        if current_user["role"] == "operator":
            return Response(content="Оператору запрещено изменять статус событий", status_code=403)
        if payload.new_status in ("confirmed", "false_alarm"):
            try:
                update_event_review_in_db(db, payload.toggled_db_id, payload.new_status, user_id=current_user["id"])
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
async def index(
    request: Request,
    active_username: str | None = Cookie(default="engineer_1"),
    session: Session = Depends(get_db)
):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "recent_files": get_recent_files(session),
            "current_user": get_current_user(session, active_username),
            "all_users": get_all_users(session),
            "config": load_config(),
        }
    )

@app.post("/set-user")
async def set_user(request: Request, username: str = Form(...)):
    """Сохраняет выбранного пользователя в cookie и возвращает на текущую страницу."""
    referer = request.headers.get("referer") or "/"
    response = RedirectResponse(url=referer, status_code=303)
    response.set_cookie(key="active_username", value=username, httponly=True)
    return response

@app.post("/api/update-config")
async def update_config(
    request: Request,
    z_threshold: float = Form(...),
    contamination: float = Form(...),
    active_username: str | None = Cookie(default="engineer_1"),
    db: Session = Depends(get_db),
):
    """Изменение чувствительности алгоритмов (доступно только для роли researcher)."""
    current_user = get_current_user(db, active_username)
    if current_user["role"] != "researcher":
        return Response(content="Недостаточно прав: изменение параметров доступно только Исследователю.", status_code=403)

    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump({"z_threshold": z_threshold, "contamination": contamination}, f, indent=4)

    try:
        db.add(
            AuditLog(
                user_id=current_user["id"],
                action="UPDATE_CONFIG",
                details=f"Обновлены параметры чувствительности: z_threshold={z_threshold}, contamination={contamination}",
            )
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()

    referer = request.headers.get("referer") or "/"
    return RedirectResponse(url=referer, status_code=303)

@app.get("/files/{file_id}", response_class=HTMLResponse)
async def view_file(
    file_id: int,
    request: Request,
    warning : str | None = None,
    db: Session = Depends(get_db),
    active_username: str | None = Cookie(default="engineer_1"),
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
                "current_user": get_current_user(db, active_username),
                "all_users": get_all_users(db),
                "config": load_config(),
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
        active_username=active_username
    )

@app.post("/upload", response_class=HTMLResponse)
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    active_username: str | None = Cookie(default="engineer_1"),
):
    """Загрузка CSV файлов"""
    current_user = get_current_user(db, active_username)

    recent_files = get_recent_files(db)

    if not file.filename.endswith(".csv"):
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context = {
                "recent_files": recent_files,
                "error": "Некорректное расширение файла. Загрузите файл в формате .csv",
                "current_user": current_user,
                "all_users": get_all_users(db),
                "config": load_config(),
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
                "current_user": current_user,
                "all_users": get_all_users(db),
                "config": load_config(),
            },
        )

    # Чтение конфига с параметрами чувствительности нахождения аномалий
    cfg = load_config()

    # Делаем поиск аномалий 2-мя способами и сохраняем их
    thr_events = detect_anomalies_threshold(df, z_threshold=cfg["z_threshold"])
    ml_events = detect_anomalies_isolation_forest(df, contamination=cfg["contamination"])

    try:
        db_file = save_analysis_to_db(db, file.filename, df, thr_events, ml_events, user_id=current_user["id"])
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
            active_username=active_username
        )

@app.get("/files/{file_id}/export")
async def export_report(
    file_id: int,
    start: str | None = None,
    end: str | None = None,
    db: Session = Depends(get_db),
    active_username: str | None = Cookie(default="engineer_1"),
):
    """Формирует и скачивает итоговый HTML-отчёт по выбранному файлу и периоду (Ф-08 / Экран И-05)."""
    current_user = get_current_user(db, active_username)

    loaded = load_file_from_db(db, file_id)
    if not loaded:
        return Response(content="Файл не найден в базе данных", status_code=404)

    db_file, df, thr_events, ml_events = loaded

    # Фильтруем ряд и события по выбранному периоду, если переданы start и end
    period_start = to_datetime(start) if start else df["timestamp"].min()
    period_end = to_datetime(end) if end else df["timestamp"].max()

    df_period = df[(df["timestamp"] >= period_start) & (df["timestamp"] <= period_end)]

    def filter_events(events: list[dict]) -> list[dict]:
        return [
            e for e in events
            if (e["start_time"] <= period_end) and (e["end_time"] >= period_start)
        ]

    thr_period = filter_events(thr_events)
    ml_period = filter_events(ml_events)

    # # Считаем статистику по подтверждённым и ложным событиям за период
    # thr_confirmed = [e for e in thr_period if e.get("review_status") != "false_alarm"]
    # ml_confirmed = [e for e in ml_period if e.get("review_status") != "false_alarm"]

    # Пишем действие в журнал аудита (AuditLog)
    try:
        user = db.query(User).filter(User.username == "engineer_1").first()
        db.add(
            AuditLog(
                user_id=current_user["id"],
                action="EXPORT_REPORT",
                details=f"Экспортирован итоговый отчёт по файлу '{db_file.filename}' (ID={file_id}) за период {period_start} — {period_end}",
            )
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()

    def build_events_rows(events: list[dict]) -> str:
        if not events:
            return "<tr><td colspan='6' style='text-align:center;'>Событий за выбранный период не обнаружено</td></tr>"
        rows_html = []
        for e in events:
            is_false = e.get("review_status") == "false_alarm"
            status_text = "Ложная тревога" if is_false else "Подтверждено"
            row_style = "color: #991b1b; text-decoration: line-through;" if is_false else ""
            rows_html.append(
                f"<tr style='{row_style}'>"
                f"<td>{e['event_id']}</td>"
                f"<td><b>{e['parameter_name']}</b></td>"
                f"<td>{e['start_time']}</td>"
                f"<td>{e['end_time']} ({e['duration_min']} мин.)</td>"
                f"<td>{e['peak_value']} ({e['deviation']:+})</td>"
                f"<td>{status_text}</td>"
                f"</tr>"
            )
        return "\n".join(rows_html)

    report_html = f"""<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <title>Итоговый отчёт — {db_file.filename}</title>
    <style>
        body {{ font-family: Arial, sans-serif; max-width: 960px; margin: 30px auto; color: #1e293b; line-height: 1.5; }}
        h1 {{ border-bottom: 2px solid #2563eb; padding-bottom: 10px; font-size: 22px; }}
        h2 {{ font-size: 17px; margin-top: 25px; color: #0f172a; }}
        .meta {{ background: #f8fafc; border: 1px solid #cbd5e1; padding: 15px; border-radius: 6px; }}
        table {{ width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 13px; }}
        th, td {{ border: 1px solid #cbd5e1; padding: 8px 10px; text-align: left; }}
        th {{ background: #f1f5f9; }}
    </style>
</head>
<body>
    <h1>Итоговый отчёт по мониторингу аномалий оборудования</h1>
    <div class="meta">
        <b>Файл телеметрии:</b> {db_file.filename} (ID в БД: #{db_file.id})<br>
        <b>Идентификатор оборудования:</b> {db_file.device_id}<br>
        <b>Анализируемый период:</b> {period_start} &mdash; {period_end} (измерений в периоде: {len(df_period)})<br>
        <b>Дата формирования отчёта:</b> {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
    </div>

    <h2>1. Журнал событий: Пороговый метод</h2>
    <table>
        <thead>
            <tr><th>№</th><th>Параметр</th><th>Начало</th><th>Конец (Длит.)</th><th>Пик (Откл.)</th><th>Статус проверки</th></tr>
        </thead>
        <tbody>{build_events_rows(thr_period)}</tbody>
    </table>

    <h2>2. Журнал событий: Isolation Forest</h2>
    <table>
        <thead>
            <tr><th>№</th><th>Параметр</th><th>Начало</th><th>Конец (Длит.)</th><th>Пик (Откл.)</th><th>Статус проверки</th></tr>
        </thead>
        <tbody>{build_events_rows(ml_period)}</tbody>
    </table>
</body>
</html>"""

    safe_name = f"report_file_{file_id}.html"
    return Response(
        content=report_html.encode("utf-8"),
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
    )
