import os

# tensorflow's bundled protobuf stubs are out of date vs the protobuf package
# installed in this env; pure-python parsing avoids the C++ descriptor crash.
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import yfinance as yf
from tensorflow import keras
from tensorflow.keras import layers

TICKER = "QQQ"
LOOKBACK_DAYS = 30          # Yahoo only serves 1m bars for the trailing ~30 days
CHUNK_DAYS = 7              # Yahoo caps 1m requests at 8 days/request; 7 stays safely under that
INPUT_START, INPUT_END = "09:30", "15:49"   # regular session open through last input minute
TARGET_START, TARGET_END = "15:50", "16:05"  # 16 one-minute bars to predict
INPUT_LEN = 380
TARGET_LEN = 16
TEST_DAYS = 4               # most recent complete days held out for evaluation


def fetch_minute_bars(ticker=TICKER, lookback_days=LOOKBACK_DAYS, chunk_days=CHUNK_DAYS):
    end = datetime.utcnow()
    start = end - timedelta(days=lookback_days)
    chunks = []
    cursor = start
    while cursor < end:
        chunk_end = min(cursor + timedelta(days=chunk_days), end)
        data = yf.download(
            ticker, start=cursor, end=chunk_end, interval="1m",
            prepost=True, auto_adjust=False, progress=False,
        )
        if not data.empty:
            data.columns = data.columns.get_level_values(0)
            chunks.append(data)
        cursor = chunk_end
    bars = pd.concat(chunks).sort_index()
    bars = bars[~bars.index.duplicated(keep="first")]
    bars.index = bars.index.tz_convert("America/New_York")
    return bars


def get_gap_dates(ticker=TICKER, start="2026-01-01", end=None,
                   threshold_open_to_close=1.5, threshold_prevclose_to_open=1.0):
    end = end or datetime.utcnow().strftime("%Y-%m-%d")
    daily = yf.download(ticker, start=start, end=end, auto_adjust=False, progress=False)
    daily.columns = daily.columns.get_level_values(0)
    open_to_close = (daily["Close"] / daily["Open"] - 1) * 100
    prevclose_to_open = (daily["Open"] / daily["Close"].shift(1) - 1) * 100
    hits = daily[(open_to_close.abs() >= threshold_open_to_close) |
                 (prevclose_to_open.abs() >= threshold_prevclose_to_open)]
    return set(hits.index.date)


def _full_minute_grid(date, start_time, end_time, tz):
    start_ts = pd.Timestamp.combine(date, pd.Timestamp(start_time).time()).tz_localize(tz)
    end_ts = pd.Timestamp.combine(date, pd.Timestamp(end_time).time()).tz_localize(tz)
    return pd.date_range(start_ts, end_ts, freq="min")


def build_daily_sequences(bars):
    X, y, dates = [], [], []
    today = datetime.now().date()
    for date, day in bars.groupby(bars.index.date):
        if date >= today:
            continue  # exclude the still-in-progress trading day

        in_grid = _full_minute_grid(date, INPUT_START, INPUT_END, bars.index.tz)
        tgt_grid = _full_minute_grid(date, TARGET_START, TARGET_END, bars.index.tz)

        in_close = day["Close"].reindex(in_grid).ffill().bfill()
        tgt_close = day["Close"].reindex(tgt_grid).ffill()

        # skip days missing too much of either window (holidays, early closes, thin post-market)
        if in_close.isna().any() or tgt_close.isna().sum() > 2:
            continue
        tgt_close = tgt_close.ffill().bfill()

        anchor = in_close.iloc[-1]  # 3:49pm close — normalize both windows relative to this
        X.append((in_close.values / anchor - 1) * 100)
        y.append((tgt_close.values / anchor - 1) * 100)
        dates.append(date)

    return np.array(X), np.array(y), dates


def build_model(input_len=INPUT_LEN, output_len=TARGET_LEN):
    model = keras.Sequential([
        keras.Input(shape=(input_len, 1)),
        layers.LSTM(64, return_sequences=True),
        layers.LSTM(32),
        layers.Dense(output_len),
    ])
    model.compile(optimizer="adam", loss="mse", metrics=["mae"])
    return model


def main():
    print(f"Fetching 1m bars for {TICKER} (last {LOOKBACK_DAYS} days)...")
    bars = fetch_minute_bars()
    gap_dates = get_gap_dates()

    X, y, dates = build_daily_sequences(bars)
    print(f"Usable trading days: {len(dates)} -> {dates}")
    if len(dates) <= TEST_DAYS:
        raise SystemExit("Not enough complete trading days to hold out a test set.")

    X = X[..., np.newaxis]
    n_test = TEST_DAYS
    X_train, X_test = X[:-n_test], X[-n_test:]
    y_train, y_test = y[:-n_test], y[-n_test:]
    dates_train, dates_test = dates[:-n_test], dates[-n_test:]

    model = build_model()
    model.fit(
        X_train, y_train,
        epochs=200, batch_size=4, verbose=0,
        validation_split=0.2 if len(X_train) >= 5 else 0.0,
        callbacks=[keras.callbacks.EarlyStopping(patience=20, restore_best_weights=True, monitor="loss")],
    )

    preds = model.predict(X_test, verbose=0)

    target_minutes = pd.date_range("15:50", "16:05", freq="min").strftime("%H:%M")
    rows = []
    for date, anchor, actual_pct, pred_pct in zip(
        dates_test,
        bars.groupby(bars.index.date).apply(lambda d: d["Close"].reindex(
            _full_minute_grid(d.index.date[0], INPUT_START, INPUT_END, bars.index.tz)
        ).ffill().bfill().iloc[-1]).loc[dates_test],
        y_test, preds,
    ):
        for minute, a_pct, p_pct in zip(target_minutes, actual_pct, pred_pct):
            rows.append({
                "date": date,
                "minute": minute,
                "is_gap_day": date in gap_dates,
                "actual_close": round(anchor * (1 + a_pct / 100), 2),
                "predicted_close": round(anchor * (1 + p_pct / 100), 2),
            })

    out = pd.DataFrame(rows)
    mae = (out["actual_close"] - out["predicted_close"]).abs().mean()
    print(f"\nTest-set MAE: ${mae:.3f} over {n_test} day(s)")
    print(out.to_string(index=False))

    data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    os.makedirs(data_dir, exist_ok=True)
    out.to_csv(os.path.join(data_dir, "lstm_minute_predictions.csv"), index=False)


if __name__ == "__main__":
    main()
