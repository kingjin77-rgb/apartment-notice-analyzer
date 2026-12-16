# -*- coding: utf-8 -*-
"""거래0건 단지 추정에 '이 단지 자체의 전세 실거래'를 섞으면 오차가 얼마나 줄어드는지 실측한다.

배경 — 비준(인근 3건) 추정 오차는 MdAPE 9.38%(19·20번). 24번 전세 수집이 전국으로
끝나자 '전세단가 ÷ 지역 전세가율' 환산의 오차가 9.01%로 비준과 비슷해졌다. 두 추정은
근거가 다르므로(인근 매매 vs 본건 전세) 오차가 서로 덜 겹친다 — 섞으면 줄어들 수 있다.

방법 — 19번과 같은 홀드아웃. 실거래 보유 단지를 거래0건인 척 가리고,
  (가) 비준: 15번 확정 설정(k=3, 2km, 연식·면적 가중, 연식보정)
  (나) 전세환산-지역: 본건 전세단가 ÷ 시군구 전세가율 중위(자기 제외)
  (다) 전세환산-인근: 본건 전세단가 ÷ 인근 단지들의 전세가율 중위(자기·동일지번 제외)
  (라) (가)와 (다)의 기하평균 가중
을 실제 ㎡단가와 대조한다. 측정 없이 가액 산식을 바꾸지 않는다는 원칙의 근거 자료.

사용법: python 26_backtest_rent_blend.py
"""
import collections, io, json, math, os, random, re, statistics, sys
if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
_HERE = os.path.dirname(os.path.abspath(__file__))
_APP = os.path.dirname(_HERE)
LOG = io.open(os.path.join(_HERE, "data", "backtest_blend_log.txt"), "w", encoding="utf-8")
P = lambda *a: (print(*a, file=LOG), LOG.flush(), print(*a))

data = json.loads(re.search(r"const COMPLEX_DATA = (\[.*\]);",
                            io.open(os.path.join(_APP, "data.js"), encoding="utf-8").read(), re.S).group(1))
RENT = json.loads(re.search(r"const RENT_INDEX=(\{.*\});",
                            io.open(os.path.join(_APP, "rent_index.js"), encoding="utf-8").read(), re.S).group(1))["c"]

ADMIN = ("시", "군", "구", "도")
def reg_key(addr):
    t = (addr or "").split(); out = t[:1]
    for w in t[1:]:
        if not w.endswith(ADMIN): break
        out.append(w)
    return " ".join(out)
def jeonse(c):          # 원/㎡ 또는 None
    t = (c.get("addr") or "").split()
    j = RENT.get(f"{reg_key(c.get('addr'))}|{t[-2]}|{t[-1]}") if len(t) >= 3 else None
    return j[0] * 1e4 if j else None

anchors = [c for c in data if c.get("hasT") and c.get("unit") and c.get("lat")
           and str(c.get("yr", "")).isdigit() and not c.get("lh")]
for a in anchors:
    j = a["_j"] = jeonse(a)
    a["_r"] = j / a["unit"] if j and 0.15 < j / a["unit"] < 1.2 else None
truth = [c for c in anchors if (c.get("n") or 0) >= 8 and c["_r"]]
random.seed(20261216)
sample = random.sample(truth, min(4000, len(truth)))
P(f"앵커 {len(anchors)} · 전세 보유 정답후보(거래 8건+) {len(truth)} · 표본 {len(sample)}")

R = 6371000.0
def hav(a1, o1, a2, o2):
    p = math.radians
    x = math.sin(p(a2 - a1) / 2) ** 2 + math.cos(p(a1)) * math.cos(p(a2)) * math.sin(p(o2 - o1) / 2) ** 2
    return 2 * R * math.asin(math.sqrt(x))
GRID = 0.01
grid = collections.defaultdict(list)
for a in anchors: grid[(int(a["lat"] / GRID), int(a["lng"] / GRID))].append(a)

def fit(pts):
    n = len(pts)
    if n < 8: return None
    mx = sum(p[0] for p in pts) / n; my = sum(p[1] for p in pts) / n
    sxx = sum((p[0] - mx) ** 2 for p in pts)
    if not sxx: return None
    b = sum((p[0] - mx) * (p[1] - my) for p in pts) / sxx
    sst = sum((p[1] - my) ** 2 for p in pts)
    ssr = sum((p[1] - (my - b * mx + b * p[0])) ** 2 for p in pts)
    return b, (1 - ssr / sst if sst else 0)
by_sido = collections.defaultdict(list)
for c in anchors: by_sido[c["addr"].split()[0]].append((int(c["yr"]), math.log(c["unit"])))
COEF = {s: (f[0] if (f := fit(p)) and len(p) >= 100 and f[1] >= 0.15 else 0.0) for s, p in by_sido.items()}
area_of = lambda c: statistics.median([a["a"] for a in c["areas"]]) if c.get("areas") else None

byreg = collections.defaultdict(list)
for a in anchors:
    if a["_r"]: byreg[reg_key(a["addr"])].append(a)

