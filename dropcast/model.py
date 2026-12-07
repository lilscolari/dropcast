"""Prediction engine.

Two models, both trained on daily snapshots built from the history tables:
  1. Price forecast (linear regression, the MVP): the price HORIZON days from now.
  2. Drop classifier: probability the price falls by DROP_PCT or more at any point
     in the next HORIZON days. Logistic regression is the baseline; a random forest
     is also trained and kept if it scores better.

The "price" is the Buy Box price (what a shopper pays, shipping included), falling
back to the lowest new price for products with no Buy Box history.

The split is by time: train on older days, test on the most recent ones, with a
HORIZON-day gap between them so no training label peeks into the test period.
"""
import json, os
from datetime import datetime, timezone
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LinearRegression, LogisticRegression
from sklearn.metrics import mean_absolute_error, precision_score, recall_score, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

HORIZON = 14 # predict 14 days ahead
DROP_PCT = 10.0 # drop is falling 10% or more
TEST_DAYS = 90
SAMPLE_EVERY = 3 # use every 3rd day as a training row
FEATURES = ["ratio_mean7", "ratio_mean30", "ratio_mean90", "ratio_min90", "ratio_max90",
            "chg7", "chg30", "days_since_change", "log_rank", "rank_chg30", "offers", "offers_chg30",
            "rating", "month", "days_to_bf", "in_bf_window", "in_prime_window"]


def load_history(source):
    """source: a DuckDB connection, or a list of cleaned batch folders."""
    if hasattr(source, "execute"):
        q = lambda sql: source.execute(sql).df()
        prices = q("SELECT asin, ts, price_type, price_cents FROM price_history WHERE price_type IN ('BUY_BOX','NEW')")
        ranks = q("""SELECT r.asin, r.ts, r.sales_rank FROM sales_rank_history r
                     JOIN products p ON p.asin = r.asin AND p.root_category_id = r.category_id""")
        offers = q("SELECT asin, ts, offer_count FROM offer_count_history WHERE condition = 'NEW'")
        ratings = q("SELECT asin, ts, rating FROM rating_history WHERE rating IS NOT NULL")
    else:
        from .clean import read_table
        cat = lambda name: pd.concat([read_table(d, name) for d in source], ignore_index=True)
        prices = cat("price_history"); prices = prices[prices.price_type.isin(["BUY_BOX", "NEW"])]
        prod = cat("products")[["asin", "root_category_id"]]
        ranks = cat("sales_rank_history").merge(prod, left_on=["asin", "category_id"],
                                                right_on=["asin", "root_category_id"])[["asin", "ts", "sales_rank"]]
        oc = cat("offer_count_history"); offers = oc[oc.condition == "NEW"][["asin", "ts", "offer_count"]]
        rt = cat("rating_history"); ratings = rt[rt.rating.notna()][["asin", "ts", "rating"]]
    return prices, ranks, offers, ratings


def _wide(df, col, days):
    """1 row per product and 1 column per day, with the last value of `col` for that product on that day."""
    d = df[["asin", "ts", col]].copy()
    d["day"] = pd.to_datetime(d["ts"]).dt.floor("D")
    d[col] = pd.to_numeric(d[col], errors="coerce").astype(float).fillna(-1e18)
    d = d.sort_values("ts", kind="stable").drop_duplicates(["asin", "day"], keep="last")
    w = d.pivot(index="asin", columns="day", values=col).reindex(columns=days)
    w = w.ffill(axis=1)
    return w.mask(w <= -1e17)


