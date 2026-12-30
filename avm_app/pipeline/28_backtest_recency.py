# -*- coding: utf-8 -*-
"""
28. 27번의 "최근 몇 개월 거래로 단가를 낼 것인가"를 실제 거래로 검증한다.

기준월(지수가 발표된 가장 최근 달)의 실거래를 가려 놓고, 그 전 달까지의 거래만으로 같은 단지·같은 평형의
㎡단가를 맞혀 본다. 모든 규칙은 거래별 시점수정(거래월 지수 → 기준월 지수) 뒤 중위를 쓴다.

  A  직전 전체(최대 10~11개월)
  B  직전 6개월 3건 이상이면 그것만, 아니면 A
  C  직전 3개월 5건 이상이면 그것만, 아니면 B
  D  직전 3개월 3건 이상이면 그것만, 아니면 B        ← 27번이 쓰는 규칙
  B0 B와 같되 시점수정 없음(지수 보정의 효과 확인용)

data/trades_recent/ 와 data/time_index_monthly.json 을 읽고, 결과 요약을 data/backtest_recency.json 에 남긴다
(27번이 색인에 실어 보고서 문구가 이 숫자를 그대로 쓴다 — 숫자를 화면 코드에 박아 두지 않는다).
"""
import collections, io, json, os, re, statistics, sys
_HERE = os.path.dirname(os.path.abspath(__file__)); _APP = os.path.dirname(_HERE)
SC = os.path.join(_HERE, "data"); RAW = os.path.join(SC, "trades_recent")
P = lambda *a: print(*a, flush=True)
ADMIN = ("시", "군", "구", "도")
def reg_key(addr):
    t = (addr or "").split(); out = t[:1]
    for w in t[1:]:
        if not w.endswith(ADMIN): break
        out.append(w)
    return " ".join(out)
def lot(addr):
    t = (addr or "").split()
    return f"{t[-2]}|{t[-1]}" if len(t) >= 3 else None

MI = json.load(io.open(os.path.join(SC, "time_index_monthly.json"), encoding="utf-8"))
T, MON = MI["base"], MI["r"]
txt = io.open(os.path.join(_APP, "data.js"), encoding="utf-8").read()
data = json.loads(re.search(r"const COMPLEX_DATA = (\[.*\]);", txt, re.S).group(1))
bylot = collections.defaultdict(list)
for c in data:
    if lot(c.get("addr")): bylot[lot(c["addr"])].append(c)

def minus(ym, k):
    y, m = int(ym[:4]), int(ym[4:]) - k
    while m < 1: y, m = y - 1, m + 12
    return f"{y}{m:02d}"
W6, W3 = minus(T, 6), minus(T, 3)
med = statistics.median
res = collections.defaultdict(list); diff = collections.defaultdict(list)
for fn in sorted(os.listdir(RAW)):
    d = json.load(io.open(os.path.join(RAW, fn), encoding="utf-8"))
    if T not in d: continue
    lots = {f"{r[0].split()[-1]}|{r[1]}" for v in d.values() for r in v["rows"] if r[0]}
    vote = collections.Counter(reg_key(c["addr"]) for l in lots for c in bylot.get(l, ()))
    if not vote: continue
    rk = vote.most_common(1)[0][0]; m = MON.get(rk)
    if not m or T not in m: continue
    f = lambda ym: m[T] / m[ym] if ym in m else 1.0
    g = collections.defaultdict(list)
    for ym, v in d.items():
        for r in v["rows"]:
            if r[0]: g[(r[0], r[2])].append((ym, r[3], r[4] * 1e4 / r[3]))
    for rows in g.values():
        prior = [r for r in rows if r[0] < T]
        if len(prior) >= 4:                      # 27번과 같은 단지 내 MAD 이상치 제거
            us = [r[2] for r in prior]; md = med(us); mad = med(abs(u - md) for u in us) or 1
            prior = [r for r in prior if abs(r[2] - md) / (1.4826 * mad) < 3.5]
        for a in {round(r[1], 2) for r in rows if r[0] == T}:
            act = [r[2] for r in rows if r[0] == T and round(r[1], 2) == a]
            pa = [r for r in prior if round(r[1], 2) == a]
            if len(pa) < 3: continue
            p6 = [r for r in pa if r[0] >= W6]; p3 = [r for r in pa if r[0] >= W3]
            adj = lambda rs: med(u * f(ym) for ym, _, u in rs)
            A = adj(pa); B = adj(p6) if len(p6) >= 3 else A
            C = adj(p3) if len(p3) >= 5 else B; D = adj(p3) if len(p3) >= 3 else B
            B0 = med(u for _, _, u in (p6 if len(p6) >= 3 else pa))
            y = med(act)
            for k, v in (("A", A), ("B", B), ("C", C), ("D", D), ("B0", B0)):
                res[k].append((v - y) / y)
            if len(p3) >= 3:
                for k, v in (("A", A), ("B", B), ("D", D)): diff[k].append((v - y) / y)
P(f"기준월 {T} · 검증 대상(단지×평형) {len(res['A'])}곳")
for k in ("A", "B", "C", "D", "B0"):
    e = res[k]; P(f"  {k:>2}  오차 중위(MdAPE) {med(map(abs, e)) * 100:5.2f}%   치우침 중위 {med(e) * 100:+5.2f}%   10% 넘게 틀린 비율 {sum(abs(x) > .1 for x in e) / len(e) * 100:4.1f}%")
P(f"직전 3개월 거래가 3건 이상인 곳만({len(diff['A'])}곳):")
for k in ("A", "B", "D"):
    e = diff[k]; P(f"  {k:>2}  MdAPE {med(map(abs, e)) * 100:5.2f}%   치우침 {med(e) * 100:+5.2f}%")
pct = lambda k: round(med(map(abs, res[k])) * 100, 2)
json.dump({"base": T, "n": len(res["A"]), "all": pct("A"), "m6": pct("B"), "m3": pct("D"), "noadj": pct("B0")},
          io.open(os.path.join(SC, "backtest_recency.json"), "w", encoding="utf-8"))
