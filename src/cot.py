"""
COT позициониране за commodity/rate ETF, ЧЕТЕНО ОТ ЯДРОТО (data-core), не теглено от CFTC.

ПРОЛЕТР7 (26.11.2026, по избора на Цветослав „Да, на плана и на шестте избора“): радарът
теглеше CFTC сам (Socrata `72hh-3qpy`, Disaggregated FUTURES ONLY) и показваше за злато на
10.11.2026 нет 112 341, а ядрото (`kh3c-gbw2`, Disaggregated COMBINED, фючърси и опции) 114 406.
Разликата от 2 065 договора са опциите (проверено в CFTC на 26.11.2026). Освен това дневният ход
теглеше в четвъртък вечер, преди петъчния отчет, и стоеше седмица назад. Сега едно число, едно
четене: `data-core/data/canonical/cot_<пазар>_net.json`, групата `primary` (managed money при
стоките, leveraged funds при финансовите; `collectors/collectors/cot/fetch_cot.py`).

Net = `primary_net`; % от OI = `primary_net / open_interest`; percentile спрямо последните
PCT_WINDOW седмични отчета (~3 години), както преди. Датата е вторникът на отчета (`as_of`).

TLT няма COT: радарът ползваше Ultra Bond (020604), а ядрото няма тази серия (има класическия
30-годишен 020601 и Ultra 10г). Чужд договор не се показва; бележката е в `cot_market`.

Старият кеш `data/cot.parquet` (CFTC, само фючърси) е замразен: не се пише и не се чете.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd

PCT_WINDOW = 156   # ~3 години седмични отчета за percentile
MIN_HIST = 8       # под толкова седмици percentile е безсмислен

KIND_LABEL = {"mm": "Managed money", "lev": "Leveraged funds"}
REPORT_LABEL = {"mm": "фючърси и опции", "lev": "само фючърси"}

# ETF -> (серия в ядрото или None, вид, контракт-етикет)
COT_MAP = {
    "GLD":  ("cot_gold_net", "mm", "Gold (COMEX)"),
    "IAU":  ("cot_gold_net", "mm", "Gold (COMEX)"),
    "SLV":  ("cot_silver_net", "mm", "Silver"),
    "CPER": ("cot_copper_net", "mm", "Copper"),
    "USO":  ("cot_wti_net", "mm", "WTI Crude"),
    "UNG":  ("cot_natgas_net", "mm", "Nat Gas"),
    "WEAT": ("cot_wheat_net", "mm", "Wheat SRW"),
    "CORN": ("cot_corn_net", "mm", "Corn"),
    "PALL": ("cot_palladium_net", "mm", "Palladium"),
    "PPLT": ("cot_platinum_net", "mm", "Platinum"),
    "SHY":  ("cot_us2y_net", "lev", "UST 2Y Note"),
    "IEF":  ("cot_us10y_net", "lev", "UST 10Y Note"),
    "TLT":  (None, "lev", "Ultra UST Bond: няма серия в ядрото"),
}

COLUMNS = ["ticker", "cot_pctile", "cot_net", "cot_pct_oi", "cot_date", "cot_market", "cot_kind"]


class CanonUnavailable(RuntimeError):
    """Ядрото не е достъпно, а четенето от него е задължително (CI с ключа за data-core)."""


def resolve_canon_dir(root=None) -> "Path | None":
    """Папката `data/canonical` на ядрото: изричен root -> DATACORE_BASE_ROOT -> общият четец
    на collectors (checkout-ът, който носи `datacore`) -> съседното копие C:/Projects/data-core.
    DATACORE_ROOT не се гледа: работният поток на радара го насочва към ценовия архив."""
    cands = []
    if root is not None:
        cands.append(Path(root))
    env = os.environ.get("DATACORE_BASE_ROOT")
    if env:
        cands.append(Path(env))
    try:
        from collectors.vrm.consumer import resolve_root  # общият четец (ATL4 P10)
        r = resolve_root()
        if r is not None:
            cands.append(Path(r))
    except ImportError:
        pass
    cands.append(Path(__file__).resolve().parents[3] / "data-core")
    for c in cands:
        d = c / "data" / "canonical"
        if d.is_dir():
            return d
    return None


def summarize_canon(records, window=PCT_WINDOW):
    """Чиста трансформация (без диск и мрежа). `records` са редовете на `cot_*_net.json`
    (възходящо по `as_of`). Връща percentile + последните стойности, или None при малко история."""
    series = [(r["as_of"], float(r["primary_net"]), r.get("open_interest"))
              for r in records if r.get("primary_net") is not None]
    if not series:
        return None
    series.sort(key=lambda x: x[0])
    cur_date, cur_net, cur_oi = series[-1]
    win = [n for _, n, _ in series[-window:]]
    if len(win) < MIN_HIST:
        return None
    below = sum(1 for n in win if n <= cur_net)
    return {
        "cot_pctile": round(below / len(win) * 100),
        "cot_net": int(cur_net),
        "cot_pct_oi": round(cur_net / float(cur_oi) * 100, 1) if cur_oi else None,
        "cot_date": cur_date[:10],
    }


def compute_cot(tickers: list[str], root=None, require: bool = False) -> pd.DataFrame:
    """df[COLUMNS] за мапнатите ETF. Чете ядрото; при `require` и недостъпно ядро гърми
    (вместо тихо да покаже празно), иначе връща празни стойности с назована причина."""
    targets = [t for t in tickers if t in COT_MAP]
    canon = resolve_canon_dir(root)
    if canon is None:
        msg = "COT: data-core canon (data/canonical) is not reachable"
        if require:
            raise CanonUnavailable(msg)
        print(msg + " -> COT empty")
    records, n_ok = [], 0
    for t in targets:
        sid, kind, label = COT_MAP[t]
        rec = {"ticker": t, "cot_pctile": None, "cot_net": None, "cot_pct_oi": None,
               "cot_date": None, "cot_market": label,
               "cot_kind": f"{KIND_LABEL[kind]} · {REPORT_LABEL[kind]}"}
        if sid is not None and canon is not None:
            path = canon / f"{sid}.json"
            if not path.exists():
                if require:
                    raise CanonUnavailable(f"COT: missing {path}")
                print(f"COT: missing {path}")
            else:
                summ = summarize_canon(json.loads(path.read_text(encoding="utf-8")))
                if summ is not None:
                    rec.update(summ)
                    n_ok += 1
        records.append(rec)
    print(f"COT from data-core canon: {n_ok} of {len(targets)} mapped ETFs ({canon})")
    return pd.DataFrame(records, columns=COLUMNS)