K_RATIO = 7   # 아래 스윕에서 정한 값
rows = []   # (실제, 비준, 전세-지역, 전세-인근, 인근표본수, 본건전세, 인근전세가율목록, 본건연식)
for c in sample:
    gi, gj = int(c["lat"] / GRID), int(c["lng"] / GRID)
    same = lambda a: a is c or (a.get("umd") == c.get("umd") and a.get("jibun") == c.get("jibun")) or a.get("nm") == c.get("nm")
    cand = [(hav(c["lat"], c["lng"], a["lat"], a["lng"]), a)
            for di in range(-3, 4) for dj in range(-3, 4) for a in grid.get((gi + di, gj + dj), ()) if not same(a)]
    cand = [(d, a) for d, a in cand if d <= 2000]
    if len(cand) < 3: continue
    ty, ta = int(c["yr"]), area_of(c)
    loc = fit([(int(a["yr"]), math.log(a["unit"])) for _, a in cand])
    coef = loc[0] if (loc and loc[1] >= 0.15) else COEF.get(c["addr"].split()[0], 0.0)
    def score(d, a):
        dy = abs(int(a["yr"]) - ty); s = d / 1000.0 + dy / 10.0 + (2.0 if dy > 20 else 0)
        aa = area_of(a)
        return s + (0.5 * abs(aa - ta) / max(ta, 1) if ta and aa else 0)
    cand.sort(key=lambda x: score(*x))
    vals = [(a["unit"] * max(0.7, min(1.3, math.exp(coef * (ty - int(a["yr"]))))), 1.0 / max(d, 50) ** 2) for d, a in cand[:3]]
    comp = sum(v * w for v, w in vals) / sum(w for _, w in vals)
    reg = [a["_r"] for a in byreg[reg_key(c["addr"])] if not same(a)]
    jr = c["_j"] / statistics.median(reg) if len(reg) >= 10 else None
    allr = [(a["_r"], d, int(a["yr"])) for d, a in cand if a["_r"]]   # 유사도(거리·연식·면적) 순
    near = [r for r, _, _ in allr[:K_RATIO]]
    jn = c["_j"] / statistics.median(near) if len(near) >= 3 else None
    rows.append((c["unit"], comp, jr, jn, len(near), c["_j"], allr, ty))

def rep(title, pairs):
    e = sorted(abs(p - u) / u * 100 for u, p in pairs if p)
    if not e: P(f"{title}: 표본 없음"); return None
    w = lambda t: sum(1 for x in e if x <= t) / len(e) * 100
    P(f"{title:<34} MdAPE {statistics.median(e):5.2f}%  ±3% {w(3):4.1f}%  ±5% {w(5):4.1f}%  ±10% {w(10):4.1f}%  n={len(e)}")
    return round(statistics.median(e), 2)

both = [r for r in rows if r[3]]     # 인근 전세가율까지 구해진 표본(같은 표본으로 비교)
P(f"\n비교 표본 {len(both)} (비준·전세-인근 모두 산출)")
m_comp = rep("(가) 비준", [(u, cp) for u, cp, *_ in both])
m_reg = rep("(나) 전세환산-지역 전세가율", [(u, jr) for u, _, jr, *_ in both])
m_loc = rep("(다) 전세환산-인근 전세가율", [(u, jn) for u, _, _, jn, *_ in both])
mix = {w: rep(f"(라) 기하평균 비준{1 - w:.1f}:전세-인근{w:.1f}", [(u, cp ** (1 - w) * jn ** w) for u, cp, _, jn, *_ in both])
       for w in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8)}
# 채택 가중: 최저 오차에서 0.1%p 이내인 것 중 전세 비중이 가장 낮은 값(주방식인 비준을 최대한 남긴다)
best = min(mix.values()); W = min(w for w, m in mix.items() if m <= best + 0.1)
P(f"\n■ 채택: 전세-인근 가중 {W} (MdAPE {mix[W]}%, 비준 단독 {m_comp}% 대비 {m_comp - mix[W]:.2f}%p 개선)")
# 24번이 읽어 rent_index.js에 싣는다(앱·보고서가 이 실측값을 그대로 인용)
json.dump({"n": len(both), "k": K_RATIO, "comp": m_comp, "region": m_reg, "local": m_loc, "w": W, "mix": mix[W]},
          io.open(os.path.join(_HERE, "data", "backtest_blend.json"), "w", encoding="utf-8"))
P("\n■ 스윕 — 인근 전세가율을 몇 개 단지로 낼 것인가 (유사도 순 상위 k)")
for k in (3, 5, 7, 10, 15, 25):
    rep(f"   k={k}", [(u, j / statistics.median([r for r, _, _ in al[:k]])) for u, _, _, _, _, j, al, _ in both if len(al) >= 3])
P("■ 스윕 — 선정 기준을 바꾸면")
rep("   거리순 7개", [(u, j / statistics.median([r for r, _, _ in sorted(al, key=lambda x: x[1])[:7]])) for u, _, _, _, _, j, al, _ in both])
rep("   연식차 순 7개(2km 내)", [(u, j / statistics.median([r for r, _, _ in sorted(al, key=lambda x: abs(x[2] - ty))[:7]])) for u, _, _, _, _, j, al, ty in both])
rep("   2km 내 전체", [(u, j / statistics.median([r for r, _, _ in al])) for u, _, _, _, _, j, al, _ in both])
print("DONE")
