"""费用估算（人民币 CNY 主口径；支持官方人民币覆盖价 + OpenRouter 公开价折算）。

口径说明（与官方积分不是一回事）：
  · 输入按「缓存命中 / 未命中」两档单价拆分，输出单独单价；
  · 单价单位为 CNY 或 USD / 1M tokens（对外统一以 CNY / ¥ 为主口径，保留 USD 对照）；
  · 仅用于 API 等价参考估算，**并非 Trae 官方账单，不能用于结算**。

价格来源优先级（方案 A 双层混合）：
  1. usage/pricing-overrides.json（用户/官方人民币挂牌覆盖价，默认 currency="CNY"，
     也支持 "currency": "USD"；键为模型 key 或显示名；_meta 仅存汇率等元数据）
  2. pricing/trae_pricing.json（OpenRouter 公开价快照，支持 flat + bands 阶梯价，
     按 usd_cny 汇率折算为 CNY）
  3. 仅兼容旧版显式 key 的静态回退表 DEFAULT_PRICES（如 dfmodel / dmodel）
  4. 未知模型 -> 不计价（priced=False，进入 unpriced，绝不猜价）

汇率 usd_cny 优先级：
  TRAE_USD_CNY 环境变量 -> usage/pricing-overrides.json `_meta.usd_cny`
  -> pricing/trae_pricing.json `meta.usd_cny` -> 默认 7.1
"""
import json
import math
import os
import re
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
PRICING_PATH = os.path.join(HERE, "pricing", "trae_pricing.json")
DEFAULT_USD_CNY = 7.1
_DATE_SUFFIX_RE = re.compile(r"^(.+)-(?:\d{4}|\d{8})$")

# 旧版静态回退表（USD / 1M tokens: 输入未命中, 输入缓存命中, 输出）。
# 仅作为兼容旧调用/旧 key（如 dfmodel）的最后兜底，不参与未知新模型猜价。
DEFAULT_PRICES = {
    "dfmodel": (0.28, 0.028, 0.42),        # DeepSeek-V4-Flash
    "dmodel": (0.55, 0.14, 2.19),          # DeepSeek-V4-Pro
    "gmodel": (0.60, 0.15, 2.20),          # GLM-5.3
    "gfmodel": (0.06, 0.015, 0.40),        # GLM-5.3-Flash
    "kmodel": (0.60, 0.15, 2.50),          # Kimi-K2.8
    "kmodel_latest": (0.60, 0.15, 2.50),   # Kimi-K3
    "qmodel": (0.40, 0.10, 1.20),          # Qwen3.7-Plus
    "qmodel_latest": (1.20, 0.30, 6.00),   # Qwen3.7-Max
    "qmodel_38max": (1.20, 0.30, 6.00),    # Qwen3.8-Max
    "qfmodel": (0.05, 0.012, 0.20),        # Qwen3.8-Flash
    "mmodel": (0.30, 0.075, 1.20),         # MiniMax-M3
    "cmodel": (3.00, 0.75, 15.00),         # Cantus
}

# 精确同族 / 目录显示名别名 -> pricing/trae_pricing.json 中的规范 key（小写归一化）。
# 严禁添加过于宽泛的单字家族前缀（如 "glm" / "kimi"），以免误给 glm-5.4 / minimax-m4 猜价。
ALIASES = {
    "deepseek-v4-flash": "DeepSeek-V4-Flash-Official",
    "deepseek-v4-pro": "DeepSeek-V4-Pro-Official",
    "deepseek-v4.1-flash": "deepseek-v4.1-flash",
    "deepseek-v3.1-terminus": "deepseek-V3.1",
    "step-5": "step-5-preview",
    "seed-code": "Doubao-Seed-Code",
    "doubao-seed-2.0-code": "Doubao-Seed-Code",
    "seed-2.1-turbo": "Doubao-Seed-2.1-Turbo",
    "qwen3.7-plus": "qwen-3.7-plus",
    "qwen3.6-plus": "qwen-3.6-plus",
    "gemini-2.5-pro": "gemini-2.5-pro-latest",
    "gemini-2.5-flash": "gemini_2.5_flash_premium",
    "gemini-3-flash-preview": "gemini_3_flash",
    "gemini-3.1-pro-preview": "gemini_3.1_pro",
    "claude-opus-4.7": "aws_claude_4.7_opus",
    "claude-sonnet-4.6": "aws_claude_4.6_sonnet",
}

