"""Run production feature extraction, without OpenFace, to validate human maps."""
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest
import yaml
from kedro.io import AbstractDataset, DataCatalog, MemoryDataset
from kedro.runner import SequentialRunner

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "fatigued-face-space/src"))
from fatigued_face_space.common.au_map import au_map_int
from fatigued_face_space.pipelines.analyze.v1.pipelines import extract_all_features


class Partitions(AbstractDataset):
    """In-memory equivalent of PartitionedDataset's deferred-loading interface."""
    def __init__(self, data=None):
        self.data = data

    def _load(self):
        return {key: (lambda frame=frame: frame.copy()) for key, frame in self.data.items()}

    def _save(self, data):
        self.data = data

    def _describe(self):
        return {}


def test_production_pipeline_supports_every_selected_id():
    t = np.arange(180) / 30
    frame = pd.DataFrame({" timestamp": t, **{
        f" AU{au:02}_r": 1 + 0.2 * np.sin(t * 3) + 0.1 * np.sin(t * 19)
        for au in au_map_int}})
    pipeline = extract_all_features().from_inputs("cleansed_openface_timeseries")
    datasets = {"cleansed_openface_timeseries": Partitions({"dummy": frame}),
                "trend_residual_timeseries": Partitions(), "peak_timeseries": Partitions(),
                "movie_list": MemoryDataset(["dummy"])}
    params = {"trend.frac": .2, "trend.it": 1, "trend.delta": 0., "trend.return_sorted": False,
              "peak.mad_multiplier": 3., "peak.min_prominence": .1, "peak.max_width_seconds": None,
              "peak.min_distance_seconds": None, "peak.height_multiplier": 3., "peak.rel_height": .5}
    datasets.update({f"params:{k}": MemoryDataset(v) for k, v in params.items()})
    # MemoryDataset(None) means unsaved; use concrete valid options instead.
    datasets["params:peak.max_width_seconds"] = MemoryDataset(1.)
    datasets["params:peak.min_distance_seconds"] = MemoryDataset(.1)
    result = SequentialRunner().run(pipeline, DataCatalog(datasets))["integrated_feature"]
    if hasattr(result, "load"):
        result = result.load()
    assert result.index.tolist() == ["dummy"]
    assert result.columns.is_unique
    assert np.isfinite(result.to_numpy(dtype=float)).all()
    for path in (ROOT / "api/config/selected_features_map").glob("*/selected_features_map.yaml"):
        selected = yaml.safe_load(path.read_text(encoding="utf-8"))["selected_features"]
        missing = {entry["id"] for entry in selected} - set(result.columns)
        assert not missing, f"{path}: unsupported IDs: {sorted(missing)}"
    assert {"AU03_trend_mean"} - set(result.columns) == {"AU03_trend_mean"}
