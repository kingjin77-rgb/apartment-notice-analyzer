# -*- coding: utf-8 -*-
"""
25. 분양권 전매 실거래 — 국토부 아파트 분양권전매 실거래가 → avm_app/presale_index.js

입주 전·신축 단지는 매매 실거래가 없어 인근 단지 비준으로만 추정한다. 그런데 그 단지
자체의 분양권이 거래되고 있다면 그것이 본건에 가장 가까운 거래사례다.

  A) 수집: 시군구 × 2025.09~2026.08(매매 수집기간과 동일) → data/presale_complex.json
  B) 색인: data.js 단지와 (지역·동·지번)으로 매칭 → ../presale_index.js

채택 기준(감정 판단):
  - 분양권만. 입주권(조합원)은 권리가액·추가분담금 구조라 거래금액이 총액을 대표하지 못한다.
  - 해제 신고된 거래 제외. 단지 내 MAD 이상치 제거, 채택 3건 이상인 필지만.
  - 신고금액은 분양가+프리미엄 총액이며 발코니 확장·옵션비는 들어 있지 않다(보고서에 명시).

시군구코드→지역 대응은 24번 전세 수집분(rent_complex.json)까지 합쳐 다수결로 배운다.
분양권만으로는 시군구당 필지가 적어 표가 모자라기 때문이다. data.js는 고치지 않는다.
"""
import collections, io, json, os, re, statistics, sys, time
import requests
from dotenv import dotenv_values
from _atomic import dump_json, write_text, single_instance

_HERE = os.path.dirname(os.path.abspath(__file__))
_APP = os.path.dirname(_HERE)
_REPO = os.path.dirname(_APP)
SC = os.path.join(_HERE, "data")
V = {}
for p in (os.path.join(_REPO, "apartment_notice_analyzer", ".env"),
          os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(_REPO))),
                       "apartment_notice_analyzer", ".env")):
    if os.path.exists(p):
        V = dotenv_values(p)
        if V.get("MOLIT_API_KEY"): break
KEY = V.get("MOLIT_API_KEY")

U = "https://apis.data.go.kr/1613000/RTMSDataSvcSilvTrade/getRTMSDataSvcSilvTrade"
YMS = [f"2025{m:02d}" for m in range(9, 13)] + [f"2026{m:02d}" for m in range(1, 9)]
CKPT = os.path.join(SC, "presale_complex.json")
P = lambda *a: print(*a, flush=True)

regions = json.load(io.open(f"{SC}/regions_gyeonggi_224sgg.json", encoding="utf-8"))
nc = json.load(io.open(f"{SC}/national_comps.json", encoding="utf-8"))
CODES = sorted(set(regions) | {str(x["sgg"]) for x in nc})
done = json.load(io.open(CKPT, encoding="utf-8")) if os.path.exists(CKPT) else {}

class Quota(Exception): pass

def fetch_month(code, ym):
    rows, page = [], 1
    while True:
        for attempt in range(6):
            r = requests.get(U, params={"serviceKey": KEY, "LAWD_CD": code, "DEAL_YMD": ym,
                                        "numOfRows": "999", "pageNo": str(page)}, timeout=30)
            if "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS" in r.text[:400]: raise Quota()
            rc = re.search(r"<resultCode>(\d+)</resultCode>", r.text)
            if r.status_code == 200 and rc and int(rc.group(1)) == 0: break
            time.sleep(2.0 * (attempt + 1))        # 429는 대개 초당 제한 — 쉬었다 재시도
        else:
            if r.status_code == 429: raise Quota()
            raise RuntimeError(f"{code} {ym} p{page} 실패")
        items = re.findall(r"<item>(.*?)</item>", r.text, re.S)
        rows += [{m.group(1): m.group(2).strip() for m in re.finditer(r"<(\w+)>([^<]*)</\1>", it)}
                 for it in items]
        if len(items) < 999: return rows
        page += 1

def mad_filter(vals):
    if len(vals) < 4: return vals
    med = statistics.median(vals)
    mad = statistics.median(abs(v - med) for v in vals) or 1
    return [v for v in vals if abs(v - med) / (1.4826 * mad) < 3.5]

