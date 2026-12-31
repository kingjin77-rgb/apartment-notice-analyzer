# -*- coding: utf-8 -*-
"""
27. 최근 매매 실거래 — 국토부 아파트 매매 실거래가 상세 → avm_app/trade_index.js

data.js의 단가는 2025.09~2026.08 거래의 중위값에서 멈춰 있었다(01번의 수집월이 코드에 고정).
감정평가는 기준시점에 가까운 거래사례를 쓴다. 이 스크립트는 매일 "오늘 기준 최근 12개월"을
다시 받아, 거래 하나하나를 거래월 지수 → 기준월 지수로 시점수정한 뒤 단지·평형별 중위를 낸다.

  A) 수집: 시군구 × 최근 12개월 → data/trades_recent/<시군구코드>.json (거래 원자료, git 제외)
     - 끝난 달은 한 번만 받는다. 신고기한(계약 후 30일)과 해제 신고 때문에 월말+45일까지는 매일 다시 받는다.
     - 01번은 첫 쪽(999건)만 받아 화성 동탄구 2026.06(2,023건) 같은 달을 절반 버렸다. 끝 쪽까지 받는다.
  B) 색인: data.js 단지와 (지역·동·지번·단지명)으로 연결 → ../trade_index.js
     - 자체 거래 3건 이상 단지: 단가·건수·평형별 단가를 최근 12개월 값으로 교체
     - 거래 0건 단지: 인근 사례단지(comps)의 단가를 최근 값으로 바꿔 비준단가를 다시 계산

채택 기준은 01번과 같다: 해제 신고·직거래 제외, 단지 내 MAD 이상치 제거, 채택 3건 이상.
data.js는 고치지 않는다. 앱이 trade_index.js를 읽어 덮어쓴다(없으면 예전 값 그대로).
"""
import collections, datetime, io, json, os, re, statistics, sys, time
import requests
from dotenv import dotenv_values
from _atomic import dump_json, write_text, single_instance

_HERE = os.path.dirname(os.path.abspath(__file__))
_APP = os.path.dirname(_HERE)
_REPO = os.path.dirname(_APP)
SC = os.path.join(_HERE, "data")
RAW = os.path.join(SC, "trades_recent")
P = lambda *a: print(*a, flush=True)

TODAY = datetime.date.today()
def months_back(n):
    y, m, out = TODAY.year, TODAY.month, []
    for _ in range(n):
        out.append(f"{y}{m:02d}")
        m -= 1
        if not m: y, m = y - 1, 12
    return out[::-1]
YMS = months_back(12)
RESERVE = 300          # 일일한도(10,000)에서 남겨 둘 건수 — 다른 수동 조회용

regions = json.load(io.open(f"{SC}/regions_gyeonggi_224sgg.json", encoding="utf-8"))
nc = json.load(io.open(f"{SC}/national_comps.json", encoding="utf-8"))
CODES = sorted(set(regions) | {str(x["sgg"]) for x in nc})

def month_open(ym, at):
    """그 달 자료가 아직 바뀔 수 있나 — 월말+45일 전에 받은 것이면 다시 받는다."""
    y, m = int(ym[:4]), int(ym[4:])
    end = datetime.date(y + (m == 12), m % 12 + 1, 1) - datetime.timedelta(days=1)
    return datetime.date.fromisoformat(at) < end + datetime.timedelta(days=45)

