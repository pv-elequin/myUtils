import os
import yfinance as yf
import pandas as pd

pd.set_option("display.max_rows", None)

df = yf.download("QQQ", start="2025-01-01", end="2026-11-20", auto_adjust=False)
df.columns = df.columns.get_level_values(0)  # flatten if multi-index

df["close_to_close"] = df["Close"].pct_change() * 100
df["open_to_close"] = (df["Close"] / df["Open"] - 1) * 100
df["prevclose_to_open"] = (df["Open"] / df["Close"].shift(1) - 1) * 100

threshold = 1.5
# hits = df[(df["close_to_close"].abs() >= threshold) | (df["open_to_close"].abs() >= threshold) | (df["prevclose_to_open"].abs() >= threshold)]
hits = df[((df["open_to_close"].abs() >= 3) | (df["prevclose_to_open"].abs() >= 3))]

output = hits[["Open", "Close", "close_to_close", "open_to_close", "prevclose_to_open"]].round(2)
print(output)

data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
os.makedirs(data_dir, exist_ok=True)
output.to_csv(os.path.join(data_dir, "analysis.csv"))