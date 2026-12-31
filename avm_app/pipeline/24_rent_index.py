# -*- coding: utf-8 -*-
"""
24. 전세 실거래 교차검증 자료 — 국토부 아파트 전월세 실거래가 → avm_app/rent_index.js

  A) 수집: 시군구 × 2025.09~2026.08(매매 수집기간과 동일) 전세 계약을 필지 단위로 집계
           → data/rent_complex.json (시군구 단위 재개, 성공분만 기록)
  B) 색인: data.js 단지와 (지역·동·지번)으로 매칭, 지역별 전세가율(전세 ㎡단가 ÷ 매매 ㎡단가)
           중위·사분위 산출 → ../rent_index.js

채택 기준(감정 판단):
  - 순수 전세만(월세 0). 월세·반전세는 보증금이 시세를 대표하지 못한다.
  - 갱신계약 제외. 갱신은 5% 상한에 묶여 시세보다 낮다.
  - 단지 내 MAD 이상치 제거, 채택 3건 이상인 필지만.
  - 공공임대(lh) 단지는 전세가율 산출에서 제외. 임대보증금은 규제가격이라 시세가 아니다.

이 스크립트는 data.js를 고치지 않는다(22번 배치가 data.js를 통째로 다시 쓰므로 충돌 방지).
"""
import collections, io, json, os, re, statistics, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
import requests
from dotenv import dotenv_values
from _atomic import dump_json, write_text, single_instance

_HERE = os.path.dirname(os.path.abspath(__file__))
_APP = os.path.dirname(_HERE)
_REPO = os.path.dirname(_APP)
SC = os.path.join(_HERE, "data")
V = {}
for p in (os.path.join(_REPO, "apartment_notice_analyzer", ".env"),
          # 워크트리(<본체>/.claude/worktrees/<이름>)에서 본체 리포의 .env
          os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(_REPO))),
                       "apartment_notice_analyzer", ".env")):
    if os.path.exists(p):
        V = dotenv_values(p)
        if V.get("MOLIT_API_KEY"): break
KEY = V.get("MOLIT_API_KEY")
assert KEY, "MOLIT_API_KEY 없음"

U = "https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent"
YMS = [f"2025{m:02d}" for m in range(9, 13)] + [f"2026{m:02d}" for m in range(1, 9)]
CKPT = os.path.join(SC, "rent_complex.json")
P = lambda *a: print(*a, flush=True)

regions = json.load(io.open(f"{SC}/regions_gyeonggi_224sgg.json", encoding="utf-8"))
nc = json.load(io.open(f"{SC}/national_comps.json", encoding="utf-8"))
CODES = sorted(set(regions) | {str(x["sgg"]) for x in nc})

done = json.load(io.open(CKPT, encoding="utf-8")) if os.path.exists(CKPT) else {}
_lk = threading.Lock()
QUOTA = [False]

class Quota(Exception): pass

def fetch_month(code, ym):
    rows, page = [], 1
    while True:
        for attempt in range(6):
            r = requests.get(U, params={"serviceKey": KEY, "LAWD_CD": code, "DEAL_YMD": ym,
                                        "numOfRows": "999", "pageNo": str(page)}, timeout=30)
            if "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS" in r.text[:400]:
                raise Quota()
            rc = re.search(r"<resultCode>(\d+)</resultCode>", r.text)
            if r.status_code == 200 and rc and int(rc.group(1)) == 0:   # "000"/"00"/"0" 모두 성공
                break
            # 429는 대개 초당 제한이다(12.16: 일일한도로 오판해 3개 시군구만 받고 멈췄다).
            # 쉬었다 재시도하고, 끝까지 429일 때만 일일한도로 본다.
            time.sleep(2.0 * (attempt + 1))
        else:
            if r.status_code == 429: raise Quota()
            raise RuntimeError(f"{code} {ym} p{page} 실패")
        items = re.findall(r"<item>(.*?)</item>", r.text, re.S)
        for it in items:
            rows.append({m.group(1): m.group(2).strip()
                         for m in re.finditer(r"<(\w+)>([^<]*)</\1>", it)})
        if len(items) < 999: return rows
        page += 1

def mad_filter(vals):
    if len(vals) < 4: return vals
    med = statistics.median(vals)
    mad = statistics.median(abs(v - med) for v in vals) or 1
    return [v for v in vals if abs(v - med) / (1.4826 * mad) < 3.5]