# ---------- A) 수집 ----------
if "--index-only" not in sys.argv:
    single_instance(os.path.join(SC, ".pipeline.lock"))
    V = {}
    for p in (os.path.join(_REPO, "apartment_notice_analyzer", ".env"),
              os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(_REPO))),
                           "apartment_notice_analyzer", ".env")):
        if os.path.exists(p):
            V = dotenv_values(p)
            if V.get("MOLIT_API_KEY"): break
    KEY = V.get("MOLIT_API_KEY")
    assert KEY, "MOLIT_API_KEY 없음"
    U = "https://apis.data.go.kr/1613000/RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev"
    os.makedirs(RAW, exist_ok=True)
    left = [None]

    class Quota(Exception): pass

    def fetch_month(code, ym):
        rows, page, stat = [], 1, collections.Counter()
        while True:
            if left[0] is not None and left[0] <= RESERVE: raise Quota()
            for attempt in range(6):
                try:
                    r = requests.get(U, params={"serviceKey": KEY, "LAWD_CD": code, "DEAL_YMD": ym,
                                                "numOfRows": "999", "pageNo": str(page)}, timeout=40)
                except requests.RequestException:      # 예외 문구에 인증키가 든 주소가 들어 있어 남기지 않는다
                    time.sleep(2.0 * (attempt + 1)); continue
                if r.headers.get("X-RateLimit-Remaining", "").isdigit():
                    left[0] = int(r.headers["X-RateLimit-Remaining"])
                if "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS" in r.text[:400]: raise Quota()
                rc = re.search(r"<resultCode>(\d+)</resultCode>", r.text)
                if r.status_code == 200 and rc and int(rc.group(1)) == 0: break
                time.sleep(2.0 * (attempt + 1))
            else:
                raise RuntimeError(f"{code} {ym} p{page} 실패")
            items = re.findall(r"<item>(.*?)</item>", r.text, re.S)
            for it in items:
                t = {m.group(1): m.group(2).strip() for m in re.finditer(r"<(\w+)>([^<]*)</\1>", it)}
                stat["전체"] += 1
                if t.get("cdealType") == "O" or t.get("cdealDay"): stat["해제"] += 1; continue
                if "직거래" in (t.get("dealingGbn") or ""): stat["직거래"] += 1; continue
                try:
                    area = float(t["excluUseAr"]); amt = int(t["dealAmount"].replace(",", ""))
                    fl = int(t["floor"]); day = int(t["dealDay"])
                except (KeyError, ValueError):
                    stat["파싱실패"] += 1; continue
                jb = t.get("jibun") or ""
                if area <= 0 or amt <= 0 or fl <= 0 or not jb: stat["파싱실패"] += 1; continue
                # [읍면동, 지번, 단지명, 전용㎡, 금액(만원), 층, 계약일, 건축년도]
                rows.append([t.get("umdNm", ""), jb, t.get("aptNm", ""), area, amt, fl, day, t.get("buildYear", "")])
            total = int((re.search(r"<totalCount>(\d+)</totalCount>", r.text) or [0, 0])[1])
            if page * 999 >= total or not items: return rows, stat
            page += 1

    today, quota, got, calls, tot = TODAY.isoformat(), False, 0, 0, collections.Counter()
    P(f"시군구 {len(CODES)} · 수집월 {YMS[0]}~{YMS[-1]}")
    for i, code in enumerate(CODES):
        f = os.path.join(RAW, f"{code}.json")
        d = json.load(io.open(f, encoding="utf-8")) if os.path.exists(f) else {}
        d = {ym: v for ym, v in d.items() if ym in YMS}          # 12개월 밖으로 밀려난 달은 버린다
        need = [ym for ym in YMS if ym not in d or (d[ym]["at"] != today and month_open(ym, d[ym]["at"]))]
        try:
            for ym in need:
                rows, stat = fetch_month(code, ym)
                d[ym] = {"at": today, "rows": rows}; tot.update(stat); calls += 1
                time.sleep(0.12)
        except Quota:
            quota = True
        except Exception as e:
            P(f"  !! {code} {type(e).__name__}: {str(e)[:80]}")   # 받은 달까지만 저장 → 재실행 시 나머지 재시도
        if need: dump_json(f, d); got += 1
        if quota: break
        if got and got % 25 == 0 and need:
            P(f"  {i + 1}/{len(CODES)}  조회 {calls}건  남은 한도 {left[0]}  {dict(tot)}")
    P(f"수집 끝: 시군구 {got}곳 갱신 · 조회 {calls}건 · 남은 한도 {left[0]} · {dict(tot)}"
      + ("  — 일일한도에 걸려 멈춤, 내일 이어서 받는다" if quota else ""))