_CACHE_LOCK = threading.Lock()
_SNAPSHOT_CACHE = {}   # path -> (mtime_ns, size, parsed_snapshot)
_OVERRIDE_CACHE = {}   # path -> (mtime_ns, size, (meta_dict, entries_dict, raw_dict))


def _norm(name):
    return str(name or "").strip().lower()


def _positive_rate(val):
    if isinstance(val, bool):
        return None
    try:
        num = float(val)
        if math.isfinite(num) and num > 0:
            return num
    except (TypeError, ValueError):
        pass
    return None


def _parse_nonneg_price(val):
    """严格解析非负有限单价；拒绝 bool / None / NaN / Inf / 负数 / 非法字符串。"""
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
        if math.isfinite(num) and num >= 0:
            return num
    except (TypeError, ValueError):
        pass
    return None


def _safe_int(val, default=0):
    if isinstance(val, bool) or val is None:
        return default
    try:
        if isinstance(val, float) and not math.isfinite(val):
            return default
        return int(val)
    except (TypeError, ValueError, OverflowError):
        return default


def _normalize_flat(raw_flat):
    if not isinstance(raw_flat, dict):
        return None
    if "input_cache_miss" in raw_flat or "input_cache_hit" in raw_flat or "output" in raw_flat:
        k_miss, k_hit, k_out = "input_cache_miss", "input_cache_hit", "output"
    elif "in" in raw_flat or "cached" in raw_flat or "out" in raw_flat:
        k_miss, k_hit, k_out = "in", "cached", "out"
    else:
        return None
    miss = _parse_nonneg_price(raw_flat.get(k_miss)) if k_miss in raw_flat else 0.0
    if miss is None:
        return None
    hit = _parse_nonneg_price(raw_flat.get(k_hit)) if k_hit in raw_flat else miss
    if hit is None:
        return None
    out = _parse_nonneg_price(raw_flat.get(k_out)) if k_out in raw_flat else 0.0
    if out is None:
        return None
    return (miss, hit, out)


def _normalize_bands(raw_bands):
    bands = []
    if not isinstance(raw_bands, list):
        return bands
    for item in raw_bands:
        if not isinstance(item, dict):
            continue
        min_pt = _safe_int(item.get("min_prompt_tokens"), 0)
        flat = _normalize_flat(item.get("flat") if isinstance(item.get("flat"), dict) else item)
        if min_pt > 0 and flat is not None:
            bands.append({"min_prompt_tokens": min_pt, "flat": flat})
    bands.sort(key=lambda b: b["min_prompt_tokens"])
    return bands


def _backup_corrupted(path):
    backup = path + ".corrupted"
    tmp = "%s.%d.%d.tmp" % (backup, os.getpid(), threading.get_ident())
    try:
        with open(path, "rb") as src:
            raw = src.read()
        with open(tmp, "wb") as dst:
            dst.write(raw)
            dst.flush()
        os.replace(tmp, backup)
        sys.stderr.write("[trae_pricing] WARN corrupted %s backed up to %s\n" % (path, backup))
    except Exception as exc:
        sys.stderr.write("[trae_pricing] WARN failed to backup corrupted %s: %s\n" % (path, exc))
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass


def _load_snapshot(path=None):
    target = path or PRICING_PATH
    try:
        st = os.stat(target)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {"meta": {}, "models": {}, "_by_norm": {}, "_by_display": {}}
    with _CACHE_LOCK:
        cached = _SNAPSHOT_CACHE.get(target)
        if cached and cached[0] == sig[0] and cached[1] == sig[1]:
            return cached[2]
    try:
        with open(target, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except Exception as exc:
        sys.stderr.write("[trae_pricing] WARN failed to read %s: %s\n" % (target, exc))
        return {"meta": {}, "models": {}, "_by_norm": {}, "_by_display": {}}
    if not isinstance(data, dict):
        return {"meta": {}, "models": {}, "_by_norm": {}, "_by_display": {}}
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    raw_models = data.get("models") if isinstance(data.get("models"), dict) else {}
    models = {}
    by_norm = {}
    by_display = {}
    for key, val in raw_models.items():
        if not isinstance(val, dict):
            continue
        flat = _normalize_flat(val.get("flat"))
        if flat is None:
            continue
        cur = str(val.get("currency") or meta.get("base_currency") or "USD").strip().upper()
        if cur not in ("USD", "CNY"):
            cur = "USD"
        rec = {
            "key": str(key),
            "display": str(val.get("display") or key),
            "source": str(val.get("source") or "openrouter"),
            "currency": cur,
            "unit": _safe_int(val.get("unit"), 1000000) or 1000000,
            "or_id": str(val.get("or_id") or ""),
            "exact": bool(val.get("exact", True)),
            "note": str(val.get("note") or ""),
            "flat": flat,
            "bands": _normalize_bands(val.get("bands")),
        }
        models[rec["key"]] = rec
        by_norm[_norm(key)] = rec["key"]
        dnorm = _norm(rec["display"])
        if dnorm and dnorm not in by_display:
            by_display[dnorm] = rec["key"]
    parsed = {
        "meta": meta,
        "models": models,
        "_by_norm": by_norm,
        "_by_display": by_display,
    }
    with _CACHE_LOCK:
        _SNAPSHOT_CACHE[target] = (sig[0], sig[1], parsed)
    return parsed


def _load_override_file(usage_dir):
    """读取 usage/pricing-overrides.json，返回 (meta_dict, entries_dict, raw_tuples)。

    entries_dict 的键为规范化模型名，值为完整结构（含 currency / flat / bands / note 等）。
    裸 dict（无 currency 键）与裸 3 元 list/tuple 默认视为 `"CNY"`（可由 `_meta.currency` 指定）。
    损坏 JSON 会自动备份为 `.corrupted` 并安全降级为空表，绝不覆写原文件或崩溃。
    """
    if not usage_dir:
        return {}, {}, {}
    path = os.path.join(str(usage_dir), "pricing-overrides.json")
    try:
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}, {}, {}
    with _CACHE_LOCK:
        cached = _OVERRIDE_CACHE.get(path)
        if cached and cached[0] == sig[0] and cached[1] == sig[1]:
            return cached[2]
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, ValueError, UnicodeDecodeError):
        empty = ({}, {}, {})
        with _CACHE_LOCK:
            cached = _OVERRIDE_CACHE.get(path)
            if not (cached and cached[0] == sig[0] and cached[1] == sig[1]):
                _backup_corrupted(path)
                _OVERRIDE_CACHE[path] = (sig[0], sig[1], empty)
        return empty
    except Exception as exc:
        sys.stderr.write("[trae_pricing] WARN failed to read %s: %s\n" % (path, exc))
        return {}, {}, {}
    if not isinstance(data, dict):
        empty = ({}, {}, {})
        with _CACHE_LOCK:
            cached = _OVERRIDE_CACHE.get(path)
            if not (cached and cached[0] == sig[0] and cached[1] == sig[1]):
                _backup_corrupted(path)
                _OVERRIDE_CACHE[path] = (sig[0], sig[1], empty)
        return empty

    meta = data.get("_meta") if isinstance(data.get("_meta"), dict) else {}
    default_cur = str(meta.get("currency") or "CNY").strip().upper()
    if default_cur not in ("USD", "CNY"):
        default_cur = "CNY"

    entries = {}
    tuples = {}
    for key, val in data.items():
        nkey = _norm(key)
        if not nkey or nkey == "_meta":
            continue
        try:
            if isinstance(val, dict):
                cur = str(val.get("currency") or default_cur).strip().upper()
                if cur not in ("USD", "CNY"):
                    cur = default_cur
                raw_flat = val.get("flat") if isinstance(val.get("flat"), dict) else val
                flat = _normalize_flat(raw_flat)
                if flat is None:
                    continue
                bands = _normalize_bands(val.get("bands"))
                entries[nkey] = {
                    "key": str(key),
                    "display": str(val.get("display") or key),
                    "source": "override",
                    "currency": cur,
                    "unit": _safe_int(val.get("unit"), 1000000) or 1000000,
                    "or_id": str(val.get("or_id") or ""),
                    "exact": bool(val.get("exact", True)),
                    "note": str(val.get("note") or ""),
                    "flat": flat,
                    "bands": bands,
                }
                tuples[nkey] = flat
            elif isinstance(val, (list, tuple)) and len(val) == 3:
                parsed_vals = [_parse_nonneg_price(x) for x in val]
                if any(v is None for v in parsed_vals):
                    continue
                flat = tuple(parsed_vals)
                entries[nkey] = {
                    "key": str(key),
                    "display": str(key),
                    "source": "override",
                    "currency": default_cur,
                    "unit": 1000000,
                    "or_id": "",
                    "exact": True,
                    "note": "",
                    "flat": flat,
                    "bands": [],
                }
                tuples[nkey] = flat
        except Exception:
            continue

    result = (meta, entries, tuples)
    with _CACHE_LOCK:
        _OVERRIDE_CACHE[path] = (sig[0], sig[1], result)
    return result