def work(code):
    if code in done or QUOTA[0]: return
    by, nm, stat = collections.defaultdict(list), {}, collections.Counter()
    try:
        for ym in YMS:
            for t in fetch_month(code, ym):
                stat["전체"] += 1
                try:
                    area = float(t.get("excluUseAr") or 0)
                    dep = float((t.get("deposit") or "0").replace(",", "")) * 1e4
                    mrent = float((t.get("monthlyRent") or "0").replace(",", ""))
                except ValueError:
                    stat["파싱실패"] += 1; continue
                if mrent > 0: stat["월세"] += 1; continue
                if "갱신" in (t.get("contractType") or ""): stat["갱신"] += 1; continue
                dong = (t.get("umdNm") or "").split()[-1:] or [""]
                jb = t.get("jibun") or ""
                if area <= 0 or dep <= 0 or not jb: stat["파싱실패"] += 1; continue
                k = f"{dong[0]}|{jb}"
                by[k].append(dep / area); nm[k] = t.get("aptNm", "")
    except Quota:
        QUOTA[0] = True; return
    except Exception as e:
        P(f"  !! {code} {type(e).__name__}: {str(e)[:80]}"); return   # 실패는 기록 안 함 → 재실행 시 재시도
    out = {}
    for k, us in by.items():
        us = mad_filter(us)
        if len(us) >= 3:
            out[k] = [round(statistics.median(us)), len(us), nm[k]]
    with _lk:
        done[code] = out
        if len(done) % 5 == 0:
            dump_json(CKPT, dict(done))
            P(f"  수집 {len(done)}/{len(CODES)}  {code} 전세필지 {len(out)}  {dict(stat)}")

if "--index-only" not in sys.argv:
    single_instance(os.path.join(SC, ".pipeline.lock"))
    P(f"시군구 {len(CODES)} · 기수집 {len(done)}")
    with ThreadPoolExecutor(max_workers=2) as ex:   # 4면 초당 제한(429)에 걸린다
        list(ex.map(work, CODES))
    dump_json(CKPT, done)
    P(f"수집 {len(done)}/{len(CODES)}" + ("  — 일일한도 소진, 내일 재실행하면 이어서 받는다" if QUOTA[0] else ""))

# ---------- B) 색인 ----------
ADMIN = ("시", "군", "구", "도")
def reg_key(addr):   # index.html regKey()·23번 reg_key()와 같은 규칙
    t = (addr or "").split(); out = t[:1]
    for w in t[1:]:
        if not w.endswith(ADMIN): break
        out.append(w)
    return " ".join(out)

def lot(addr):       # index.html lotKey()와 같은 규칙: "동|지번"
    t = (addr or "").split()
    return f"{t[-2]}|{t[-1]}" if len(t) >= 3 else None

txt = io.open(os.path.join(_APP, "data.js"), encoding="utf-8").read()
data = json.loads(re.search(r"const COMPLEX_DATA = (\[.*\]);", txt, re.S).group(1))
bylot = collections.defaultdict(list)
for c in data:
    l = lot(c.get("addr"))
    if l: bylot[l].append(c)

# 시군구코드 → 주소 지역키: 같은 (동|지번)을 가진 단지들의 다수결로 배운다(코드표 하드코딩 없음)
code2reg = {}
for code, lots in done.items():
    vote = collections.Counter(reg_key(c["addr"]) for l in lots for c in bylot.get(l, ()))
    if vote:
        top, n = vote.most_common(1)[0]
        if n >= 3 and n / sum(vote.values()) >= 0.6: code2reg[code] = top
P(f"코드→지역 매핑 {len(code2reg)}/{len(done)}")

idx = {}
for code, lots in done.items():
    rk = code2reg.get(code)
    if not rk: continue
    for l, (u, n, _nm) in lots.items():
        if any(reg_key(c["addr"]) == rk for c in bylot.get(l, ())):
            idx[f"{rk}|{l}"] = [round(u / 1e4), n]      # 만원/㎡

def jeonse(c):
    return idx.get(f"{reg_key(c.get('addr'))}|{lot(c.get('addr'))}")

ratios = collections.defaultdict(list)
for c in data:
    j = jeonse(c)
    if j and c.get("hasT") and not c.get("lh") and c.get("unit"):
        r = j[0] * 1e4 / c["unit"]
        if 0.15 < r < 1.2:                                # 입력오류 방어
            ratios[reg_key(c["addr"])].append((r, c))
G = {}
for rk, rs in ratios.items():
    if len(rs) < 10: continue                              # 표본 10단지 미만 지역은 전세가율을 내지 않는다
    # 범위는 10~90% 구간. 사분위(25~75%)로 잡으면 정의상 단지 절반이 '범위 밖'이 돼 경고가 무의미해진다.
    v = sorted(r for r, _ in rs); q = statistics.quantiles(v, n=10)
    G[rk] = [round(statistics.median(v), 4), len(v), round(q[0], 4), round(q[8], 4)]

# 백테스트: 실거래 보유 단지의 매매단가를 '전세단가 ÷ 지역 전세가율'로 맞혀본다
apes = [abs(jeonse(c)[0] * 1e4 / G[rk][0] - c["unit"]) / c["unit"]
        for rk, rs in ratios.items() if rk in G for _, c in rs]