if "--fetch-only" in sys.argv:
    sys.exit(0)

# ---------- B) 색인 ----------
ADMIN = ("시", "군", "구", "도")
def reg_key(addr):   # index.html regKey()·23~25번과 같은 규칙
    t = (addr or "").split(); out = t[:1]
    for w in t[1:]:
        if not w.endswith(ADMIN): break
        out.append(w)
    return " ".join(out)

def lot(addr):       # "동|지번"
    t = (addr or "").split()
    return f"{t[-2]}|{t[-1]}" if len(t) >= 3 else None

norm = lambda s: re.sub(r"\(.*?\)|아파트|[\s\-·.,]", "", s or "").lower()

def mad_keep(rows, val):
    if len(rows) < 4: return rows
    vs = [val(r) for r in rows]; med = statistics.median(vs)
    mad = statistics.median(abs(v - med) for v in vs) or 1
    return [r for r, v in zip(rows, vs) if abs(v - med) / (1.4826 * mad) < 3.5]

txt = io.open(os.path.join(_APP, "data.js"), encoding="utf-8").read()
data = json.loads(re.search(r"const COMPLEX_DATA = (\[.*\]);", txt, re.S).group(1))
# 실거래 신고 지번은 '산11-244', 앱 주소는 '11-244'처럼 '산'만 다른 경우가 있다 — 필지 대조는 '산'을 떼고 한다
nosan = lambda l: l.replace("|산", "|") if l else l
# 이름 끝의 '(320)' '(55-25)' 같은 지번 꼬리표는 같은 이름의 다른 단지를 가르는 표시다 — norm()이 괄호를 떼므로
# 지번이 다른 기록을 이름으로 이을 때는 꼬리표가 붙은 이름을 쓰지 않는다(천호동 다성이즈빌(320) ≠ 다성이즈빌아파트(55-25))
JTAG = re.compile(r"\(\s*산?\d[\d\-]*\s*\)")
def by_name(rk, dong, nm):
    bn = byname.get((rk, dong, norm(nm)), [])
    return [] if JTAG.search(nm) or any(JTAG.search(c.get("nm") or "") for c in bn) else bn
bylot, byname = collections.defaultdict(list), collections.defaultdict(list)
for c in data:
    l = nosan(lot(c.get("addr")))
    if l:
        bylot[l].append(c)
        byname[(reg_key(c["addr"]), l.split("|")[0], norm(c.get("nm")))].append(c)

# 월별 지수(23번이 남긴다). 없으면 시점수정 없이 색인하지 않는다 — 보정 안 된 값을 보정된 것처럼 내면 안 된다
MI = json.load(io.open(os.path.join(SC, "time_index_monthly.json"), encoding="utf-8"))
BASE, MON, OLDWIN = MI["base"], MI["r"], MI["win"]
def tfac(rk, ym):    # 거래월 → 기준월. 기준월 뒤 거래는 지수가 아직 없어 1.0
    m = MON.get(rk)
    return m[BASE] / m[ym] if m and ym <= BASE and ym in m and BASE in m else 1.0
def t_old(rk):       # 옛 수집기간(data.js) 자료용: 기준월 ÷ 기간평균 — time_index.js와 같은 값
    m = MON.get(rk)
    return m[BASE] / statistics.mean(m[y] for y in OLDWIN) if m and all(y in m for y in OLDWIN + [BASE]) else 1.0

raw, have = {}, collections.Counter()
for code in CODES:
    f = os.path.join(RAW, f"{code}.json")
    if not os.path.exists(f): continue
    d = json.load(io.open(f, encoding="utf-8"))
    raw[code] = {ym: v["rows"] for ym, v in d.items() if ym in YMS}
    have[len(raw[code])] += 1
