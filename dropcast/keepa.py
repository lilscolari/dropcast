"""Keepa format helpers: time conversion and the csv history index map.

Keepa stores time as "Keepa minutes" (minutes since 2011-01-01 00:00 UTC) and
prices as integers in cents, with -1 meaning "no offer / no data".
"""
import numpy as np

KEEPA_EPOCH_UNIX_MIN = 21_564_000  # 2011-01-01 00:00 UTC in Unix minutes

PRICE_TYPES = {
    0: ("AMAZON", 2),
    1: ("NEW", 2),
    2: ("USED", 2),
    4: ("LIST", 2),
    10: ("NEW_FBA", 2),
    18: ("BUY_BOX", 3),
}
SALES_RANK = 3
COUNT_NEW = 11
COUNT_USED = 12
RATING = 16 # stored as rating * 10 (45 = 4.5 stars)
COUNT_REVIEWS = 17


def keepa_to_datetime(keepa_min):
    """Keepa minutes (int or array) -> numpy datetime64[m] in UTC."""
    return (np.asarray(keepa_min, dtype=np.int64) + KEEPA_EPOCH_UNIX_MIN).astype("datetime64[m]")

def split_series(arr, width=2):
    """Flat Keepa csv array -> (times, values). For width 3, value = price + shipping."""
    if not arr:
        return np.array([], dtype=np.int64), np.array([], dtype=np.int64)
    a = np.asarray(arr, dtype=np.int64)
    a = a[: len(a) - len(a) % width].reshape(-1, width) # ignore extra values at the end
    t = a[:, 0] # time
    v = a[:, 1].copy() # price
    if width == 3:
        ship = a[:, 2] # shipping price
        ok = (v >= 0) & (ship >= 0) # mask out any entries with no price or no shipping
        v = np.where(ok, v + ship, -1) # combine price and shipping
    return t, v
