#!/usr/bin/env python3
"""每日资产价格与汇率抓取脚本（零第三方依赖）.

监控标的：MSTR、ASST（美股）、VOO、QQQM（ETF）、BTC（现货）
汇率来源：Frankfurter API（USD -> HKD, CNY）
输出文件：static/prices.json

容错原则：
- 每个标的与汇率相互独立抓取，单项失败不影响其他项。
- 抓取失败时保留 static/prices.json 中前一天的对应有效数据，标记 stale=true 并写入 errors。
- 绝不将已有的有效价格覆盖为空值（null）。
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_PATH = ROOT_DIR / "static" / "prices.json"

REQUEST_TIMEOUT = 15
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

ASSETS_CONFIG = [
    {"symbol": "MSTR", "name": "Strategy", "type": "stock", "yahoo": "MSTR", "stooq": "mstr.us"},
    {"symbol": "ASST", "name": "Strive", "type": "stock", "yahoo": "ASST", "stooq": "asst.us"},
    {"symbol": "VOO", "name": "S&P 500 ETF", "type": "stock", "yahoo": "VOO", "stooq": "voo.us"},
    {"symbol": "QQQM", "name": "NASDAQ 100 ETF", "type": "stock", "yahoo": "QQQM", "stooq": "qqqm.us"},
    {"symbol": "BTC", "name": "Bitcoin", "type": "crypto", "yahoo": "BTC-USD", "coingecko": "bitcoin"},
]

FRANKFURTER_URLS = [
    "https://api.frankfurter.app/latest?from=USD&to=HKD,CNY",
    "https://api.frankfurter.dev/v1/latest?base=USD&symbols=HKD,CNY",
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_today_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def is_pos_finite(value: Any) -> bool:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(num) and num > 0


def http_get_text(url: str, timeout: int = REQUEST_TIMEOUT) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json,text/csv,text/plain,*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8")


def http_get_json(url: str, timeout: int = REQUEST_TIMEOUT) -> dict[str, Any]:
    data = json.loads(http_get_text(url, timeout=timeout))
    if not isinstance(data, dict):
        raise ValueError(f"Unexpected JSON root type from {url}")
    return data


def build_asset_record(
    symbol: str,
    name: str,
    asset_type: str,
    price: float,
    prev_close: float | None,
    as_of: str,
    source: str,
    change_pct_override: float | None = None,
) -> dict[str, Any]:
    price_val = round(float(price), 6)
    prev_val: float | None = None
    change_val: float | None = None
    change_pct_val: float | None = None

    if prev_close is not None and is_pos_finite(prev_close):
        prev_val = round(float(prev_close), 6)
        change_val = round(price_val - prev_val, 6)
        change_pct_val = round(((price_val - prev_val) / prev_val) * 100.0, 4)
    elif change_pct_override is not None and math.isfinite(float(change_pct_override)):
        change_pct_val = round(float(change_pct_override), 4)
        denom = 1.0 + (change_pct_val / 100.0)
        if denom > 0:
            prev_val = round(price_val / denom, 6)
            change_val = round(price_val - prev_val, 6)

    return {
        "symbol": symbol,
        "name": name,
        "type": asset_type,
        "price": price_val,
        "prev_close": prev_val,
        "change": change_val,
        "change_pct": change_pct_val,
        "currency": "USD",
        "as_of": as_of,
        "source": source,
        "stale": False,
    }


def fetch_yahoo_chart(yahoo_symbol: str) -> tuple[float, float | None, str]:
    """通过 Yahoo Finance v8 Chart API 获取最近有效收盘/现价、前一交易日收盘价及日期."""
    last_err: Exception | None = None
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{yahoo_symbol}?interval=1d&range=10d"
        try:
            payload = http_get_json(url)
            results = payload.get("chart", {}).get("result") or []
            if not results:
                raise ValueError("Empty chart result")
            result = results[0]
            meta = result.get("meta") or {}
            timestamps = result.get("timestamp") or []
            closes = (
                result.get("indicators", {})
                .get("quote", [{}])[0]
                .get("close")
                or []
            )

            valid_bars: list[tuple[str, float]] = []
            for ts, close in zip(timestamps, closes):
                if is_pos_finite(close):
                    dt_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
                    valid_bars.append((dt_str, float(close)))

            # 注意：不使用 chartPreviousClose，因为 range=10d 时它代表 10 天前的收盘价
            reg_price = meta.get("regularMarketPrice")
            reg_time = meta.get("regularMarketTime")
            reg_date = (
                datetime.fromtimestamp(reg_time, tz=timezone.utc).strftime("%Y-%m-%d")
                if isinstance(reg_time, (int, float))
                else None
            )

            if is_pos_finite(reg_price):
                price = float(reg_price)
                as_of = reg_date or (valid_bars[-1][0] if valid_bars else utc_today_str())
                prev_close: float | None = None
                if len(valid_bars) >= 2:
                    # 如果最后一根 K 线与当前成交日期相同，则倒数第二根为昨收；否则最后一根即昨收
                    if valid_bars[-1][0] == as_of:
                        prev_close = valid_bars[-2][1]
                    else:
                        prev_close = valid_bars[-1][1]
                elif len(valid_bars) == 1:
                    if valid_bars[0][0] != as_of:
                        prev_close = valid_bars[0][1]
                if prev_close is None and is_pos_finite(meta.get("previousClose")):
                    prev_close = float(meta["previousClose"])
                return price, prev_close, as_of

            if valid_bars:
                as_of, price = valid_bars[-1]
                prev_close = valid_bars[-2][1] if len(valid_bars) >= 2 else None
                return price, prev_close, as_of

            raise ValueError("No valid price bars returned")
        except Exception as exc:  # noqa: BLE001
            last_err = exc
    raise RuntimeError(f"Yahoo Finance failed for {yahoo_symbol}: {last_err}")


def fetch_stooq_daily(stooq_symbol: str) -> tuple[float, float | None, str]:
    """备用数据源：Stooq 日线 CSV."""
    url = f"https://stooq.com/q/d/l/?s={stooq_symbol}&i=d"
    text = http_get_text(url)
    reader = csv.DictReader(io.StringIO(text.strip()))
    rows = []
    for row in reader:
        date_val = (row.get("Date") or "").strip()
        close_val = row.get("Close")
        if date_val and is_pos_finite(close_val):
            rows.append((date_val, float(close_val)))
    if not rows:
        raise ValueError(f"Stooq returned no valid rows for {stooq_symbol}")
    as_of, price = rows[-1]
    prev_close = rows[-2][1] if len(rows) >= 2 else None
    return price, prev_close, as_of


def fetch_coingecko_btc(coin_id: str = "bitcoin") -> tuple[float, float | None, str]:
    """BTC 首选免费免 Key 接口：CoinGecko."""
    url = (
        f"https://api.coingecko.com/api/v3/simple/price"
        f"?ids={coin_id}&vs_currencies=usd&include_24hr_change=true&include_last_updated_at=true"
    )
    data = http_get_json(url)
    entry = data.get(coin_id) or {}
    price = entry.get("usd")
    if not is_pos_finite(price):
        raise ValueError("Invalid BTC USD price from CoinGecko")
    pct_24h = entry.get("usd_24h_change")
    updated_ts = entry.get("last_updated_at")
    as_of = (
        datetime.fromtimestamp(updated_ts, tz=timezone.utc).strftime("%Y-%m-%d")
        if isinstance(updated_ts, (int, float))
        else utc_today_str()
    )
    change_pct = float(pct_24h) if isinstance(pct_24h, (int, float)) and math.isfinite(pct_24h) else None
    return float(price), change_pct, as_of


def fetch_asset(cfg: dict[str, str]) -> tuple[dict[str, Any] | None, list[str]]:
    errors: list[str] = []
    symbol = cfg["symbol"]
    name = cfg["name"]
    asset_type = cfg["type"]

    if asset_type == "stock":
        try:
            price, prev_close, as_of = fetch_yahoo_chart(cfg["yahoo"])
            return build_asset_record(symbol, name, asset_type, price, prev_close, as_of, "yahoo"), errors
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{symbol} yahoo: {exc}")

        try:
            price, prev_close, as_of = fetch_stooq_daily(cfg["stooq"])
            return build_asset_record(symbol, name, asset_type, price, prev_close, as_of, "stooq"), errors
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{symbol} stooq: {exc}")
        return None, errors

    # Crypto: CoinGecko 优先，Yahoo Finance BTC-USD 备用
    try:
        price, pct_24h, as_of = fetch_coingecko_btc(cfg["coingecko"])
        return (
            build_asset_record(
                symbol,
                name,
                asset_type,
                price,
                prev_close=None,
                as_of=as_of,
                source="coingecko",
                change_pct_override=pct_24h,
            ),
            errors,
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{symbol} coingecko: {exc}")

    try:
        price, prev_close, as_of = fetch_yahoo_chart(cfg["yahoo"])
        return build_asset_record(symbol, name, asset_type, price, prev_close, as_of, "yahoo"), errors
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{symbol} yahoo: {exc}")
    return None, errors


def fetch_fx() -> tuple[dict[str, Any] | None, list[str]]:
    errors: list[str] = []
    for url in FRANKFURTER_URLS:
        try:
            data = http_get_json(url)
            rates = data.get("rates") or {}
            hkd = rates.get("HKD")
            cny = rates.get("CNY")
            if not (is_pos_finite(hkd) and is_pos_finite(cny)):
                raise ValueError(f"Missing or invalid HKD/CNY rates: {rates}")
            fx_date = str(data.get("date") or utc_today_str())
            return (
                {
                    "base": "USD",
                    "date": fx_date,
                    "rates": {
                        "USD": 1.0,
                        "HKD": round(float(hkd), 6),
                        "CNY": round(float(cny), 6),
                    },
                    "source": "frankfurter",
                    "stale": False,
                },
                errors,
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"fx ({url}): {exc}")
    return None, errors


def load_previous_snapshot(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001
        print(f"::warning::Failed to read previous {path}: {exc}", file=sys.stderr)
        return {}


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".prices_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            json.dump(data, tmp_file, ensure_ascii=False, indent=2)
            tmp_file.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def main() -> int:
    now_iso = utc_now_iso()
    prev = load_previous_snapshot(OUTPUT_PATH)
    prev_assets = prev.get("assets") if isinstance(prev.get("assets"), dict) else {}
    prev_fx = prev.get("fx") if isinstance(prev.get("fx"), dict) else None

    new_assets: dict[str, Any] = {}
    run_errors: list[dict[str, str]] = []
    fresh_count = 0

    for cfg in ASSETS_CONFIG:
        symbol = cfg["symbol"]
        record, errs = fetch_asset(cfg)
        if record is not None:
            new_assets[symbol] = record
            fresh_count += 1
            for e in errs:
                # 主源失败但备用源成功时仅打印警告日志，不影响 fresh 状态
                print(f"::warning::Fallback used: {e}", file=sys.stderr)
        else:
            detail = " | ".join(errs)
            run_errors.append({"target": symbol, "time": now_iso, "message": detail})
            print(f"::warning::Asset fetch failed for {symbol}: {detail}", file=sys.stderr)
            old_item = prev_assets.get(symbol)
            if isinstance(old_item, dict) and is_pos_finite(old_item.get("price")):
                preserved = dict(old_item)
                preserved["stale"] = True
                new_assets[symbol] = preserved
            else:
                new_assets[symbol] = {
                    "symbol": symbol,
                    "name": cfg["name"],
                    "type": cfg["type"],
                    "price": None,
                    "prev_close": None,
                    "change": None,
                    "change_pct": None,
                    "currency": "USD",
                    "as_of": None,
                    "source": None,
                    "stale": True,
                }

    fx_record, fx_errs = fetch_fx()
    if fx_record is not None:
        new_fx: dict[str, Any] = fx_record
        fresh_count += 1
        for e in fx_errs:
            print(f"::warning::FX fallback used: {e}", file=sys.stderr)
    else:
        detail = " | ".join(fx_errs)
        run_errors.append({"target": "fx", "time": now_iso, "message": detail})
        print(f"::warning::FX fetch failed: {detail}", file=sys.stderr)
        if prev_fx and isinstance(prev_fx.get("rates"), dict) and is_pos_finite(prev_fx["rates"].get("HKD")):
            preserved_fx = dict(prev_fx)
            preserved_fx["stale"] = True
            new_fx = preserved_fx
        else:
            new_fx = {
                "base": "USD",
                "date": None,
                "rates": {"USD": 1.0, "HKD": None, "CNY": None},
                "source": None,
                "stale": True,
            }

    snapshot = {
        "updated_at": now_iso,
        "updated_date": now_iso[:10],
        "base_currency": "USD",
        "fx": new_fx,
        "assets": new_assets,
        "errors": run_errors,
    }

    write_json_atomic(OUTPUT_PATH, snapshot)

    total_targets = len(ASSETS_CONFIG) + 1
    print(
        f"Updated {OUTPUT_PATH}: fresh={fresh_count}/{total_targets}, errors={len(run_errors)}, "
        f"updated_at={now_iso}"
    )

    # 仅在完全冷启动且没有任何可用数据时返回非零退出码
    has_any_valid_price = any(
        isinstance(v, dict) and is_pos_finite(v.get("price")) for v in new_assets.values()
    )
    return 0 if has_any_valid_price else 1


if __name__ == "__main__":
    raise SystemExit(main())
