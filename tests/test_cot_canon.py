# -*- coding: utf-8 -*-
"""ПРОЛЕТР7 (26.11.2026): COT на радара се чете от ядрото (data-core), не от CFTC.

За злато на 10.11.2026 радарът показваше 112 341 (CFTC, само фючърси), ядрото 114 406
(фючърси и опции). След ремонта числото и датата са тези на ядрото. Тестовете с истинското
ядро се пропускат, ако копието му не е достъпно (CI без ключа за data-core)."""
import json

import pytest

from src.cot import COT_MAP, compute_cot, resolve_canon_dir, summarize_canon

CANON = resolve_canon_dir()
need_canon = pytest.mark.skipif(CANON is None, reason="ядрото (data-core) не е достъпно")


def _rows(sid):
    return json.loads((CANON / f"{sid}.json").read_text(encoding="utf-8"))


@need_canon
def test_gold_on_10_11_is_the_canon_number():
    rows = [r for r in _rows("cot_gold_net") if r["as_of"] <= "2026-11-10"]
    s = summarize_canon(rows)
    assert s["cot_date"] == "2026-11-10"
    assert s["cot_net"] == 114406  # не 112 341 (CFTC само фючърси)


@need_canon
def test_radar_date_is_the_canon_last_tuesday():
    df = compute_cot(["GLD", "IAU"], root=CANON.parent.parent)
    last = _rows("cot_gold_net")[-1]
    for _, r in df.iterrows():
        assert r["cot_date"] == last["as_of"]
        assert r["cot_net"] == int(last["primary_net"])


@need_canon
def test_every_mapped_series_exists_in_canon():
    for etf, (sid, _, _) in COT_MAP.items():
        if sid is not None:
            assert (CANON / f"{sid}.json").exists(), f"{etf}: липсва {sid}"


def test_tlt_has_no_foreign_contract():
    sid, _, label = COT_MAP["TLT"]
    assert sid is None and "няма серия" in label
