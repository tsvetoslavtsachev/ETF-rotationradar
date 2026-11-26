"""
Smoke test: exercise the full analytics chain on a tiny universe (~12 tickers)
to validate pandas 3.0 / yfinance 1.3 compatibility before running the full pipeline.
Does NOT call fundamentals (slow, 135 sequential .info calls).
"""
import sys, os, traceback
from pathlib import Path
import pandas as pd
import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.prices import download_prices, download_ohlcv
from src.signal_engine import compute_cross_section
from src.rank_history import build_history_from_prices, compute_delta_metrics, compute_movers
from src.heatstrip import compute_heatstrip
from src.rs_line import generate_rs_signals
from src.screener import run_screener, run_ohlcv_screener
from src.render import render_frontend_data
from src.barometer import compute_barometer, INDICATORS
from src.flows import (
    append_shares_snapshot, load_shares_history, compute_flows,
    append_aum_snapshot, load_aum_history, compute_flows_aum,
)
from src.fred import fetch_fred_series

# Tiny universe: >=2 per category so category z-scores are well-defined
UNIVERSE = [
    {"symbol": "SPY", "name": "SPDR S&P 500", "category": "US Equity", "benchmark": "SPY"},
    {"symbol": "QQQ", "name": "Invesco Nasdaq 100", "category": "US Equity", "benchmark": "SPY"},
    {"symbol": "XLK", "name": "Technology Select", "category": "US Sector", "benchmark": "SPY"},
    {"symbol": "XLF", "name": "Financial Select", "category": "US Sector", "benchmark": "SPY"},
    {"symbol": "GLD", "name": "SPDR Gold", "category": "Commodity", "benchmark": "DBC"},
    {"symbol": "GDX", "name": "Gold Miners", "category": "Commodity", "benchmark": "DBC"},
    {"symbol": "DBC", "name": "DB Commodity", "category": "Commodity", "benchmark": "DBC"},
    {"symbol": "TLT", "name": "20+ Yr Treasury", "category": "Fixed Income", "benchmark": "BND"},
    {"symbol": "BND", "name": "Total Bond", "category": "Fixed Income", "benchmark": "BND"},
    {"symbol": "VGK", "name": "FTSE Europe", "category": "Intl Equity", "benchmark": "VGK"},
    {"symbol": "EWG", "name": "MSCI Germany", "category": "Intl Equity", "benchmark": "VGK"},
]

cat_map = {e["symbol"]: e["category"] for e in UNIVERSE}
name_map = {e["symbol"]: e["name"] for e in UNIVERSE}
bm_map = {e["symbol"]: e["benchmark"] for e in UNIVERSE}
tickers = [e["symbol"] for e in UNIVERSE]

def step(label):
    print(f"\n{'='*60}\n{label}\n{'='*60}")

