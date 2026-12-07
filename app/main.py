import os
import json
from pandas import to_datetime, DataFrame
import plotly.graph_objects as go
from fastapi import FastAPI, File, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from app.validate import validate_telemetry_csv
from app.analyze import detect_anomalies_threshold, detect_anomalies_isolation_forest, compare_events
from pydantic import BaseModel

app = FastAPI(title="Мониторинг аномалий оборудования")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_PATH = os.path.dirname(BASE_DIR)
REF_EVENTS_PATH = os.path.join(ROOT_PATH, "tests", "fixtures", "reference_events.csv")

CONFIG_PATH = os.path.join(ROOT_PATH, "config.json")

templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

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

class RecalculateRequest(BaseModel):
    active_events: list[dict]
    total_rows: int

@app.post("/api/recalculate-compare")
async def recalculate_metrics(payload: RecalculateRequest):
    """Честный пересчёт метрик сравнения с эталоном через compare_events после ручной фильтрации."""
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
async def index(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


@app.post("/upload", response_class=HTMLResponse)
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
):
    if not file.filename.endswith(".csv"):
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context = {"error": "Некорректное расширение файла. Загрузите файл в формате .csv"},
        )

    content = await file.read()
    df, error, warning = validate_telemetry_csv(content)

    if error:
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "error": error,
                "filename": file.filename,
            },
        )

    # Чтение конфига с параметрами чувствительности нахождения аномалий
    cfg = load_config()

    # Делаем поиск аномалий 2-мя способами
    thr_events = detect_anomalies_threshold(df, z_threshold=cfg["z_threshold"])
    ml_events = detect_anomalies_isolation_forest(df, contamination=cfg["contamination"])

    # Сравниваем оба метода с эталонной разметкой событий
    thr_compare = compare_events(thr_events, df, REF_EVENTS_PATH)
    ml_compare = compare_events(ml_events, df, REF_EVENTS_PATH)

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
        (("Пороговый метод", thr_events, 0), ("ML Isolation Forest", ml_events, None))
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
        shapes = get_shapes_for("temperature", thr_events),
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
        "filename": file.filename,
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
        },
    )
