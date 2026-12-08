import numpy as np
import pandas as pd
import pytest


# Builds synthetic laps in load.laps_to_frame's shape; sectors 30 + 40 + 20 s plus small noise.
def make_laps(driver="AAA", team="T1", session="R", n=12, s=(30.0, 40.0, 20.0),
              noise=0.05, stint=1, start_lap=1, seed=0, **overrides):
    """Synthetic laps in the shape produced by ``load.laps_to_frame``."""
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n):
        s1, s2, s3 = (x + rng.normal(0, noise) for x in s)
        rows.append({
            "Year": 2024, "Event": "Test", "Session": session, "Driver": driver,
            "Team": team, "LapNumber": start_lap + i, "Stint": stint, "Compound": "MEDIUM",
            "TyreLife": float(i + 1), "TrackStatus": "1", "IsAccurate": True,
            "Deleted": False, "InPit": False, "S1": s1, "S2": s2, "S3": s3,
            "LapTime": s1 + s2 + s3,
        })
    df = pd.DataFrame(rows)
    for col, value in overrides.items():
        df[col] = value
    df["LapNumber"] = df["LapNumber"].astype("Int64")
    return df


# Fixture: hands make_laps to any test, so each test builds the exact laps it needs.
@pytest.fixture
def laps_factory():
    return make_laps


KEYS = ["Year", "Event", "Session", "Driver"]


# Builds a Q and an R session in which all nine cleaning rules fire, plus their classification.
def make_dataset():
    """Two sessions in which every rule fires at least once."""
    q = pd.concat([
        make_laps(driver="AAA", team="T1", session="Q", n=15, noise=0.02),
        make_laps(driver="BBB", team="T1", session="Q", n=12, s=(30.2, 40.1, 20.1), seed=1),
        make_laps(driver="CCC", team="T2", session="Q", n=10, s=(30.4, 40.3, 20.0), seed=2),
    ], ignore_index=True)
    q.loc[1, "Deleted"] = True
    q.loc[2, "InPit"] = True
    q.loc[3, "TrackStatus"] = "14"
    q.loc[4, "S1"] = np.nan                                 # imputed and used
    q.loc[5, ["S1", "S2"]] = np.nan                         # missing_timing
    q.loc[6, "LapTime"] += 0.5                              # timing_mismatch
    q.loc[7, ["S1", "S2", "S3", "LapTime"]] = [40.0, 50.0, 25.0, 115.0]  # slow_lap
    q.loc[8, "S2"] += 1.5                                   # sector_outlier
    q.loc[8, "LapTime"] += 1.5
    q.loc[16, ["S1", "S2", "S3"]] -= 1.0                    # BBB: not_counted
    q.loc[16, "LapTime"] -= 3.0

    r = pd.concat([
        make_laps(driver="AAA", team="T1", session="R", n=8, stint=1),
        make_laps(driver="AAA", team="T1", session="R", n=3, stint=2, start_lap=9, seed=3),
        make_laps(driver="BBB", team="T1", session="R", n=11, s=(30.3, 40.2, 20.2), seed=4),
    ], ignore_index=True)
    r.loc[5, "LapTime"] = np.nan                            # lap time rebuilt from sectors
    raw = pd.concat([q, r], ignore_index=True)

    official = raw[raw["Session"] == "Q"].drop(index=16).groupby(KEYS)["LapTime"].min()
    finished = raw[raw["Session"] == "R"].groupby(KEYS)["LapNumber"].max()
    rows = [dict(zip(KEYS, k), OfficialBest=v, Laps=np.nan, Status="") for k, v in official.items()]
    rows += [dict(zip(KEYS, k), OfficialBest=np.nan, Laps=float(v), Status="Finished")
             for k, v in finished.items()]
    classification = pd.DataFrame(rows).assign(Position=1.0, RaceTime=np.nan)
    return raw, classification


# Fixture: the two-session dataset above, as (laps, classification).
@pytest.fixture
def dataset():
    return make_dataset()