complete = sum(1 for c in raw.values() if len(c) == len(YMS))
P(f"원자료: 시군구 {len(raw)}/{len(CODES)} · 12개월 완비 {complete}")
assert complete >= 0.95 * len(CODES), f"수집 미완({complete}/{len(CODES)}) — 색인을 갱신하지 않음. 내일 수집이 이어진 뒤 다시 만든다"

# 시군구코드 → 지역키: 그 코드의 거래 필지가 data.js에서 어느 지역에 있는지 다수결(25번과 같은 방법)
code2reg = {}
for code, months in raw.items():
    lots = {f"{r[0].split()[-1]}|{r[1]}" for rows in months.values() for r in rows if r[0]}
    vote = collections.Counter(reg_key(c["addr"]) for l in lots for c in bylot.get(l, ()))
    if vote:
        top, n = vote.most_common(1)[0]
        if n >= 3 and n / sum(vote.values()) >= 0.6: code2reg[code] = top
P(f"코드→지역 연결 {len(code2reg)}/{len(raw)}")

ent, stat = {}, collections.Counter()      # id(record) → 색인값
def build(rk, rows):
    """rows: [ym, 읍면동, 지번, 단지명, ㎡, 만원, 층, 일, 건축년도] → 색인값. 채택 3건 미만이면 None"""
    keep = mad_keep(rows, lambda r: r[5] / r[4])
    if len(keep) < 3: return None
    U = lambda rs: statistics.median(r[5] * 1e4 / r[4] for r in rs)
    UA = lambda rs: statistics.median(r[5] * 1e4 / r[4] * tfac(rk, r[0]) for r in rs)
    ymd = lambda r: int(r[0]) * 100 + r[7]
    # 기준시점에 가까운 사례 우선: 최근 3개월 거래가 3건 이상이면 그 거래만, 아니면 최근 6개월(3건 이상),
    # 그것도 아니면 12개월 전체로 단가를 낸다. 28번 검증(기준월 거래를 가리고 직전 거래로 맞히기)에서
    # 전체 3.82% → 6개월 우선 3.57% → 3개월 우선 3.42%로 이 순서가 가장 잘 맞았다(2026-12-30, 12,381곳).
    # 지역 지수는 시군구 평균이라, 지수보다 빨리 움직인 단지는 오래된 거래를 지수로 끌어와도 덜 맞는다
    # (은마 76㎡: 2026.02 36.2억 → 11월 31.2억, 같은 기간 강남구 지수 −3.6%).
    def pick(rs):
        for k in (3, 6):
            rk_ = [r for r in rs if r[0] >= YMS[-k]]
            if len(rk_) >= 3: return rk_, k
        return rs, 12
    ba = collections.defaultdict(list)
    for r in keep: ba[round(r[4], 2)].append(r)
    areas, few = [], []
    for a, rs in ba.items():
        use, m = pick(rs) if len(rs) >= 3 else (rs, 12)
        (areas if len(rs) >= 3 else few).append([a, len(use), round(U(use) / 1e3), round(UA(use) / 1e3), m])
    # 1~2건뿐인 평형도 싣는다(건수 그대로) — 앱이 "3건 미만 평형"을 산정할 때 쓰는 근거다(아래 xs_eval)
    areas = sorted(areas, key=lambda x: -x[1])[:8] + sorted(few, key=lambda x: -x[1])[:6]
    last = [[ymd(r), round(r[4], 2), r[5], r[6]] for r in sorted(keep, key=ymd, reverse=True)[:6]]
    use, m = pick(keep)
    return [len(keep), len(rows), round(U(use) / 1e3), round(UA(use) / 1e3),
            min(map(ymd, keep)), max(map(ymd, keep)), areas, last, m]

