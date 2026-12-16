"""Build chat-format SFT data for the extractor from simulator ground truth.

  python -m resolver.data.sft --data data/raw/baseline --out data/sft/v1

Splits are by *shipment day* (time-ordered), not random rows, so the eval set is later in time
than training - the same direction production drift moves.
Outputs train/val/test .jsonl with {"messages": [...]} rows (Unsloth/TRL chat format).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from resolver.extract.prompt import build_messages, target_json
from resolver.schemas import Extraction
from resolver.taxonomy import Reason


def gt_extraction(row: dict) -> Extraction:
    def clean(v):
        return None if v is None or (isinstance(v, float) and pd.isna(v)) else v

    return Extraction(
        reason_code=Reason(row["gt_reason_code"]),
        port=clean(row.get("gt_port")),
        est_delay_hours=clean(row.get("gt_est_delay_hours")),
        hold_code=clean(row.get("gt_hold_code")),
        confidence=1.0,
    )


def to_example(row: dict) -> dict:
    msgs = build_messages(row["text"])
    msgs.append({"role": "assistant", "content": target_json(gt_extraction(row))})
    return {"messages": msgs, "notice_id": row["notice_id"], "drift_tag": row["drift_tag"]}


def build(notices: pd.DataFrame, none_keep: float = 0.35, seed: int = 0) -> pd.DataFrame:
    """Downsample routine NONE updates so the model sees enough disruptions."""
    df = notices.copy()
    is_none = df["gt_reason_code"] == Reason.NONE.value
    df = pd.concat([df[~is_none], df[is_none].sample(frac=none_keep, random_state=seed)])
    return df.sort_values("received_at")


def split_by_time(df: pd.DataFrame, val: float = 0.1, test: float = 0.1):
    df = df.sort_values("received_at")
    n = len(df)
    a, b = int(n * (1 - val - test)), int(n * (1 - test))
    return df.iloc[:a], df.iloc[a:b], df.iloc[b:]


def write_jsonl(df: pd.DataFrame, path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in df.to_dict("records"):
            f.write(json.dumps(to_example(row)) + "\n")
    return len(df)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--data", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--none-keep", type=float, default=0.35)
    args = p.parse_args(argv)
    notices = pd.read_parquet(Path(args.data) / "notices.parquet")
    df = build(notices, args.none_keep)
    out = Path(args.out)
    counts = {
        name: write_jsonl(part, out / f"{name}.jsonl")
        for name, part in zip(("train", "val", "test"), split_by_time(df), strict=True)
    }
    (out / "meta.json").write_text(json.dumps({"source": args.data, **counts}, indent=2))
    print(counts)


if __name__ == "__main__":
    main()
