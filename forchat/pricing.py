"""价目表：把 token 换算成金额。

没有价目表时**明确返回 None**，报告里显示"未知"——不假装成本是 0。
价目表来源（按优先级）：
1. 显式传入的路径（CLI 的 `--pricing`）；
2. 环境变量 `FORCHAT_PRICING`；
3. 应用数据目录的 `pricing.json`，兼容当前目录的旧文件。

格式（金额单位看 `currency`）：
```json
{"models": {"deepseek-flash": {
  "currency": "CNY",
  "input_per_m": 2.0,
  "output_per_m": 8.0,
  "cache_hit_per_m": 0.04,
  "cache_miss_per_m": 2.0,
  "offpeak_multiplier": 0.5
}}}
```
`input_per_m` 是缓存未命中的兼容字段；有 `cache_hit_per_m`/`cache_miss_per_m` 时优先使用缓存分档。
`offpeak_multiplier` 用于空闲时段；默认 1.0。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .app_paths import app_data_dir

BEIJING = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class Price:
    input_per_m: float
    output_per_m: float
    cache_hit_per_m: float | None = None
    cache_miss_per_m: float | None = None
    currency: str = "USD"
    offpeak_multiplier: float = 1.0
    cache_write_per_m: float | None = None
    cache_write_12h_per_m: float | None = None
    long_context_threshold: int | None = None
    long_input_multiplier: float = 1.0
    long_output_multiplier: float = 1.0


class Pricing:
    def __init__(self, models: dict[str, Price] | None = None) -> None:
        self.models = dict(models or {})

    @classmethod
    def load(cls, path: Path | str | None = None) -> "Pricing":
        configured = path or os.environ.get("FORCHAT_PRICING")
        candidate = Path(configured) if configured else app_data_dir() / "pricing.json"
        if not configured and not candidate.is_file():
            candidate = Path("pricing.json")
        if not candidate.is_file():
            return cls()
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        models: dict[str, Price] = {}
        for name, item in (raw.get("models") or {}).items():
            try:
                models[str(name)] = Price(
                    input_per_m=float(item["input_per_m"]),
                    output_per_m=float(item["output_per_m"]),
                    cache_hit_per_m=(
                        float(item["cache_hit_per_m"])
                        if item.get("cache_hit_per_m") is not None else None
                    ),
                    cache_miss_per_m=(
                        float(item["cache_miss_per_m"])
                        if item.get("cache_miss_per_m") is not None else None
                    ),
                    currency=str(item.get("currency", "USD")),
                    offpeak_multiplier=float(item.get("offpeak_multiplier", 1.0)),
                    cache_write_per_m=float(item["cache_write_per_m"]) if item.get("cache_write_per_m") is not None else None,
                    cache_write_12h_per_m=float(item["cache_write_12h_per_m"]) if item.get("cache_write_12h_per_m") is not None else None,
                    long_context_threshold=int(item["long_context_threshold"]) if item.get("long_context_threshold") is not None else None,
                    long_input_multiplier=float(item.get("long_input_multiplier", 1.0)),
                    long_output_multiplier=float(item.get("long_output_multiplier", 1.0)),
                )
            except (KeyError, TypeError, ValueError):
                continue
        return cls(models)

    @staticmethod
    def is_peak(at: float | None = None) -> bool:
        """北京时间周一至周五 09:00-12:00 / 14:00-18:00 为高峰。"""
        moment = datetime.fromtimestamp(at, tz=BEIJING) if at is not None else datetime.now(BEIJING)
        if moment.weekday() >= 5:
            return False
        hour = moment.hour + moment.minute / 60
        return 9 <= hour < 12 or 14 <= hour < 18

    def cost(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cache_hit_tokens: int = 0,
        cache_miss_tokens: int = 0,
        at: float | None = None,
        *,
        cache_write_tokens: int = 0,
        cache_write_12h_tokens: int = 0,
    ) -> float | None:
        price = self.models.get(model)
        if price is None:
            return None
        prompt = max(0, int(prompt_tokens))
        completion = max(0, int(completion_tokens))
        hit = max(0, min(prompt, int(cache_hit_tokens)))
        miss = max(0, min(prompt - hit, int(cache_miss_tokens)))
        # Cache writes are part of the input, never extra input tokens.
        written = max(0, min(prompt - hit, int(cache_write_tokens)))
        extended = max(0, min(written, int(cache_write_12h_tokens)))
        ordinary = max(0, miss - written)
        unclassified = prompt - hit - written - ordinary
        hit_rate = price.cache_hit_per_m if price.cache_hit_per_m is not None else price.input_per_m
        miss_rate = price.cache_miss_per_m if price.cache_miss_per_m is not None else price.input_per_m
        write_rate = price.cache_write_per_m if price.cache_write_per_m is not None else miss_rate
        extended_rate = price.cache_write_12h_per_m if price.cache_write_12h_per_m is not None else write_rate
        inputs = (hit * hit_rate + ordinary * miss_rate + unclassified * price.input_per_m
                  + (written - extended) * write_rate + extended * extended_rate)
        outputs = completion * price.output_per_m
        if price.long_context_threshold is not None and prompt > price.long_context_threshold:
            inputs *= price.long_input_multiplier
            outputs *= price.long_output_multiplier
        total = (inputs + outputs) / 1_000_000
        if not self.is_peak(at):
            total *= price.offpeak_multiplier
        return round(total, 8)

    def currency(self, model: str) -> str:
        price = self.models.get(model)
        return price.currency if price else "USD"

    def known(self) -> list[str]:
        return sorted(self.models)
