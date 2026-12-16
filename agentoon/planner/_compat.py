"""Tiny shim of the constants/helpers the planner inherited from the original
stock project (paths.PARQUET_DB_DIR and utils.util.get_current_est). Vendored
here so the planner package is fully self-contained — no imports back into
the stock tree.
"""
from __future__ import annotations

import datetime
import os
from pathlib import Path

import pytz


EST_ZONE = pytz.timezone("US/Eastern")

PARQUET_DB_DIR = Path(os.environ.get("PLANNER_DATA_DIR")
                       or Path.home() / "data" / "planner-db")


def get_current_est() -> datetime.datetime:
    return datetime.datetime.now(EST_ZONE).replace(tzinfo=None)
