"""基础工具：UTC 时间解析/格式化、JSON 读写、JSON 语义值比较。"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc

# 表示“状态中不存在该键”的哨兵（与值 None 区分）。
MISSING = object()


def parse_ts(value: str | datetime | None) -> datetime | None:
    """把 ISO-8601 字符串（支持结尾 Z）解析为带时区的 UTC datetime。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def iso_ts(dt: datetime) -> str:
    """格式化为带 Z 的 ISO-8601 字符串（秒精度）。"""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path: str | Path) -> Any:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: str | Path, obj: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return path


def append_jsonl(path: str | Path, rows: list[dict[str, Any]]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


def values_equal(a: Any, b: Any) -> bool:
    """JSON 语义相等；数值上容忍 1 与 1.0 的宽化差异，布尔不与数值混同。"""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    return a == b


def slug(key: str) -> str:
    """把配置键转成适合做 ID 的片段。"""
    return key.replace(".", "_").replace("/", "_").replace(" ", "_")