def get_usd_cny(usage_dir=None, _snap=None, _ov_meta=None):
    """获取当前 USD->CNY 参考汇率。

    优先级：
      1. 环境变量 TRAE_USD_CNY（正有限浮点数）
      2. usage/pricing-overrides.json `_meta.usd_cny`
      3. pricing/trae_pricing.json `meta.usd_cny`
      4. 默认 7.1
    """
    env_rate = _positive_rate(os.environ.get("TRAE_USD_CNY"))
    if env_rate is not None:
        return env_rate
    if _ov_meta is None and usage_dir:
        _ov_meta, _, _ = _load_override_file(usage_dir)
    if isinstance(_ov_meta, dict):
        ov_rate = _positive_rate(_ov_meta.get("usd_cny"))
        if ov_rate is not None:
            return ov_rate
    snap = _snap if _snap is not None else _load_snapshot()
    snap_meta = snap.get("meta") if isinstance(snap.get("meta"), dict) else {}
    snap_rate = _positive_rate(snap_meta.get("usd_cny"))
    if snap_rate is not None:
        return snap_rate
    return DEFAULT_USD_CNY


def build_context(usage_dir=None):
    """为批量聚合（如 usage_snapshot / usage_daily）预加载一次计价上下文。"""
    snap = _load_snapshot()
    ov_meta, ov_entries, ov_tuples = _load_override_file(usage_dir) if usage_dir else ({}, {}, {})
    rate = get_usd_cny(usage_dir=usage_dir, _snap=snap, _ov_meta=ov_meta)
    return {
        "usage_dir": usage_dir,
        "snap": snap,
        "ov_meta": ov_meta,
        "ov_entries": ov_entries,
        "ov_tuples": ov_tuples,
        "usd_cny": rate,
    }


def load_overrides(usage_dir):
    """读用户覆盖表（usage/pricing-overrides.json）；损坏时备份 .corrupted 并返回 {}。

    为兼容旧版 USD 口径的 price_for()/cost_of() 调用，返回值保持
    `{norm_key: (in_miss_usd, in_hit_usd, out_usd)}` 三元组映射（CNY 覆盖价
    自动按当前生效汇率折算为 USD），并跳过 `_meta` 元数据键。
    如需人民币主口径及阶梯价结构，请使用 entry_for() / summary_for_models()。
    """
    ov_meta, ov_entries, _ = _load_override_file(usage_dir)
    if not ov_entries:
        return {}
    rate = get_usd_cny(usage_dir=usage_dir, _ov_meta=ov_meta)
    out = {}
    for nkey, rec in ov_entries.items():
        _, usd_flat = _convert_flat(rec["flat"], rec.get("currency") or "CNY", rate)
        out[nkey] = usd_flat
    return out