mdape = statistics.median(apes) * 100 if apes else float("nan")
cov = collections.Counter()
for c in data:
    if c.get("lh"): continue
    if jeonse(c): cov["hasT" if c.get("hasT") else ("est_지역율있음" if reg_key(c["addr"]) in G else "est_지역율없음")] += 1
P(f"전세 색인 필지 {len(idx)} · 전세가율 산출 지역 {len(G)} · 적용가능 단지 {dict(cov)}")
P(f"백테스트(실거래 보유 {len(apes)}단지): 전세환산 매매단가 MdAPE {mdape:.2f}%")
if G:
    gv = sorted(g[0] for g in G.values())
    P(f"지역 전세가율 min/med/max {gv[0]} {statistics.median(gv)} {gv[-1]}")
    assert 0.2 < gv[0] and gv[-1] < 1.0, "비정상 전세가율"

# ---------- C) 인근 전세가율 — 거래0건 단지의 전세환산(시산가액 조정)용 ----------
# 26번 실측: 본건 전세단가 ÷ '유사도 순 인근 단지들의 전세가율 중위'는 지역(시군구) 전세가율로
# 나누는 것보다 훨씬 정확하다(MdAPE 6.45% vs 8.36%, 비준 단독 9.10%). 전세가율은 입지·연식에
# 따라 달라지기 때문이다. 선정 규칙은 15번 비준과 같다(2km, 거리 + 연식차/10 + 면적차).
import math
bt_f = os.path.join(SC, "backtest_blend.json")
BT = json.load(io.open(bt_f, encoding="utf-8")) if os.path.exists(bt_f) else None
L = {}
if BT:
    yr_of = lambda c: int(c["yr"]) if str(c.get("yr", "")).isdigit() else None
    area_of = lambda c: statistics.median([a["a"] for a in c["areas"]]) if c.get("areas") else None
    def hav(a1, o1, a2, o2):
        p = math.radians
        x = math.sin(p(a2 - a1) / 2) ** 2 + math.cos(p(a1)) * math.cos(p(a2)) * math.sin(p(o2 - o1) / 2) ** 2
        return 2 * 6371000.0 * math.asin(math.sqrt(x))
    GRID = 0.01
    grid = collections.defaultdict(list)
    for rs in ratios.values():
        for r, a in rs:
            if a.get("lat") and yr_of(a): grid[(int(a["lat"] / GRID), int(a["lng"] / GRID))].append((r, a))
    for c in data:
        if c.get("hasT") or c.get("lh") or not c.get("lat") or not jeonse(c): continue
        key = f"{reg_key(c['addr'])}|{lot(c['addr'])}"
        if key in L: continue
        gi, gj, ty, ta = int(c["lat"] / GRID), int(c["lng"] / GRID), yr_of(c), area_of(c)
        cand = []
        for di in range(-3, 4):
            for dj in range(-3, 4):
                for r, a in grid.get((gi + di, gj + dj), ()):
                    d = hav(c["lat"], c["lng"], a["lat"], a["lng"])
                    if d > 2000: continue
                    s = d / 1000.0
                    if ty:
                        dy = abs(yr_of(a) - ty); s += dy / 10.0 + (2.0 if dy > 20 else 0)
                    aa = area_of(a)
                    if ta and aa: s += 0.5 * abs(aa - ta) / max(ta, 1)
                    cand.append((s, round(d), r, a["nm"]))
        cand.sort()
        top = cand[:BT["k"]]
        if len(top) >= 4:      # 3개 이하는 26번에서 오차가 비준보다 나빴다 — 환산하지 않는다
            L[key] = [round(statistics.median(r for _, _, r, _ in top), 4),
                      [[nm, d, round(r, 3)] for _, d, r, nm in top]]
    P(f"인근 전세가율 산출 단지(거래0건) {len(L)}")

meta = {"win": f"{YMS[0]}~{YMS[-1]}", "mdape": round(mdape, 2), "nbt": len(apes),
        "src": "국토교통부 아파트 전월세 실거래가 자료 (순수 전세, 갱신계약 제외)"}
# 체크포인트가 날아간 뒤 일부 시군구만 다시 받은 상태로 온전한 색인을 덮어쓰지 않는다
assert len(done) >= 0.95 * len(CODES), f"전세 수집 {len(done)}/{len(CODES)} — 색인을 갱신하지 않음"
assert BT, "backtest_blend.json 없음 — 전세 혼합 가중이 빠진 색인을 쓰지 않음"
write_text(os.path.join(_APP, "rent_index.js"), (
    "// 24_rent_index.py 생성 — 수정 금지\nconst RENT_INDEX=" +
    json.dumps({**meta, "bt": BT, "g": G, "c": idx, "l": L}, ensure_ascii=False, separators=(",", ":")) + ";\n"))
P("rent_index.js 저장")