# 거래 3건 미만 평형을 무엇으로 산정할 때 얼마나 맞는가 — 3건 이상 거래된 평형을 가려 놓고 맞혀 본다.
#   near10/near30/far: 같은 단지에서 면적이 가장 가까운 평형(3건 이상)의 단가 — 면적차 10% 이내 / 30% 이내 / 초과
#   few2/few1: 그 평형의 가장 최근 2건 평균 / 1건으로 나머지 거래의 중위 맞히기
#   cx: 3건 이상인 다른 평형이 없을 때 단지의 나머지 거래 전체 중위
# 앱은 이 오차 중위를 그대로 변동폭으로 쓴다(숫자를 코드에 적지 않는다).
XS = collections.defaultdict(list)
def xs_eval(rk, rows):
    keep = mad_keep(rows, lambda r: r[5] / r[4])
    if len(keep) < 3: return
    V = lambda r: r[5] * 1e4 / r[4] * tfac(rk, r[0])
    M = lambda rs: statistics.median(map(V, rs))
    ba = collections.defaultdict(list)
    for r in keep: ba[round(r[4], 2)].append(r)
    q = {a: rs for a, rs in ba.items() if len(rs) >= 3}
    def pick(rs):
        for k in (3, 6):
            x = [r for r in rs if r[0] >= YMS[-k]]
            if len(x) >= 3: return x
        return rs
    for a, rs in q.items():
        truth = M(pick(rs))
        ob = {b: x for b, x in q.items() if b != a}
        if ob:
            b = min(ob, key=lambda b: abs(b - a)); rel = abs(b - a) / a
            XS["near10" if rel <= .1 else "near30" if rel <= .3 else "far"].append(M(pick(ob[b])) / truth - 1)
        else:
            oth = [r for r in keep if round(r[4], 2) != a]
            if len(oth) >= 3: XS["cx"].append(M(pick(oth)) / truth - 1)
        if len(rs) >= 5:
            s = sorted(rs, key=lambda r: (r[0], r[7]), reverse=True); t2 = M(s[2:])
            XS["few2"].append((V(s[0]) + V(s[1])) / 2 / t2 - 1); XS["few1"].append(V(s[0]) / t2 - 1)

