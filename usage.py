"""Meter the responses actually received. Never infer a provider cache hit."""

import json
import math
from datetime import datetime, timezone

from decisions import ZHIPU_MODEL, ZHIPU_URL, estimate_yuan

# CNY per USD, FRED DEXCHUS, observation 2026-12-11. Can be overridden per session.
CNY_PER_USD = 6.6808


def ratio(x, total):
    return round(100 * x / total, 3) if total else None


class Meter:
    def __init__(self, args, report):
        self.priced = args.url == ZHIPU_URL and args.model == ZHIPU_MODEL
        self.fx = getattr(args, "cny_per_usd", CNY_PER_USD)
        self.budget = getattr(args, "budget_usd", None)
        self.limit = getattr(args, "max_requests", 20)
        self.report = report
        if report is not None and report.exists():
            raise FileExistsError("用量报告已存在，请指定新文件名")
        if not math.isfinite(self.fx) or self.fx <= 0 or self.limit < 1:
            raise ValueError("无效汇率或请求上限")
        if self.budget is not None and (
            not self.priced or not math.isfinite(self.budget) or self.budget <= 0
        ):
            raise ValueError("美元停止线仅支持已知智谱型号和正数金额")
        self.calls = 0
        self.rows = []
        self.prefix_bytes = 0

    def begin(self):
        if self.calls >= self.limit:
            raise RuntimeError("已达到 API 请求上限")
        totals = self.summary()
        if self.budget is not None and (totals["unknown_usage"] or totals["usd"] >= self.budget):
            raise RuntimeError("用量缺失或已达到美元停止线，暂停请求")
        self.calls += 1

    def record(self, usage):
        row = dict(
            call=self.calls, utc=datetime.now(timezone.utc).isoformat(timespec="seconds"), **usage
        )
        if "prompt" in usage:
            row["hit_pct"] = (
                ratio(usage["cached"], usage["prompt"]) if "cached" in usage else None
            )
            if self.priced:
                # Missing cache detail means a conservative estimate, not an observed miss.
                cny = estimate_yuan(usage["prompt"], usage["output"], usage.get("cached", 0))
                row.update(cny=round(cny, 9), usd=round(cny / self.fx, 10))
        self.rows.append(row)
        return row

    def summary(self):
        costs = [r for r in self.rows if "prompt" in r]
        covered = [r for r in costs if "cached" in r]
        cache_input = sum(r["prompt"] for r in covered)
        cached = sum(r["cached"] for r in covered)
        total = dict(
            calls=self.calls,
            unknown_usage=self.calls - len(costs),
            prompt=sum(r["prompt"] for r in costs),
            output=sum(r["output"] for r in costs),
            cached=cached if covered else None,
            cache_covered_calls=len(covered),
            cache_covered_prompt=cache_input,
            hit_pct=ratio(cached, cache_input),
        )
        if self.priced:
            cny = estimate_yuan(total["prompt"], total["output"], cached)
            total.update(
                cny=round(cny, 9),
                usd=round(cny / self.fx, 10),
                cache_savings_usd=round(cached * (0.8 - 0.23) / 1e6 / self.fx, 10)
                if covered
                else None,
            )
        return total

    def write(self, stats):
        if self.report is None:
            return
        obj = dict(summary=self.summary(), steps=dict(stats), requests=self.rows)
        if self.priced:
            obj.update(
                model=ZHIPU_MODEL,
                cny_per_usd=self.fx,
                rates_cny_per_million=dict(prompt=0.8, cached=0.23, output=2.8),
            )
        tmp = self.report.with_suffix(".partial")
        with tmp.open("x") as f:
            json.dump(obj, f, indent=2, ensure_ascii=False)
        tmp.replace(self.report)
