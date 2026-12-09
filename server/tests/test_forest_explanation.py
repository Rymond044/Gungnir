"""Explanation naming remains valid after a device disappears."""

import warnings
from datetime import UTC, datetime

import numpy as np

from gungnir_server import frame
from gungnir_server.detection.detectors import Context
from gungnir_server.detection.forest import ForestDetector
from gungnir_server.params import Params

P = Params()


def test_forest_explanation_ignores_absent_device_rows():
    class Model:
        threshold = 1.0
        cls = "interactive"
        trained_at = datetime(2026, 12, 6, tzinfo=UTC)

        def score(self, x):
            return np.full(len(x), 2.0)

        def z(self, x):
            return np.array([3.0, 2.0])

    f = frame.Frame(
        np.arange(20, dtype=np.int64) * 5000,
        [frame.SeriesMeta(1, "disk.util_ratio", "sda"), frame.SeriesMeta(2, "disk.util_ratio", "nvme0n1")],
        np.array([np.full(20, np.nan), np.full(20, 0.2)]),
    )
    det = ForestDetector(None, None, P, signals={"disk.util_ratio": "max"})
    det.models = {"interactive": Model()}
    ctx = Context(f, 0, np.full(20, "interactive", dtype=object), np.full(20, "balanced/ac", dtype=object), P)
    [evaluation] = det.evaluate(ctx)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        [named] = evaluation.name(int(np.flatnonzero(evaluation.flags)[0]))
    assert named.series_id == 2