promo = []     # (기록, 색인값) — 거래 0건이던 단지에 최근 자체 거래가 생긴 곳
for code, months in raw.items():
    rk = code2reg.get(code)
    if not rk: stat["지역 미연결 시군구"] += 1; continue
    grp = collections.defaultdict(list)          # (동, 단지명) → 거래
    for ym, rows in months.items():
        for r in rows:
            if r[0]: grp[(r[0].split()[-1], r[2])].append([ym] + r)
    perlot = collections.Counter()               # 한 지번에 단지명이 몇 개 신고됐나
    for (dong, nm), rows in grp.items():
        for jb in {r[2] for r in rows}: perlot[nosan(f"{dong}|{jb}")] += 1
    for (dong, nm), rows in grp.items():
        xs_eval(rk, rows)
        e = build(rk, rows)
        if not e: stat["거래 3건 미만 단지"] += 1; continue
        e.insert(8, nm)       # [.., 최근계약, 신고 단지명, 단지 단가에 쓴 개월수]
        lots = {nosan(f"{dong}|{jb}") for jb in {r[2] for r in rows}}
        cand = [c for l in lots for c in bylot.get(l, ()) if reg_key(c["addr"]) == rk]
        hit = [c for c in cand if c.get("hasT") and (c["nm"] == nm or norm(c["nm"]) == norm(nm) or perlot[nosan(lot(c["addr"]))] == 1)]
        if not hit and len(norm(nm)) >= 4:
            # 지번이 다른 실거래 기록(지적확정으로 지번이 바뀐 신축 등): 같은 지역·같은 동에 그 이름이 한 필지뿐일 때만 잇는다
            bn = by_name(rk, dong, nm)
            if len({lot(c["addr"]) for c in bn}) == 1: hit = [c for c in bn if c.get("hasT")]
        if not hit and not any(c.get("hasT") for c in cand):
            # 거래 0건 기록 — 단지명이 일치하면 자체 실거래 단지로 올린다.
            # 이름이 달라도 그 필지에 신고된 단지명이 하나뿐이고 앱 기록도 하나뿐이면 같은 단지다
            # ('지오베르크' ↔ '용산지오베르크', '현대' ↔ '제기현대' — K-APT는 동이름을 붙여 적는다).
            # 지번이 다르면(신축: 사업 전 대표지번으로 신고) 같은 지역·같은 동에 그 이름이 1곳일 때만.
            z = [c for c in cand if norm(c["nm"]) == norm(nm)]
            if not z and len(cand) == 1 and all(perlot[l] == 1 for l in lots):
                # 준공년이 3년 이상 다르면 같은 필지의 다른 단지다(예: 2004년 준공 기록 ↔ 2016년 준공 거래)
                ys, cy = [r[8] for r in rows if r[8]], str(cand[0].get("yr") or "")
                if not (ys and cy.isdigit()) or abs(int(statistics.mode(ys)) - int(cy)) <= 2: z = cand
            if not z and len(norm(nm)) >= 4:
                bn = by_name(rk, dong, nm)
                # 그 이름에 실거래 기록이 이미 있으면 올리지 않는다(같은 단지의 실거래 기록이 따로 있다)
                if len({lot(c["addr"]) for c in bn}) == 1 and not any(c.get("hasT") for c in bn): z = bn
            # 자체 실거래 단지로 올린다(색인값 11번째 = 건축년도. 앱은 hasT가 아닌 기록에 c 색인이 있으면 승격으로 본다).
            # 거래 없는 평형은 앱이 같은 단지의 가까운 평형 거래로 산정한다(xs) — 인근 단지 비준보다 오차가 작다.
            if z:
                yrs = [r[8] for r in rows if r[8]]
                e = e + [str(statistics.mode(yrs)) if yrs else ""]
                hit = z; promo += [(c, e) for c in z]
        if not hit: stat["data.js에 대응 단지 없음"] += 1; continue
        for c in hit:
            if id(c) not in ent or ent[id(c)][0] < e[0]: ent[id(c)] = e

# 거래 0건 단지: 사례단지 단가를 최근 값으로 바꿔 비준단가를 다시 낸다(15번과 같은 거리역가중)
anc = collections.defaultdict(list)
for c in data:
    if c.get("hasT"): anc[(c["nm"], c.get("unit"))].append(c)
def near(c, x):
    a = anc.get((x["nm"], x["unit"]), [])
    return min(a, key=lambda r: (r["lat"] - c["lat"]) ** 2 + (r["lng"] - c["lng"]) ** 2) if a else None
zent, drift = {}, []
for c in data:
    if c.get("hasT") or id(c) in ent or not c.get("comps") or not c.get("unit"): continue
    rk, t0 = reg_key(c["addr"]), None
    t0 = t_old(rk)
    wts = [1.0 / max(x["d"], 50) ** 2 for x in c["comps"]]
    idw = lambda vs: sum(v * w for v, w in zip(vs, wts)) / sum(wts)
    old = idw([x["adj"] for x in c["comps"]])
    if abs(old - c["unit"]) / c["unit"] > 0.005: stat["비준단가 재현 불일치(건너뜀)"] += 1; continue
    rawv, adjv, disp, m = [], [], [], 0
    for x in c["comps"]:
        a = near(c, x); e = a is not None and ent.get(id(a))
        if e:
            rawv.append(x["adj"] * e[2] * 1e3 / x["unit"]); adjv.append(x["adj"] * e[3] * 1e3 / x["unit"])
            disp.append([e[0], e[2]]); m += 1
        else:
            rawv.append(x["adj"]); adjv.append(x["adj"] * t0); disp.append(0)
    if not m: stat["거래 0건 · 사례단지 갱신 없음"] += 1; continue
    zent[id(c)] = [round(idw(rawv) / 1e3), round(idw(adjv) / 1e3), m, disp]
    drift.append(idw(adjv) / (c["unit"] * t0))