def collect(code):
    by, nm, stat = collections.defaultdict(list), {}, collections.Counter()
    ar = collections.defaultdict(lambda: collections.defaultdict(list))   # 필지별 · 전용면적별 ㎡단가
    for ym in YMS:
        for t in fetch_month(code, ym):
            stat["전체"] += 1
            if "입" in (t.get("ownershipGbn") or ""): stat["입주권"] += 1; continue
            if (t.get("cdealDay") or "").strip(): stat["해제"] += 1; continue
            try:
                area = float(t.get("excluUseAr") or 0)
                amt = float((t.get("dealAmount") or "0").replace(",", "")) * 1e4
            except ValueError:
                stat["파싱실패"] += 1; continue
            dong = (t.get("umdNm") or "").split()[-1:] or [""]
            jb = t.get("jibun") or ""
            if area <= 0 or amt <= 0 or not jb: stat["파싱실패"] += 1; continue
            k = f"{dong[0]}|{jb}"
            by[k].append(amt / area); nm[k] = t.get("aptNm", ""); ar[k][round(area, 2)].append(amt / area)
        time.sleep(0.3)
    out = {}
    for k, us in by.items():
        us = mad_filter(us)
        # 평형은 2건 이상 거래된 면적만 싣는다(1건짜리는 신고 오기와 구분할 수 없다)
        if len(us) >= 3: out[k] = [round(statistics.median(us)), len(us), nm[k],
                                   # [㎡, 건수, 그 평형 ㎡단가 중위(만원) — 3건 미만이면 0: 필지 중위를 쓴다]
                                   sorted([a, len(v), round(statistics.median(v) / 1e4) if len(v) >= 3 else 0]
                                          for a, v in ar[k].items() if len(v) >= 2 and 12 <= a <= 300)]
    return out, stat

if "--index-only" not in sys.argv:
    single_instance(os.path.join(SC, ".pipeline.lock"))
    assert KEY, "MOLIT_API_KEY 없음"
    P(f"시군구 {len(CODES)} · 기수집 {len(done)}")
    quota, got = False, 0
    for code in CODES:
        # 평형(4번째 값)이 없는 옛 형식은 다시 받는다. 분양권 필지가 없던 시군구는 건너뛴다
        if code in done and all(len(v) > 3 and all(len(x) > 2 for x in v[3]) for v in done[code].values()): continue
        try:
            done[code], stat = collect(code)
        except Quota:
            quota = True; break
        except Exception as e:
            P(f"  !! {code} {type(e).__name__}: {str(e)[:80]}"); continue   # 기록 안 함 → 재실행 시 재시도
        got += 1
        if got % 10 == 0:
            dump_json(CKPT, done)
            P(f"  수집 {len(done)}/{len(CODES)}  {code} 분양권필지 {len(done[code])}  {dict(stat)}")
    dump_json(CKPT, done)
    P(f"수집 {len(done)}/{len(CODES)}" + ("  — 일일한도 소진, 내일 재실행하면 이어서 받는다" if quota else ""))

# ---------- B) 색인 ----------
ADMIN = ("시", "군", "구", "도")
def reg_key(addr):   # index.html regKey()·23·24번과 같은 규칙
    t = (addr or "").split(); out = t[:1]
    for w in t[1:]:
        if not w.endswith(ADMIN): break
        out.append(w)
    return " ".join(out)

def lot(addr):       # "동|지번"
    t = (addr or "").split()
    return f"{t[-2]}|{t[-1]}" if len(t) >= 3 else None

txt = io.open(os.path.join(_APP, "data.js"), encoding="utf-8").read()
data = json.loads(re.search(r"const COMPLEX_DATA = (\[.*\]);", txt, re.S).group(1))
bylot = collections.defaultdict(list)
for c in data:
    l = lot(c.get("addr"))
    if l: bylot[l].append(c)

rent_f = os.path.join(SC, "rent_complex.json")
rent = json.load(io.open(rent_f, encoding="utf-8")) if os.path.exists(rent_f) else {}
code2reg = {}
for code in done:
    lots = set(done[code]) | set(rent.get(code, ()))
    vote = collections.Counter(reg_key(c["addr"]) for l in lots for c in bylot.get(l, ()))
    if vote:
        top, n = vote.most_common(1)[0]
        if n >= 3 and n / sum(vote.values()) >= 0.6: code2reg[code] = top