def build_panel(prices, ranks, offers, ratings, window_days=730):
    first = pd.to_datetime(prices.ts).min().floor("D")
    end = pd.to_datetime(prices.ts).max().floor("D")
    start = max(first, end - pd.Timedelta(days=window_days))
    warm = max(first, start - pd.Timedelta(days=120)) # extra days so 90-day averages are ready at `start`
    days = pd.date_range(warm, end, freq="D")

    def trim(df):
        """Drop changes older than `warm`, except each product's last one, which is moved to
        `warm` so the value in effect at that moment still carries forward."""
        df = df.assign(ts=pd.to_datetime(df.ts)).sort_values("ts", kind="stable")
        last_before = df[df.ts < warm].groupby("asin").tail(1).assign(ts=warm)
        return pd.concat([last_before, df[df.ts >= warm]]).sort_values("ts", kind="stable")
    prices = pd.concat([trim(prices[prices.price_type == t]) for t in prices.price_type.unique()])
    ranks, offers, ratings = trim(ranks), trim(offers), trim(ratings)

    bb = _wide(prices[prices.price_type == "BUY_BOX"], "price_cents", days)
    new = _wide(prices[prices.price_type == "NEW"], "price_cents", days).reindex(bb.index.union(prices.asin.unique()))
    P = bb.reindex(new.index).combine_first(new) # Buy Box, else lowest new
    asins = P.index
    R = _wide(ranks, "sales_rank", days).reindex(asins)
    O = _wide(offers, "offer_count", days).reindex(asins)
    S = _wide(ratings, "rating", days).reindex(asins).ffill(axis=1)

    PT = P.T
    m7, m30, m90 = (PT.rolling(w, min_periods=max(3, w // 3)).mean().T for w in (7, 30, 90))
    mn90 = PT.rolling(90, min_periods=30).min().T
    mx90 = PT.rolling(90, min_periods=30).max().T
    # days since the price last changed
    arr = PT.to_numpy()
    since = np.zeros_like(arr)
    for i in range(1, arr.shape[0]):
        same = (arr[i] == arr[i - 1]) | (np.isnan(arr[i]) & np.isnan(arr[i - 1]))
        since[i] = np.where(same, since[i - 1] + 1, 0)
    since = pd.DataFrame(since, index=PT.index, columns=PT.columns).T

    # future targets
    fut = PT.shift(-HORIZON).T
    fut_min = PT[::-1].rolling(HORIZON, min_periods=HORIZON).min()[::-1].shift(-1).T  # min over next HORIZON days

    # calendar features per day
    cal = pd.DataFrame(index=days)
    cal["month"] = days.month
    def bf(y):
        nov1 = pd.Timestamp(y, 11, 1)
        return nov1 + pd.Timedelta(days=(3 - nov1.weekday()) % 7 + 22)
    nxt = [bf(d.year) if d <= bf(d.year) else bf(d.year + 1) for d in days]
    cal["days_to_bf"] = [(n - d).days for n, d in zip(nxt, days)]
    cal["in_bf_window"] = [int(abs((bf(d.year) - d).days) <= 4) for d in days]
    cal["in_prime_window"] = ((days.month == 7) & (days.day >= 8) & (days.day <= 17)).astype(int)

    def stack(df, name):
        try:
            s = df.stack(future_stack=True)
        except TypeError:
            s = df.stack(dropna=False)
        return s.rename(name)

    cols = {
        "price": P, "ratio_mean7": P / m7, "ratio_mean30": P / m30, "ratio_mean90": P / m90,
        "ratio_min90": P / mn90, "ratio_max90": P / mx90,
        "chg7": P / P.shift(7, axis=1) - 1, "chg30": P / P.shift(30, axis=1) - 1,
        "days_since_change": since, "log_rank": np.log1p(R), "rank_chg30": np.log1p(R) - np.log1p(R.shift(30, axis=1)),
        "offers": O, "offers_chg30": O - O.shift(30, axis=1), "rating": S,
        "future_price": fut, "future_min": fut_min,
    }
    panel = pd.concat([stack(v, k) for k, v in cols.items()], axis=1)
    panel.index.names = ["asin", "day"]
    panel = panel.reset_index().merge(cal, left_on="day", right_index=True)
    panel["y_ratio"] = panel.future_price / panel.price
    panel["y_drop"] = (panel.future_min <= panel.price * (1 - DROP_PCT / 100)).astype(float)
    panel.loc[panel.future_min.isna() | panel.price.isna(), "y_drop"] = np.nan
    return panel[panel.day >= start].reset_index(drop=True)


def train(panel, model_dir):
    import joblib
    os.makedirs(model_dir, exist_ok=True)
    ok = panel.dropna(subset=FEATURES + ["price"])
    labeled = ok.dropna(subset=["y_ratio", "y_drop"])
    last_day = labeled.day.max()
    test_start = last_day - pd.Timedelta(days=TEST_DAYS)
    train_end = test_start - pd.Timedelta(days=HORIZON)
    keep = (labeled.day - labeled.day.min()).dt.days % SAMPLE_EVERY == 0
    tr = labeled[keep & (labeled.day < train_end)]
    te = labeled[keep & (labeled.day >= test_start)]
    X, Xt = tr[FEATURES], te[FEATURES]
    metrics = {"train_rows": len(tr), "test_rows": len(te), "products": int(ok.asin.nunique()),
               "train_until": str(train_end.date()), "test_from": str(test_start.date()),
               "test_drop_rate": round(float(te.y_drop.mean()), 3)}

    # 1. price forecast: predict future/current ratio, then convert back to a price
    reg = make_pipeline(StandardScaler(), LinearRegression()).fit(X, tr.y_ratio)
    pred_price = reg.predict(Xt) * te.price
    metrics["price_forecast"] = {
        "model": "LinearRegression",
        "mae_dollars": round(mean_absolute_error(te.future_price, pred_price) / 100, 2),
        "baseline_no_change_mae_dollars": round(mean_absolute_error(te.future_price, te.price) / 100, 2),
    }

    # 2. drop classifier: baseline logistic regression vs random forest, keep the better one
    cands = {
        "LogisticRegression": make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000)),
        "RandomForest": RandomForestClassifier(n_estimators=200, max_depth=10, min_samples_leaf=50,
                                               n_jobs=-1, random_state=0),
    }
    scores = {}
    for name, m in cands.items():
        m.fit(X, tr.y_drop.astype(int))
        p = m.predict_proba(Xt)[:, 1]
        scores[name] = {"roc_auc": round(roc_auc_score(te.y_drop, p), 3),
                        "precision_at_0.5": round(precision_score(te.y_drop, p >= 0.5, zero_division=0), 3),
                        "recall_at_0.5": round(recall_score(te.y_drop, p >= 0.5, zero_division=0), 3)}
    best = max(scores, key=lambda k: scores[k]["roc_auc"])
    metrics["drop_classifier"] = {"models": scores, "chosen": best}

    # refit both on all labeled data before scoring today's products
    allX = labeled[keep][FEATURES]
    reg.fit(allX, labeled[keep].y_ratio)
    clf = cands[best].fit(allX, labeled[keep].y_drop.astype(int))
    joblib.dump({"price_model": reg, "drop_model": clf, "features": FEATURES,
                 "horizon_days": HORIZON, "drop_pct": DROP_PCT}, os.path.join(model_dir, "dropcast_models.joblib"))
    with open(os.path.join(model_dir, "metrics.json"), "w") as f:
        json.dump(metrics, f, indent=2)
    return reg, clf, metrics


def score_latest(panel, reg, clf, model_version):
    """One prediction per product, from its most recent day of data."""
    latest = panel[panel.day == panel.day.max()].dropna(subset=FEATURES + ["price"])
    created = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    return pd.DataFrame({
        "asin": latest.asin.values,
        "created_at": created,
        "model_version": model_version,
        "horizon_days": HORIZON,
        "drop_threshold_pct": DROP_PCT,
        "prob_drop": np.round(clf.predict_proba(latest[FEATURES])[:, 1], 4),
        "predicted_price_cents": np.round(reg.predict(latest[FEATURES]) * latest.price.values).astype(int),
        "current_price_cents": latest.price.round().astype(int).values,
    })