try:
    step("1. download_prices (2y)")
    prices = download_prices(tickers, period="2y")
    print(f"shape={prices.shape}, columns_type={type(prices.columns).__name__}")
    print(f"columns={list(prices.columns)}")
    print(f"date range: {prices.index[0].date()} -> {prices.index[-1].date()}")
    assert not isinstance(prices.columns, pd.MultiIndex), "columns are still MultiIndex!"
    assert prices.shape[1] >= 8, "too few tickers downloaded"

    step("2. compute_cross_section (latest)")
    cs = compute_cross_section(prices, category_map=cat_map, as_of=prices.index[-1])
    print(cs.to_string())
    assert not cs.empty, "cross section empty"

    step("3. build_history_from_prices (weekly Fridays)")
    sample_dates = pd.DatetimeIndex(prices.index[prices.index.weekday == 4])
    hist = build_history_from_prices(prices, sample_dates, cat_map)
    print(f"history rows={len(hist)}, dates={hist['date'].nunique()}, tickers={hist['ticker'].nunique()}")
    print(f"date range: {hist['date'].min()} -> {hist['date'].max()}")
    assert not hist.empty, "history empty"

    step("4. compute_delta_metrics")
    deltas = compute_delta_metrics(hist, as_of=prices.index[-1])
    cols = ["ticker","current_rank","base_rank_6m","delta_1m","delta_3m","quadrant_1m","quadrant_3m"]
    print(deltas[cols].to_string())
    assert not deltas.empty, "deltas empty"

    step("5. generate_rs_signals")
    rs = generate_rs_signals(prices, bm_map)
    print(rs.to_string())

    step("6. run_screener")
    scr = run_screener(prices[tickers])
    print(scr.to_string())
    assert not scr.empty, "screener empty"

    step("6b. download_ohlcv + run_ohlcv_screener (ATR/stop/liquidity)")
    ohlcv = download_ohlcv(tickers, period="2y")
    assert {"High", "Low", "Close", "Volume"}.issubset(ohlcv.keys()), "OHLCV missing fields"
    assert not ohlcv["Close"].empty, "OHLCV Close empty"
    ohlcv_scr = run_ohlcv_screener(ohlcv)
    print(ohlcv_scr.to_string())
    assert not ohlcv_scr.empty, "ohlcv screener empty"
    spy = ohlcv_scr[ohlcv_scr["ticker"] == "SPY"].iloc[0]
    assert np.isfinite(spy["atr_14"]) and np.isfinite(spy["stop_distance_pct"]), "SPY ATR/stop not finite"
    assert np.isfinite(spy["dollar_vol_20d"]) and spy["liquidity_flag"] == "ok", "SPY liquidity wrong"

    step("6c. compute_betas (1Y weekly beta/corr to SPY)")
    from src.beta import compute_betas
    betas = compute_betas(prices, tickers)
    print(betas.to_string())
    assert not betas.empty, "betas empty"
    assert {"beta_1y", "corr_1y"}.issubset(betas.columns), "beta/corr columns renamed?"
    spy_b = betas[betas["ticker"] == "SPY"]
    assert not spy_b.empty, "SPY beta row missing"
    # SPY спрямо себе си: beta = var/var = 1.0, corr = 1.0 (точно, до закръгляне)
    assert abs(spy_b["beta_1y"].iloc[0] - 1.0) < 0.05, "SPY beta to itself should be ~1.0"
    assert abs(spy_b["corr_1y"].iloc[0] - 1.0) < 0.02, "SPY corr to itself should be ~1.0"

    step("7. render_frontend_data")
    out = Path(__file__).parent.parent / "docs" / "_smoke_data.json"
    fund_empty = pd.DataFrame(columns=["ticker"])
    spark_map = {
        t: [round(float(x), 3) for x in prices[t].resample("W-FRI").last().dropna().tail(104).tolist()]
        for t in tickers if t in prices.columns
    }
    render_frontend_data(deltas, scr, fund_empty, rs, cat_map, name_map, bm_map, out,
                         ohlcv_df=ohlcv_scr, spark_map=spark_map, betas_df=betas)
    import json
    payload = json.load(open(out))
    print(f"as_of={payload['as_of']}, n_etfs={len(payload['etfs'])}, categories={payload['categories']}")
    print("Sample record:", json.dumps(payload['etfs'][0], indent=2))
    assert any(isinstance(e.get("spark"), list) and len(e["spark"]) >= 2 for e in payload["etfs"]), \
        "sparkline data missing from rendered payload"
    assert any(e.get("beta_1y") is not None for e in payload["etfs"]), \
        "beta_1y missing from rendered payload"

    step(f"8. compute_barometer ({len(INDICATORS)} indicators)")
    # 10 индикатора (S15) в 5 фактор-семейства (групова confluence, П2) + контекстни
    # редове GLD/TLT + крива (П3, не гласуват). TIP/IEF + IWF/IWD махнати; XLE/SPY robust_z.
    bar_tickers = ["SPY", "XLE", "GLD", "TLT", "HYG", "LQD", "XLY", "XLP",
                   "IWM", "VUG", "VTV", "^VIX", "^MOVE"]
    bpx = download_prices(bar_tickers, period="2y")
    data_dir = Path(__file__).parent.parent / "data"
    hy = fetch_fred_series("BAMLH0A0HYM2", cache_path=data_dir / "fred_BAMLH0A0HYM2.parquet")
    be = fetch_fred_series("T10YIE", cache_path=data_dir / "fred_T10YIE.parquet")
    bar = compute_barometer(bpx, {"hy_spread": hy, "breakeven_10y": be}, bpx.index[-1])
    for i in bar["indicators"]:
        print(f"  {i['name']:14s} val={i['value']} zone={i['zone']:7s} kind={i['kind']:8s} z={i['z']}")
    print("confluence:", bar["confluence"])
    assert len(bar["indicators"]) == len(INDICATORS) == 10, "indicator count mismatch (expect 10)"
    keys = {i["key"] for i in bar["indicators"]}
    assert not ({"tip_ief", "iwf_iwd"} & keys), "retired indicators still present"
    unknown = [i["name"] for i in bar["indicators"] if i["zone"] == "unknown"]
    assert len(unknown) <= 2, f"too many unknown indicators: {unknown}"
    vix = next(i for i in bar["indicators"] if i["key"] == "vix")
    assert vix["value"] and 5 < vix["value"] < 100, "VIX value implausible"
    hyg = next(i for i in bar["indicators"] if i["key"] == "hyg_lqd")
    assert hyg["kind"] == "robust_z" and hyg["z"] is not None, "HYG/LQD z missing"
    # П2/П3: групова confluence + контекстни редове (backward-compat: старите ключове остават)
    conf = bar["confluence"]
    assert {"alarm_group_count", "alarm_groups", "direction_grouped", "context_rows"} <= conf.keys(), \
        "grouped confluence keys missing (П2)"
    assert {"alarm_count", "net", "has_confluence", "direction"} <= conf.keys(), \
        "legacy confluence keys removed (backward-compat нарушен)"
    assert "gld_tlt" in conf["context_rows"], "GLD/TLT трябва да е контекстен ред (П2), не глас"
    xle = next(i for i in bar["indicators"] if i["key"] == "xle_spy")
    assert xle["kind"] == "robust_z", "XLE/SPY should be robust_z after S15"
    # S16: VUG/VTV има вдигнат собствен alarm-праг 2.5 (trend-contamination)
    vug = next(i for i in bar["indicators"] if i["key"] == "vug_vtv")
    assert vug["z_alarm"] == 2.5, "VUG/VTV z_alarm should be 2.5 after S16"
    # S16: confluence alarm-страната пали на суров alarm_count ≥ ALARM_CONF
    c = bar["confluence"]
    assert c["alarm_conf_threshold"] == 2, "alarm_conf_threshold should be 2"
    if c["alarm_count"] >= c["alarm_conf_threshold"]:
        assert c["has_confluence"] and c["direction"] == "alarm", "alarm cluster should tilt alarm"
    if c["direction"] == "alarm":
        assert c["alarm_count"] >= c["alarm_conf_threshold"], "alarm tilt requires raw alarm_count"

    # S15 contract: публикуваният barometer_feed.json (това, което чете
    # behavioral-tracker скилът) трябва да носи ТОЧНО len(INDICATORS) readings.
    # Затваря открития "12 vs 11" thread от Фаза-1 одита — феедът и скилът са 10.
    feed_path = Path(__file__).parent.parent / "docs" / "barometer_feed.json"
    if feed_path.exists():
        feed = json.load(open(feed_path, encoding="utf-8"))
        n_feed = len(feed.get("readings", []))
        assert n_feed == len(INDICATORS) == 10, \
            f"barometer_feed contract: feed={n_feed} != INDICATORS={len(INDICATORS)} (behavioral-tracker очаква 10)"

    step("9. flows v2 (synthetic 2-snapshot SHARES history: price x Δshares)")
    import tempfile
    flow_path = Path(tempfile.gettempdir()) / "_smoke_shares_history.parquet"
    if flow_path.exists():
        flow_path.unlink()
    d_now = prices.index[-1]
    d_prior = prices.index[-22]  # ~1 месец назад
    # снимка отпреди месец: SPY с базови дялове; снимка сега: SPY +5% дялове = приток
    append_shares_snapshot(flow_path, {"SPY": 1_000_000_000.0, "QQQ": 500_000_000.0}, d_prior)
    append_shares_snapshot(flow_path, {"SPY": 1_050_000_000.0, "QQQ": 500_000_000.0}, d_now)
    sh_hist = load_shares_history(flow_path)
    assert sh_hist["date"].nunique() == 2, "expected 2 shares snapshots"
    flows = compute_flows(sh_hist, prices, d_now)
    print(flows.to_string())
    assert not flows.empty, "flows empty with 2 valid snapshots"
    spy_flow = flows[flows["ticker"] == "SPY"]
    assert not spy_flow.empty and np.isfinite(spy_flow["est_flow"].iloc[0]), "SPY flow not finite"
    assert spy_flow["flow_window_days"].iloc[0] >= 3, "flow window too short"
    # +5% дялове → приток (positive); QQQ непроменени дялове → flat/no row
    assert spy_flow["flow_dir"].iloc[0] == "in", "SPY +5% shares трябва да е приток"
    p_spy_now = float(prices["SPY"].dropna().iloc[-1])
    expected = round(p_spy_now * 50_000_000.0, 0)  # цена_сега × Δдялове (50M)
    assert abs(spy_flow["est_flow"].iloc[0] - expected) < 1.0, "v2 поток != цена×Δдялове"
    # QQQ с непроменени дялове → нулев поток → flat (или изключен)
    qqq_flow = flows[flows["ticker"] == "QQQ"]
    if not qqq_flow.empty:
        assert qqq_flow["flow_dir"].iloc[0] == "flat", "QQQ непроменени дялове трябва flat"
    # крос-чек: AUM-проксито (v1) още работи на отделна история
    aum_path = Path(tempfile.gettempdir()) / "_smoke_aum_history.parquet"
    if aum_path.exists():
        aum_path.unlink()
    append_aum_snapshot(aum_path, {"SPY": 100_000_000_000.0}, d_prior)
    append_aum_snapshot(aum_path, {"SPY": 105_000_000_000.0}, d_now)
    flows_aum = compute_flows_aum(load_aum_history(aum_path), prices, d_now)
    assert not flows_aum.empty, "v1 AUM крос-чек трябва да връща ред"
    flow_path.unlink()
    aum_path.unlink()

    step("10. macro context (synthetic, без мрежа)")
    from src.macro_context import compute_macro_context, compute_gold_copper_item, MACRO_SERIES
    synth = {
        "stlfsi": pd.Series([0.5] * 40, index=pd.date_range("2025-01-01", periods=40, freq="W-FRI")),
        "nfci": pd.Series([-0.4] * 40, index=pd.date_range("2025-01-01", periods=40, freq="W-FRI")),
        "curve_2s10s": pd.Series([-0.2] * 60, index=pd.date_range("2025-01-01", periods=60, freq="D")),
        "recession_prob": pd.Series([5.0] * 40, index=pd.date_range("2025-01-01", periods=40, freq="MS")),
        # usd липсва нарочно → unknown
    }
    mc = compute_macro_context(synth, pd.Timestamp("2026-01-01"))
    zmap = {i["key"]: i["zone"] for i in mc["items"]}
    print("macro zones:", zmap)
    assert len(mc["items"]) == len(MACRO_SERIES), "macro item count mismatch"
    assert zmap["stlfsi"] == "alarm", "STLFSI4 0.5 (>0) трябва да е стрес"
    assert zmap["nfci"] == "base", "NFCI -0.4 (<0) трябва да е норма"
    assert zmap["curve_2s10s"] == "alarm", "инверсия (<0) трябва да е стрес"
    assert zmap["recession_prob"] == "base", "5% recession prob трябва да е калм"
    assert zmap["usd"] == "unknown", "липсваща USD серия трябва да е unknown"
    # GLD/COPX item (S18) — синтетичен: тих базис + рязък последен скок нагоре
    # (бягство към злато) → силно положителен robust_z → stress_dir high → alarm.
    n = 520
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    vals = np.full(n, 4.0) + ((np.arange(n) % 2) * 0.04 - 0.02)  # тих базис ±0.02
    vals[-8:] = np.linspace(4.0, 5.2, 8)                          # скорошен скок
    synth_px = pd.DataFrame({"GLD": vals * 50.0, "COPX": np.full(n, 50.0)}, index=idx)
    gc = compute_gold_copper_item(synth_px, idx[-1])
    print("GLD/COPX item:", gc)
    assert gc["value"] is not None and gc["z"] is not None, "GLD/COPX value/z missing"
    assert gc["zone"] == "alarm", "рязко растящ GLD/COPX (страх) трябва да е стрес"
    # липсваща COPX крак → unknown (smoke вселената няма COPX)
    gc_missing = compute_gold_copper_item(prices, prices.index[-1])
    assert gc_missing["zone"] == "unknown", "липсваща COPX трябва да е unknown"
    # daily_update append-ва GLD/COPX като 6-ти item; огледалваме това тук
    mc["items"].append(gc)
    # render coverage: macro попада в payload-а (5 FRED + 1 price-derived = 6)
    render_frontend_data(deltas, scr, fund_empty, rs, cat_map, name_map, bm_map, out,
                         ohlcv_df=ohlcv_scr, spark_map=spark_map, macro=mc)
    payload2 = json.load(open(out))
    assert payload2.get("macro") and len(payload2["macro"]["items"]) == len(MACRO_SERIES) + 1, \
        "macro context (5 FRED + GLD/COPX) missing from rendered payload"

    step("11. ETF look-through (synthetic summarize + render coverage, без мрежа)")
    from src.lookthrough import summarize_funds
    th = pd.DataFrame(
        {"Name": ["NVIDIA Corp", "Apple Inc", "Microsoft Corp"],
         "Holding Percent": [0.13, 0.12, 0.085]},
        index=pd.Index(["NVDA", "AAPL", "MSFT"], name="Symbol"))
    sw = {"technology": 0.30, "financial_services": 0.13, "healthcare": 0.10, "energy": 0.0}
    conc, holds, sects = summarize_funds(sw, th)
    print(f"conc={conc} holds={holds} sects={sects}")
    assert conc == 33.5, f"top-10 concentration should be 33.5, got {conc}"
    assert holds[0] == ["NVDA", 13.0], "top holding should be NVDA 13.0%"
    assert len(sects) == 3 and sects[0] == ["Technology", 30.0], "sectors top should be Technology 30%"
    assert all(lbl != "energy" for lbl, _ in sects), "zero-weight sector should be dropped"
    # render coverage: JSON колоните се парсват в nested holdings/sectors; суровите се махат
    lt = pd.DataFrame([{
        "ticker": "QQQ", "conc_top10": conc,
        "top_holdings_json": json.dumps(holds), "top_sectors_json": json.dumps(sects)}])
    render_frontend_data(deltas, scr, fund_empty, rs, cat_map, name_map, bm_map, out,
                         ohlcv_df=ohlcv_scr, spark_map=spark_map, lookthrough_df=lt)
    payload3 = json.load(open(out))
    qqq = next(e for e in payload3["etfs"] if e["ticker"] == "QQQ")
    assert qqq.get("conc_top10") == conc, "conc_top10 missing from payload"
    assert isinstance(qqq.get("holdings"), list) and qqq["holdings"][0][0] == "NVDA", \
        "parsed holdings missing from payload"
    assert "top_holdings_json" not in qqq, "raw JSON column should be stripped from payload"

    step("12. COT positioning (synthetic summarize + render coverage, без мрежа)")
    # ПРОЛЕТР7: COT се чете от ядрото (data-core cot_*_net.json, групата primary), не от CFTC.
    from src.cot import summarize_canon, compute_cot, COT_MAP, CanonUnavailable
    # текущ net силно над историята -> percentile 100; net=190, OI=1000 -> 19% от OI
    canon_rows = [{"as_of": f"2026-0{1+i%5}-{10+i:02d}", "primary_net": 20.0, "open_interest": 1000.0}
                  for i in range(11)]
    canon_rows.append({"as_of": "2026-06-09", "primary_net": 190.0, "open_interest": 1000.0})
    summ = summarize_canon(canon_rows)
    print(f"cot summ={summ}")
    assert summ["cot_pctile"] == 100, "current net above all history should be ~100 pctile"
    assert summ["cot_net"] == 190 and summ["cot_pct_oi"] == 19.0, "net/%OI mismatch"
    assert summ["cot_date"] == "2026-06-09", "последният as_of е датата на отчета"
    assert summarize_canon(canon_rows[:5]) is None, "под MIN_HIST седмици -> None"
    # TLT няма серия в ядрото: чужд договор не се показва
    assert COT_MAP["TLT"][0] is None, "TLT не бива да чете чужд договор"
    # без ядро и с require -> червено, не празен COT
    import tempfile as _tf
    _empty = Path(_tf.mkdtemp())
    _old = os.environ.pop("DATACORE_BASE_ROOT", None)
    os.environ["DATACORE_BASE_ROOT"] = str(_empty)
    try:
        from src import cot as _cotmod
        _orig = _cotmod.resolve_canon_dir
        _cotmod.resolve_canon_dir = lambda root=None: None
        try:
            compute_cot(["GLD"], require=True)
            raise AssertionError("недостъпно ядро с require трябва да гърми")
        except CanonUnavailable:
            pass
        _cotmod.resolve_canon_dir = _orig
    finally:
        os.environ.pop("DATACORE_BASE_ROOT", None)
        if _old is not None:
            os.environ["DATACORE_BASE_ROOT"] = _old
    # render coverage: cot скаларите влизат в payload-а (GLD е в smoke вселената)
    cot_df = pd.DataFrame([{"ticker": "GLD", "cot_pctile": 100, "cot_net": 190, "cot_pct_oi": 19.0,
                            "cot_date": "2026-06-09", "cot_market": "Gold (COMEX)", "cot_kind": "Managed money"}])
    render_frontend_data(deltas, scr, fund_empty, rs, cat_map, name_map, bm_map, out,
                         ohlcv_df=ohlcv_scr, spark_map=spark_map, cot_df=cot_df)
    payload4 = json.load(open(out))
    gld = next(e for e in payload4["etfs"] if e["ticker"] == "GLD")
    assert gld.get("cot_pctile") == 100 and gld.get("cot_market") == "Gold (COMEX)", \
        "COT fields missing from payload"
    # ПРОЛЕТР7: потоците са махнати; payload-ът не носи est_flow и съседите му
    assert not any(k in gld for k in ("est_flow", "est_flow_pct", "flow_dir", "flow_window_days")),         "est_flow не бива да се появява в payload-а"

    step("13. movers since last week (synthetic ΔRank diff + render coverage, без мрежа)")
    # Две snapshot дати ~5 търговски дни апарт. Конструираме ранговете така, че:
    #   QQQ +25 (движител нагоре, влиза в топ-2) · XLF -25 (надолу, напуска топ-2)
    #   XLK -20 (движител надолу) · GLD +20 (движител нагоре, под топ-2)
    mv_hist = pd.DataFrame([
        {"date": "2026-06-11", "ticker": "SPY", "percentile_rank": 90.0},
        {"date": "2026-06-11", "ticker": "QQQ", "percentile_rank": 50.0},
        {"date": "2026-06-11", "ticker": "XLK", "percentile_rank": 30.0},
        {"date": "2026-06-11", "ticker": "XLF", "percentile_rank": 85.0},
        {"date": "2026-06-11", "ticker": "GLD", "percentile_rank": 20.0},
        {"date": "2026-06-18", "ticker": "SPY", "percentile_rank": 92.0},
        {"date": "2026-06-18", "ticker": "QQQ", "percentile_rank": 75.0},
        {"date": "2026-06-18", "ticker": "XLK", "percentile_rank": 10.0},
        {"date": "2026-06-18", "ticker": "XLF", "percentile_rank": 60.0},
        {"date": "2026-06-18", "ticker": "GLD", "percentile_rank": 40.0},
    ])
    mv_hist["date"] = pd.to_datetime(mv_hist["date"])
    mv = compute_movers(mv_hist, as_of=pd.Timestamp("2026-06-18"),
                        threshold=15.0, top_n=2, name_map=name_map, category_map=cat_map)
    print("movers:", {k: (len(v) if isinstance(v, list) else v) for k, v in mv.items()})
    assert mv["available"], "movers should be available with 2 snapshots"
    assert mv["prev_date"] == "2026-06-11" and mv["as_of"] == "2026-06-18", "movers dates wrong"
    up_t = {r["ticker"] for r in mv["up"]}
    down_t = {r["ticker"] for r in mv["down"]}
    assert up_t == {"QQQ", "GLD"}, f"up movers wrong: {up_t}"
    assert down_t == {"XLF", "XLK"}, f"down movers wrong: {down_t}"
    qqq_up = next(r for r in mv["up"] if r["ticker"] == "QQQ")
    assert qqq_up["delta"] == 25 and qqq_up["prev"] == 50 and qqq_up["now"] == 75, "QQQ row values wrong"
    assert mv["up"][0]["ticker"] == "QQQ", "up should be sorted by ΔRank desc (QQQ +25 first)"
    assert mv["down"][0]["ticker"] == "XLF", "down should be sorted most-negative first (XLF -25)"
    assert {r["ticker"] for r in mv["entered"]} == {"QQQ"}, "QQQ should enter top-2"
    assert {r["ticker"] for r in mv["left"]} == {"XLF"}, "XLF should leave top-2"
    # праг: при threshold=30 само ±25/±20 НЕ палят → празни списъци, но available
    mv_strict = compute_movers(mv_hist, as_of=pd.Timestamp("2026-06-18"), threshold=30.0, top_n=2)
    assert mv_strict["available"] and not mv_strict["up"] and not mv_strict["down"], \
        "threshold=30 should yield no movers but stay available"
    # render coverage: movers попада в payload-а
    render_frontend_data(deltas, scr, fund_empty, rs, cat_map, name_map, bm_map, out,
                         ohlcv_df=ohlcv_scr, spark_map=spark_map, movers=mv)
    payload5 = json.load(open(out))
    assert payload5.get("movers") and payload5["movers"]["available"], "movers missing from payload"
    assert len(payload5["movers"]["up"]) == 2 and len(payload5["movers"]["entered"]) == 1, \
        "movers payload structure wrong"

    step("14. category-rotation heat-strip (synthetic W-FRI resample + render coverage)")
    # Две категории, 3 W-FRI седмици + 4 ДНЕВНИ snapshot-а в последната седмица
    # (репликира CI дневния append). Resample-ът трябва да остави 1 колона/седмица
    # и да вземе ПОСЛЕДНАТА дневна снимка за последната седмица.
    hs_rows = []
    for d, hot, cold in [("2026-06-05", 60, 40), ("2026-06-12", 70, 30),
                         # последна седмица: 4 дневни снимки, последната (06-19) печели
                         ("2026-06-16", 50, 50), ("2026-06-17", 55, 45),
                         ("2026-06-18", 80, 20), ("2026-06-19", 90, 10)]:
        hs_rows.append({"date": d, "ticker": "AAA", "unadj_percentile": hot, "category": "Hot"})
        hs_rows.append({"date": d, "ticker": "BBB", "unadj_percentile": cold, "category": "Cold"})
    hs_hist = pd.DataFrame(hs_rows)
    hs = compute_heatstrip(hs_hist, n_weeks=3)
    print(f"heatstrip: weeks={hs['weeks']} cats={hs['categories']}")
    assert hs["available"], "heatstrip should be available"
    assert hs["n_weeks"] == 3 and len(hs["weeks"]) == 3, "should resample to 3 W-FRI weeks"
    # последната седмица (06-15→06-19) → взима 06-19 снимката, не 06-16/17/18
    assert hs["weeks"][-1] == "2026-06-19", f"last week should pick latest daily snap, got {hs['weeks'][-1]}"
    # подредба: Hot (90 на последната седмица) преди Cold (10)
    assert hs["categories"][0] == "Hot" and hs["categories"][1] == "Cold", "categories should sort hottest-first"
    assert hs["cells"]["Hot"] == [60.0, 70.0, 90.0], f"Hot cells wrong: {hs['cells']['Hot']}"
    assert hs["cells"]["Cold"] == [40.0, 30.0, 10.0], f"Cold cells wrong: {hs['cells']['Cold']}"
    # render coverage: heatstrip попада в payload-а
    render_frontend_data(deltas, scr, fund_empty, rs, cat_map, name_map, bm_map, out,
                         ohlcv_df=ohlcv_scr, spark_map=spark_map, heatstrip=hs)
    payload6 = json.load(open(out))
    assert payload6.get("heatstrip") and payload6["heatstrip"]["available"], "heatstrip missing from payload"
    assert payload6["heatstrip"]["categories"][0] == "Hot", "heatstrip payload order wrong"

    step("15. calibration drift-gate (evaluate_drift pure logic, без мрежа)")
    from scripts.backtest_thresholds import evaluate_drift, BANDS
    # (a) числа близо до baseline → всичко OK, нула флагове
    calm = {"quad_hi_occ": 20.6, "quad_lo_occ": 17.1, "quad_hi_flip": 8.0,
            "quad_lo_flip": 9.0, "alarm2_rate": 6.9,
            "rz": {"XLE/SPY": 2.2, "IWM/SPY": 8.0, "VUG/VTV": 4.98, "MOVE": 0.2}}
    rows_calm, flag_calm = evaluate_drift(calm)
    print(f"drift calm: any_flag={flag_calm}")
    assert not flag_calm, "baseline-ish numbers should not flag"
    assert all(r["status"] == "OK" for r in rows_calm), "all rows OK on calm input"
    # (b) изместен VUG/VTV (10% > 8% band) + трепка (20% > 15%) → флаг
    drifted = dict(calm)
    drifted["quad_hi_flip"] = 20.0
    drifted["rz"] = dict(calm["rz"]); drifted["rz"]["VUG/VTV"] = 10.0
    rows_dr, flag_dr = evaluate_drift(drifted)
    print(f"drift drifted: any_flag={flag_dr}")
    assert flag_dr, "drifted numbers should flag"
    flagged = {r["name"] for r in rows_dr if r["status"] == "FLAG"}
    assert any("VUG/VTV" in n for n in flagged), "VUG/VTV >8% should flag"
    assert any("HI flip" in n for n in flagged), "HI flip >15% should flag"
    # (c) sanity: occupancy сама (без band) никога не флагва, дори да дрейфне силно
    occ_only = dict(calm); occ_only["quad_hi_occ"] = 50.0
    _, flag_occ = evaluate_drift(occ_only)
    assert not flag_occ, "occupancy has no band → must not flag alone"

    step("16. FRED API JSON parser (S15 hardening, без мрежа)")
    from src.fred import _parse_api_json
    fake = {"observations": [
        {"date": "2026-06-15", "value": "2.31"},
        {"date": "2026-06-16", "value": "."},      # липсваща → пропусната
        {"date": "2026-06-17", "value": "2.29"},
    ]}
    s_api = _parse_api_json(fake, "T10YIE")
    print(f"parsed {len(s_api)} obs, last={float(s_api.iloc[-1])}")
    assert len(s_api) == 2, "missing-value '.' трябва да се пропусне"
    assert abs(float(s_api.iloc[-1]) - 2.29) < 1e-9, "последна стойност грешна"
    assert str(s_api.index[-1].date()) == "2026-06-17", "дата parse грешен"
    # празен/all-missing отговор хвърля (за да задейства fallback горе)
    try:
        _parse_api_json({"observations": [{"date": "2026-06-15", "value": "."}]}, "X")
        raise AssertionError("all-missing трябва да хвърли")
    except ValueError:
        pass

    step("17. intermarket correlations (weekly vs anchors + render coverage)")
    from src.intermarket import compute_intermarket, INTERMARKET_ANCHORS
    # (a) реални цени — котвите, налични в smoke вселената, са SPY/GLD/TLT
    im = compute_intermarket(prices, INTERMARKET_ANCHORS)
    print(f"intermarket: basis={im['basis']} windows={im['windows']} "
          f"anchors={im['anchors']} n_etfs={len(im['data'])}")
    assert im["basis"] == "weekly" and im["windows"] == [26, 52], "intermarket meta wrong"
    assert {"SPY", "GLD", "TLT"}.issubset(set(im["anchors"])), \
        f"smoke anchors missing: {im['anchors']}"
    assert "SPY" in im["data"], "SPY row missing from intermarket data"
    assert "SPY" not in im["data"]["SPY"], "anchor-vs-self трябва да се пропусне"
    for anc, cc in im["data"]["SPY"].items():
        for w in ("c26", "c52"):
            assert cc[w] is None or (-1.0 <= cc[w] <= 1.0), f"corr извън [-1,1] {anc}.{w}={cc[w]}"
    # (b) детерминистичен: цена×k → същи доходности → corr ~+1; (1−r) серия → −r → ~−1
    idx = pd.date_range("2024-01-01", periods=80, freq="W-FRI")
    rng = np.random.RandomState(0)
    r = pd.Series(rng.randn(80) * 0.01, index=idx)
    p_aaa = pd.Series(100 * (1 + r).cumprod().values, index=idx)
    p_same = p_aaa * 3.0                                  # мащаб → идентични доходности
    p_opp = pd.Series(100 * (1 - r).cumprod().values, index=idx)  # доходности = −r
    synth = pd.DataFrame({"AAA": p_aaa, "SAME": p_same, "OPP": p_opp})
    im2 = compute_intermarket(synth, anchors=["AAA"])
    same = im2["data"]["SAME"]["AAA"]["c52"]
    opp = im2["data"]["OPP"]["AAA"]["c52"]
    print(f"synthetic vs AAA: SAME={same} OPP={opp}")
    assert same is not None and same > 0.95, f"мащабирана серия трябва corr ~+1, дадено {same}"
    assert opp is not None and opp < -0.95, f"огледална серия трябва corr ~-1, дадено {opp}"
    assert "AAA" not in im2["data"], "котвата спрямо себе си → без собствен ред"
    # render coverage: intermarket попада в payload-а
    render_frontend_data(deltas, scr, fund_empty, rs, cat_map, name_map, bm_map, out,
                         ohlcv_df=ohlcv_scr, spark_map=spark_map, intermarket=im)
    payload7 = json.load(open(out))
    assert payload7.get("intermarket") and payload7["intermarket"]["data"].get("SPY"), \
        "intermarket missing from rendered payload"
    assert payload7["intermarket"]["anchors"], "intermarket anchors missing from payload"

    print("\n\n>>> SMOKE TEST PASSED <<<")
except Exception:
    print("\n\n>>> SMOKE TEST FAILED <<<")
    traceback.print_exc()
    sys.exit(1)