P(f"코드→지역 매핑 {len(code2reg)}/{len(done)}")

norm = lambda s: re.sub(r"\(.*?\)|아파트|[\s\-·.,]", "", s or "").lower()
byname = collections.defaultdict(set)   # (지역, 동, 정규화 단지명) → 그 단지의 필지
for c in data:
    if lot(c.get("addr")):
        byname[(reg_key(c["addr"]), lot(c["addr"]).split("|")[0], norm(c.get("nm")))].add(lot(c["addr"]))

idx, pend = {}, []
for code, lots in done.items():
    rk = code2reg.get(code)
    if not rk: continue
    for l, v in lots.items():
        u, n, nm = v[:3]; av = v[3] if len(v) > 3 else []
        if any(reg_key(c["addr"]) == rk for c in bylot.get(l, ())):
            idx[f"{rk}|{l}"] = [round(u / 1e4), n, nm, av]  # 만원/㎡, 건수, 신고 단지명, 거래된 평형[[㎡,건수]]
        else:
            pend.append((rk, l, u, n, nm, av))
# 신축은 신고 지번(사업 전 대표지번)과 data.js 지번(준공 후)이 다르다. 추정으로 잇지 않는다 —
# 같은 지역·같은 동에 단지명이 완전히 일치하는 필지가 딱 1곳일 때만 연결하고, 지번 일치분을 덮지 않는다.
nolot = byname_n = 0
for rk, l, u, n, nm, av in pend:
    m = byname.get((rk, l.split("|")[0], norm(nm)), ())
    if len(norm(nm)) >= 4 and len(m) == 1 and f"{rk}|{next(iter(m))}" not in idx:
        idx[f"{rk}|{next(iter(m))}"] = [round(u / 1e4), n, nm, av]; byname_n += 1
    else:
        nolot += 1
P(f"단지명 일치로 연결 {byname_n}")

def presale(c):
    return idx.get(f"{reg_key(c.get('addr'))}|{lot(c.get('addr'))}")

# 백테스트: 같은 기간 분양권과 매매가 둘 다 있는 단지(입주 전후) — 분양권 단가가 매매단가를 얼마나 맞히나
bt = [(presale(c)[0] * 1e4, c["unit"]) for c in data
      if c.get("hasT") and c.get("unit") and not c.get("lh") and presale(c)]
apes = [abs(p - u) / u for p, u in bt]
bias = [(p - u) / u for p, u in bt]
mdape = round(statistics.median(apes) * 100, 2) if apes else None
cov = collections.Counter("hasT" if c.get("hasT") else "거래0건" for c in data if presale(c) and not c.get("lh"))
P(f"분양권 색인 필지 {len(idx)} (data.js에 대응 단지 없는 필지 {nolot}) · 적용 단지 {dict(cov)}")
P(f"백테스트(분양권·매매 동시 보유 {len(apes)}단지): MdAPE {mdape}% · 편향 중위 "
  f"{round(statistics.median(bias) * 100, 2) if bias else None}%")
if idx:
    us = sorted(v[0] for v in idx.values())
    P(f"분양권 ㎡단가(만원) min/med/max {us[0]} {statistics.median(us)} {us[-1]}")
    assert 100 < us[0] and us[-1] < 6000, "비정상 분양권 단가"

assert len(done) >= 0.95 * len(CODES), f"분양권 수집 {len(done)}/{len(CODES)} — 색인을 갱신하지 않음"
write_text(os.path.join(_APP, "presale_index.js"), (
    "// 25_presale_index.py 생성 — 수정 금지\nconst PRESALE_INDEX=" +
    json.dumps({"win": f"{YMS[0]}~{YMS[-1]}", "mdape": mdape, "nbt": len(apes),
                "bias": round(statistics.median(bias) * 100, 1) if bias else None,   # 분양권이 매매보다 낮으면 음수
                "src": "국토교통부 아파트 분양권전매 실거래가 자료 (분양권, 해제 제외)", "c": idx},
               ensure_ascii=False, separators=(",", ":")) + ";\n"))
P("presale_index.js 저장")