def _convert_flat(flat, src_currency, rate):
    miss, hit, out = flat
    if src_currency == "CNY":
        return (miss, hit, out), (miss / rate, hit / rate, out / rate)
    return (miss * rate, hit * rate, out * rate), (miss, hit, out)


def _materialize_entry(rec, rate, extra_note=None, exact_override=None):
    src_cur = rec.get("currency") or "USD"
    cny_flat, usd_flat = _convert_flat(rec["flat"], src_cur, rate)
    norm_bands = []
    for band in rec.get("bands") or ():
        b_cny, b_usd = _convert_flat(band["flat"], src_cur, rate)
        norm_bands.append({
            "min_prompt_tokens": band["min_prompt_tokens"],
            "flat": {
                "input_cache_miss": round(b_usd[0], 8),
                "input_cache_hit": round(b_usd[1], 8),
                "output": round(b_usd[2], 8),
                "input_cache_miss_cny": round(b_cny[0], 8),
                "input_cache_hit_cny": round(b_cny[1], 8),
                "output_cny": round(b_cny[2], 8),
            },
            "_src_flat": band["flat"],
        })
    exact = rec.get("exact", True) if exact_override is None else bool(exact_override)
    note = rec.get("note") or ""
    if extra_note:
        note = ("%s；%s" % (note, extra_note)) if note else extra_note
    return {
        "key": rec["key"],
        "display": rec.get("display") or rec["key"],
        "source": rec.get("source") or "openrouter",
        "currency": "CNY",
        "source_currency": src_cur,
        "usd_cny": rate,
        "unit": rec.get("unit") or 1000000,
        "input_cache_miss_cny": round(cny_flat[0], 8),
        "input_cache_hit_cny": round(cny_flat[1], 8),
        "output_cny": round(cny_flat[2], 8),
        "input_cache_miss": round(usd_flat[0], 8),
        "input_cache_hit": round(usd_flat[1], 8),
        "output": round(usd_flat[2], 8),
        "flat": {
            "input_cache_miss": round(usd_flat[0], 8),
            "input_cache_hit": round(usd_flat[1], 8),
            "output": round(usd_flat[2], 8),
            "input_cache_miss_cny": round(cny_flat[0], 8),
            "input_cache_hit_cny": round(cny_flat[1], 8),
            "output_cny": round(cny_flat[2], 8),
        },
        "bands": norm_bands,
        "or_id": rec.get("or_id") or "",
        "exact": exact,
        "priced": True,
        "note": note,
        "_src_flat": rec["flat"],
    }


def _resolve_raw_record(name, snap, ov_entries):
    """按优先级解析模型原始价格记录，返回 (rec, exact_override, extra_note) 或 None。"""
    key = _norm(name)
    if not key or key == "_meta":
        return None

    # 1. 用户/官方覆盖表（usage/pricing-overrides.json）
    if key in ov_entries:
        return ov_entries[key], None, None
    alias_target = ALIASES.get(key)
    if alias_target and _norm(alias_target) in ov_entries:
        return ov_entries[_norm(alias_target)], None, None
    # 日期快照后缀仅匹配明确存在的基础 key（如 deepseek-v4.1-flash-1214）
    m_date = _DATE_SUFFIX_RE.match(key)
    if m_date:
        base = m_date.group(1)
        if base in ov_entries:
            return ov_entries[base], False, "同系列日期快照参考价"
        base_alias = ALIASES.get(base)
        if base_alias and _norm(base_alias) in ov_entries:
            return ov_entries[_norm(base_alias)], False, "同系列日期快照参考价"

    # 2. pricing/trae_pricing.json 快照
    models = snap["models"]
    by_norm = snap["_by_norm"]
    by_display = snap["_by_display"]

    if key in by_norm:
        return models[by_norm[key]], None, None
    if alias_target and _norm(alias_target) in by_norm:
        return models[by_norm[_norm(alias_target)]], None, None
    if key in by_display:
        return models[by_display[key]], None, None
    if m_date:
        base = m_date.group(1)
        for cand in (by_norm.get(base),
                     by_norm.get(_norm(ALIASES[base])) if base in ALIASES else None,
                     by_display.get(base)):
            if cand and cand in models:
                return models[cand], False, "同系列日期快照参考价"

    # 3. 兼容旧版 DEFAULT_PRICES 中的显式 legacy key（绝不模糊猜新模型）
    if key in DEFAULT_PRICES:
        return {
            "key": key,
            "display": key,
            "source": "builtin",
            "currency": "USD",
            "unit": 1000000,
            "or_id": "",
            "exact": False,
            "note": "内置旧版参考价",
            "flat": DEFAULT_PRICES[key],
            "bands": [],
        }, False, None

    return None


