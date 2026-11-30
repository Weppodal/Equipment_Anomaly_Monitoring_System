import os
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from app.validate import NUMERIC_COLUMNS

def _build_events_from_mask(df: pd.DataFrame, param_masks: dict[str, pd.Series]) -> list[dict]:
    """
    Шаг А-04 ТЗ: Объединяет соседние аномальные точки в целостные события.
    """
    events = []
    device_id = str(df["device_id"].iat[0])

    for param, mask in param_masks.items():
        if not mask.any():
            continue

        # Вычисляем нормальный базовый уровень по медианному значению
        baseline = float(df[param].median())

        # Нумеруем непрерывные группы (островки) True в маске
        group_ids = (mask != mask.shift()).cumsum()
        for _, group_df in df[mask].groupby(group_ids):
            if len(group_df) < 2: # Отсечение одиночных аномалий
                continue

            start_time = group_df["timestamp"].min()
            end_time = group_df["timestamp"].max()

            # Находим точку максимального отклонения от базового уровня
            deviations = group_df[param] - baseline
            max_diff_idx = deviations.abs().idxmax()
            peak_val = float(group_df.loc[max_diff_idx, param])
            max_diff = float(deviations.loc[max_diff_idx])

            events.append({
                "device_id": device_id,
                "parameter_name": param,
                "start_time": start_time,
                "end_time": end_time,
                "duration_min": int((end_time - start_time).total_seconds() // 60) + 1,
                "peak_value": round(peak_val, 3),
                "deviation": round(max_diff, 3),
            })

    # Сортируем все события по времени начала и присваиваем порядковый ID
    events.sort(key=lambda x: x["start_time"])
    for idx, ev in enumerate(events, start=1):
        ev["event_id"] = idx

    return events


def detect_anomalies_threshold(df: pd.DataFrame, z_threshold: float = 4.5) -> list[dict]:
    """
    Метод 1 (Базовый): Пороговая схема на основе робастного Z-score (медиана и MAD).
    Используем медиану вместо среднего, чтобы резкие пики не размывали порог нормы.
    """
    param_masks = {}
    for col in NUMERIC_COLUMNS:
        series = df[col]
        median = series.median()

        abs_diff = (series - median).abs() # абсолютное отклонение

        # MAD (медианное абсолютное отклонение), переведённое в масштаб стандартного отклонения
        mad = abs_diff.median()
        robust_std = 1.4826 * mad if mad > 0 else df[col].std()

        z_scores = abs_diff / robust_std
        param_masks[col] = z_scores > z_threshold

    return _build_events_from_mask(df, param_masks)


def detect_anomalies_isolation_forest(df: pd.DataFrame, contamination: float = 0.015) -> list[dict]:
    """
    Метод 2 (ML): Isolation Forest по всем 4 параметрам одновременно.
    Для каждой найденной аномальной точки определяет датчик с наибольшим относительным отклонением.
    """
    X = df[NUMERIC_COLUMNS].copy()

    # Нормализуем признаки перед подачей в модель, чтобы датчики с разными шкалами (65°C и 1.8 мм/с) были равноправны
    z_df = pd.DataFrame(index=df.index)
    for col in NUMERIC_COLUMNS:
        series = df[col]
        median = series.median()

        abs_diff = (series - median).abs() # абсолютное отклонение

        mad = np.median(abs_diff)
        robust_std = 1.4826 * mad if mad > 0 else series.std()
        z_df[col] = abs_diff / robust_std

    model = IsolationForest(n_estimators=200, contamination=contamination, random_state=42)
    preds = model.fit_predict(z_df)  # -1 = аномалия, 1 = норма
    is_ml_anomaly = pd.Series(preds == -1, index=df.index)

    # Распределяем найденные ML-аномалии по тому датчику, который отклонился сильнее всего
    dominant_param = z_df.idxmax(axis=1)
    param_masks = {}
    for col in NUMERIC_COLUMNS:
        param_masks[col] = is_ml_anomaly & (dominant_param == col)

    return _build_events_from_mask(df, param_masks)


def compare_events(detected_events: list[dict], df: pd.DataFrame, ref_path: str, tolerance_min: int = 5) -> dict | None:
    """
    Сравнение найденных событий с эталонной разметкой (Критерии К-02 и К-03 ТЗ).
    Событие считается найденным, если совпадает параметр и интервалы пересекаются с допуском tolerance_min.
    """
    if not os.path.exists(ref_path):
        return None

    ref_df = pd.read_csv(ref_path)
    ref_df["start_time"] = pd.to_datetime(ref_df["start_time"])
    ref_df["end_time"] = pd.to_datetime(ref_df["end_time"])

    tol = pd.Timedelta(minutes=tolerance_min)
    matched_ref_ids = set()
    matched_det_ids = set()

    for _, ref_row in ref_df.iterrows():
        for det in detected_events:
            if det["parameter_name"] != ref_row["parameter_name"]:
                continue
            # Проверяем пересечение временных интервалов с учётом допуска +-5 минут
            if (det["start_time"] <= ref_row["end_time"] + tol) and (det["end_time"] >= ref_row["start_time"] - tol):
                matched_ref_ids.add(int(ref_row["event_id"]))
                matched_det_ids.add(det["event_id"])

    ref_count = len(ref_df)
    found_count = len(matched_ref_ids)
    missed_count = ref_count - found_count
    false_alarms = len(detected_events) - len(matched_det_ids)

    # Считаем длительность нормальной работы в часах (для Критерия К-03: ложных тревог в час)
    total_hours = len(df) / 60.0
    false_alarms_per_hour = round(false_alarms / total_hours, 4) if total_hours > 0 else 0.0

    return {
        "ref_count": ref_count,
        "found": found_count,
        "missed": missed_count,
        "false_alarms": false_alarms,
        "false_alarms_per_hour": false_alarms_per_hour,
        "k02_passed": found_count >= 8,  # Критерий К-02: не менее 8 из 10+
    }