out_c, out_z = collections.defaultdict(dict), collections.defaultdict(dict)
cov = collections.Counter()
for c in data:
    k = f"{reg_key(c.get('addr'))}|{lot(c.get('addr'))}"
    if id(c) in ent: out_c[k][c["nm"]] = ent[id(c)]; cov["자체 실거래 갱신" if c.get("hasT") else "승격"] += 1
    elif id(c) in zent: out_z[k][c["nm"]] = zent[id(c)]; cov["비준단가 갱신"] += 1
    elif c.get("hasT"): cov["자체 실거래 — 최근 12개월 3건 미만(옛 값 유지)"] += 1
    else: cov["거래 0건 — 변동 없음"] += 1
P("적용:", dict(cov)); P("제외:", dict(stat))

# 점검: 옛 단가(×옛 시점수정) 대비 새 단가(거래별 시점수정)
if promo:   # 인근 비준이 실제로 얼마나 맞았나: 승격 단지의 옛 비준단가(×옛 시점수정) ÷ 새 자체 실거래 단가
    pr = sorted(abs(c["unit"] * t_old(reg_key(c["addr"])) / (e[3] * 1e3) - 1) for c, e in promo if c.get("unit") and ent.get(id(c)) is e)
    if pr: P(f"승격 {len(pr)}곳 — 종전 인근 비준단가와 자체 실거래 단가의 차이: 중위 {statistics.median(pr)*100:.1f}% · 90% {pr[int(len(pr)*.9)]*100:.1f}%")
xs = {k: {"n": len(v), "e": round(statistics.median(map(abs, v)) * 100, 2), "b": round(statistics.median(v) * 100, 2)} for k, v in XS.items() if len(v) >= 200}
P("3건 미만 평형 산정 검증(오차 중위 % · 편향 %):", xs)
rat = sorted(ent[id(c)][3] * 1e3 / (c["unit"] * t_old(reg_key(c["addr"]))) for c in data if c.get("hasT") and id(c) in ent and c.get("unit"))
q = lambda v, p: v[int(len(v) * p)]
P(f"자체 실거래 단지 — 새 기준시점 단가 ÷ 옛 기준시점 단가: 5% {q(rat, .05):.3f} · 중위 {q(rat, .5):.3f} · 95% {q(rat, .95):.3f}")
if drift:
    drift.sort(); P(f"거래 0건 단지 — 같은 비율: 5% {q(drift, .05):.3f} · 중위 {q(drift, .5):.3f} · 95% {q(drift, .95):.3f}")
assert cov["자체 실거래 갱신"] >= 5000, "연결된 단지가 너무 적다 — 색인을 갱신하지 않음"
assert 0.8 < q(rat, .5) < 1.25, "새 단가 중위가 옛 값과 크게 다르다 — 단위·연결 점검 필요"

bt_f = os.path.join(SC, "backtest_recency.json")
meta = {"win": f"{YMS[0]}~{YMS[-1]}", "win6": f"{YMS[6]}~{YMS[-1]}", "win3": f"{YMS[-3]}~{YMS[-1]}",
        "bt": json.load(io.open(bt_f, encoding="utf-8")) if os.path.exists(bt_f) else None, "xs": xs, "base": BASE, "at": TODAY.isoformat(),
        "src": "국토교통부 아파트 매매 실거래가 상세 자료 (계약해제·직거래 제외, 단지별 이상치 제거)"}
write_text(os.path.join(_APP, "trade_index.js"), (
    "// 27_trade_recent.py 생성 — 수정 금지\nconst TRADE_INDEX=" +
    json.dumps({**meta, "c": out_c, "z": out_z}, ensure_ascii=False, separators=(",", ":")) + ";\n"))
P(f"trade_index.js 저장 — 자체 실거래 {sum(map(len, out_c.values()))} · 비준 갱신 {sum(map(len, out_z.values()))}")