def _strip_internal(entry):
    if entry is None:
        return None
    out = dict(entry)
    out.pop("_src_flat", None)
    if "bands" in out:
        out["bands"] = [
            {k: v for k, v in b.items() if k != "_src_flat"}
            for b in out["bands"]
        ]
    return out


def entry_for(name, usage_dir=None, _ctx=None):
    """返回模型的人民币主口径完整价格条目；未知模型返回 None。"""
    ctx = _ctx if _ctx is not None else build_context(usage_dir)
    resolved = _resolve_raw_record(name, ctx["snap"], ctx["ov_entries"])
    if resolved is None:
        return None
    rec, exact_ov, extra_note = resolved
    return _strip_internal(_materialize_entry(rec, ctx["usd_cny"], extra_note, exact_ov))


def compute_row(row, usage_dir=None, _ctx=None):
    """按单条 usage 行折算 USD/CNY；支持阶梯价 bands，未知模型 priced=False。"""
    ctx = _ctx if _ctx is not None else build_context(usage_dir)
    rate = ctx["usd_cny"]
    if not isinstance(row, dict):
        return {
            "usd": 0.0, "cny": 0.0, "usd_cny": rate, "currency": "CNY",
            "priced": False, "or_id": "", "exact": False, "band": None,
            "source": "", "note": "",
        }
    resolved = _resolve_raw_record(row.get("model"), ctx["snap"], ctx["ov_entries"])
    if resolved is None:
        return {
            "usd": 0.0, "cny": 0.0, "usd_cny": rate, "currency": "CNY",
            "priced": False, "or_id": "", "exact": False, "band": None,
            "source": "", "note": "",
        }
    rec, exact_ov, extra_note = resolved
    entry = _materialize_entry(rec, rate, extra_note, exact_ov)

    prompt = max(0, _safe_int(row.get("prompt_tokens"), 0))
    cached = min(prompt, max(0, _safe_int(row.get("cached_tokens"), 0)))
    out_tok = max(0, _safe_int(row.get("completion_tokens"), 0))

    src_flat = entry["_src_flat"]
    band_min = None
    for band in entry["bands"]:
        if prompt >= band["min_prompt_tokens"]:
            src_flat = band["_src_flat"]
            band_min = band["min_prompt_tokens"]

    miss_p, hit_p, out_p = src_flat
    src_cost = ((prompt - cached) * miss_p + cached * hit_p + out_tok * out_p) / 1e6
    if entry["source_currency"] == "CNY":
        cny = src_cost
        usd = src_cost / rate
    else:
        usd = src_cost
        cny = src_cost * rate

    return {
        "usd": round(usd, 8),
        "cny": round(cny, 8),
        "usd_cny": rate,
        "currency": "CNY",
        "priced": True,
        "or_id": entry["or_id"],
        "exact": entry["exact"],
        "band": band_min,
        "source": entry["source"],
        "note": entry["note"],
    }


def summary_for_models(model_names, usage_dir=None):
    """生成 GET /pricing 对齐看板契约的汇总对象。"""
    ctx = build_context(usage_dir)
    rate = ctx["usd_cny"]
    snap_meta = dict(ctx["snap"].get("meta") or {})
    meta_out = dict(snap_meta)
    meta_out["usd_cny"] = rate
    meta_out["currency"] = "CNY"
    if ctx["ov_meta"]:
        meta_out["override_meta"] = dict(ctx["ov_meta"])

    table_out = {}
    prices_out = {}
    unpriced = []
    seen = set()
    for raw_name in (model_names or ()):
        name = str(raw_name or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        entry = entry_for(name, _ctx=ctx)
        if entry is None:
            unpriced.append(name)
        else:
            table_out[name] = entry
            prices_out[name] = (
                entry["input_cache_miss_cny"],
                entry["input_cache_hit_cny"],
                entry["output_cny"],
            )

    overrides_out = {}
    for nkey, rec in ctx["ov_entries"].items():
        overrides_out[nkey] = _strip_internal(_materialize_entry(rec, rate))

    return {
        "ok": True,
        "currency": "CNY",
        "usd_cny": rate,
        "meta": meta_out,
        "table": table_out,
        "overrides": overrides_out,
        "unpriced": unpriced,
        "prices": prices_out,
    }


def price_for(name, overrides=None, usage_dir=None):
    """兼容接口：返回 (in_miss, in_hit, out) 三元组（USD/1M tokens）或 None。

    若显式传入 `overrides` 字典（旧 API 契约），优先直接查询该字典。
    """
    key = _norm(name)
    if not key or key == "_meta":
        return None
    if overrides is not None:
        if key in overrides:
            return overrides[key]
        norm_ov = {_norm(k): v for k, v in overrides.items() if _norm(k) and _norm(k) != "_meta"}
        if key in norm_ov:
            return norm_ov[key]
        alias_target = ALIASES.get(key)
        if alias_target and _norm(alias_target) in norm_ov:
            return norm_ov[_norm(alias_target)]
    entry = entry_for(name, usage_dir=usage_dir)
    if entry is None:
        return None
    return (entry["input_cache_miss"], entry["input_cache_hit"], entry["output"])


def cost_of(name, prompt_tokens=0, cached_tokens=0, completion_tokens=0,
            overrides=None, usage_dir=None):
    """兼容接口：按 tokens 折算 USD；未知模型返回 None。"""
    price = price_for(name, overrides=overrides, usage_dir=usage_dir)
    if price is None:
        return None
    pin, pcached, pout = price
    prompt = max(0, _safe_int(prompt_tokens, 0))
    cached = min(prompt, max(0, _safe_int(cached_tokens, 0)))
    out = max(0, _safe_int(completion_tokens, 0))
    return ((prompt - cached) * pin + cached * pcached + out * pout) / 1e6


def table(usage_dir=None):
    """兼容接口：输出生效价格表 + 来源（含人民币折算字段）。"""
    ctx = build_context(usage_dir)
    rate = ctx["usd_cny"]
    rows = {}
    for key, (pin, pcached, pout) in DEFAULT_PRICES.items():
        rows[key] = {
            "in": pin, "cached": pcached, "out": pout,
            "in_cny": round(pin * rate, 8),
            "cached_cny": round(pcached * rate, 8),
            "out_cny": round(pout * rate, 8),
            "currency": "USD",
            "source": "builtin",
        }
    for key, rec in ctx["snap"]["models"].items():
        ent = _materialize_entry(rec, rate)
        rows[key] = {
            "in": ent["input_cache_miss"],
            "cached": ent["input_cache_hit"],
            "out": ent["output"],
            "in_cny": ent["input_cache_miss_cny"],
            "cached_cny": ent["input_cache_hit_cny"],
            "out_cny": ent["output_cny"],
            "currency": ent["source_currency"],
            "source": ent["source"],
        }
    for nkey, rec in ctx["ov_entries"].items():
        ent = _materialize_entry(rec, rate)
        rows[nkey] = {
            "in": ent["input_cache_miss"],
            "cached": ent["input_cache_hit"],
            "out": ent["output"],
            "in_cny": ent["input_cache_miss_cny"],
            "cached_cny": ent["input_cache_hit_cny"],
            "out_cny": ent["output_cny"],
            "currency": ent["source_currency"],
            "source": "override",
        }
    return rows
