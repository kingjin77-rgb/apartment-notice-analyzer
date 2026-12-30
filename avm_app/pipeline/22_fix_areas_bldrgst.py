# -*- coding: utf-8 -*-
"""거래0건 단지의 전용면적을 건축물대장으로 실측 교체 — 배치판.

index.html의 클릭 시점 실측(liveAppraise)과 **같은 로직**이다. 화면에서 하나씩
누르는 것과 배치로 미리 채워두는 것이 서로 다른 답을 내면 안 되므로 규칙을 맞춘다.

21번(V-World)을 대체한다. V-World를 쓰던 이유는 README에 "건축HUB는 대형단지에서
12건만 반환된다(필지분할 추정)"고 적혀 있었기 때문인데, 실제로는 numOfRows를 크게
줘도 1페이지만 오는 **페이징 문제**였다. pageNo를 돌리면 totalCount 3,519건·
8,046건이 전부 정상 반환된다. 건축HUB가 더 나은 이유:
  - 브라우저에서 CORS가 열려 있어 클릭 시점 조회와 동일 코드를 쓸 수 있다
    (V-World는 CORS 차단이라 배치로만 가능하다)
  - mainPurpsCdNm으로 주거용만 정확히 거를 수 있다

핵심 두 가지:
1) 용도 필터 — 같은 지번에 아파트·오피스텔·근린생활시설이 섞인 주상복합이 많다.
   경희궁의아침4단지는 전유 425건 중 아파트가 120건뿐이고 나머지가 오피스텔 238·
   근생 37·사무소 14였다. 안 거르면 상가 12.7㎡가 아파트 평형이 된다.
2) K-APT 교차검증 — 대장 주거 전유 세대수를 K-APT 총세대수와 대조한다. 두 출처가
   독립인데 일치하면 이 지번이 대상 단지가 맞다는 강한 근거고, 50% 넘게 어긋나면
   다른 동을 잡았거나 단지가 여러 지번에 걸쳐 있다는 뜻이라 채택하지 않는다.

사용법: python 22_fix_areas_bldrgst.py   (중단되면 그냥 다시 실행 — 체크포인트 재개)
"""
import sys, io as _io
if hasattr(sys.stdout, "buffer"):
    sys.stdout = _io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = _io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
import os
_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(os.path.dirname(_HERE))
import io, json, re, time, threading, collections
from concurrent.futures import ThreadPoolExecutor
import requests
from dotenv import dotenv_values
from _atomic import dump_json, write_text, single_instance

# 예약 실행이 1시간 넘게 걸린다. 그 사이 PC가 절전으로 들어가면 조회가 끊기므로 실행 동안만 깨워 둔다.
if os.name == "nt":
    import ctypes
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED

SC =os.path.join(_HERE, "data")
DATA_JS = os.path.join(_REPO, "avm_app", "data.js")
CKPT = os.path.join(SC, "areas_bldrgst.json")
LOG = io.open(os.path.join(SC, "fix_areas_bldrgst_log.txt"), "a", encoding="utf-8")
_lk = threading.Lock()
def P(*a):
    with _lk:
        print(*a, file=LOG); LOG.flush(); print(*a)

_ENV = [os.path.join(_REPO, "apartment_notice_analyzer", ".env"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(_REPO))),
                     "apartment_notice_analyzer", ".env")]
V = {}
for _p in _ENV:
    if os.path.exists(_p):
        V = dotenv_values(_p)
        if V.get("BLDRGST_API_KEY") or V.get("MOLIT_API_KEY"): break
BKEY = V.get("BLDRGST_API_KEY") or V.get("MOLIT_API_KEY")
KAKAO = V.get("KAKAO_REST_API_KEY")
if not BKEY or not KAKAO:
    P("키 없음 — 중단"); sys.exit(1)

HUB = "https://apis.data.go.kr/1613000/BldRgstHubService/getBrExposPubuseAreaInfo"
_RATE_LK = threading.Lock()
_last_call = [0.0]
MIN_GAP = 0.45   # 실측 안전값(0.5s는 8/8 성공, 1.0s 간격도 앞선 부하가 안 식으면 실패)
MAXP = 400            # 쪽당 100행 → 4만 행. 예전 90쪽 상한은 1,000세대급 대단지 172곳(임대 134곳)을 통째로 버렸다
RESERVE = 1500        # 앱의 클릭 조회가 같은 키·같은 일일한도를 쓴다. 배치가 다 쓰면 그날 앱 조회가 전부 막힌다
HOLD = [False]        # 오늘 남은 한도로는 다음 단지를 끝까지 못 받는다 → 배치 종료
QUOTA_LEFT = [None]   # 응답 헤더 X-RateLimit-Remaining(일일 10,000건 중 잔여). 0이면 진짜 한도 소진
def rate_limited_get(url, params, timeout):
    # 12.16 실측: 실패의 대부분은 한도가 아니라 서버 일시오류(503 SERVICETIMEOUT_ERROR, 본문이
    # {"OpenAPI_ServiceResponse":…}라 KeyError('response')로 보였다)였다. 재시도 없이 실패 처리해
    # 280단지 중 212단지를 헛보냈다. 일시오류는 쉬었다 재시도하고, 한도는 헤더로 판정한다.
    for attempt in range(5):
        with _RATE_LK:
            wait = MIN_GAP - (time.time() - _last_call[0])
            if wait > 0:
                time.sleep(wait)
            _last_call[0] = time.time()
        try:
            r = requests.get(url, params=params, timeout=timeout)
        except requests.RequestException:
            time.sleep(2.0 * (attempt + 1)); continue
        left = r.headers.get("X-RateLimit-Remaining", "")
        if left.isdigit(): QUOTA_LEFT[0] = int(left)
        if '"response"' in r.text[:200]:
            return r
        if QUOTA_LEFT[0] == 0: break
        time.sleep(1.5 * (attempt + 1))   # 초당한도·서버 일시오류 — 점점 길게 쉬고 재시도
    raise RuntimeError("일일한도 소진" if QUOTA_LEFT[0] == 0 else "서버 오류 재시도 초과")
HOUSING = re.compile(r"^(아파트|공동주택|연립주택|다세대주택|도시형생활주택)")
JIBUN = re.compile(r"(\d+)(?:-(\d+))?\s*$")

# kaptCode -> bjdCode. 카카오 지오코딩을 단지마다 한 번 더 때릴 필요가 없다.
bjd = {}
kf = os.path.join(SC, "kapt_full_list.json")
if os.path.exists(kf):
    for v in json.load(io.open(kf, encoding="utf-8")).values():
        for it in v["items"]:
            if it.get("kaptCode") and it.get("bjdCode"):
                bjd[it["kaptCode"]] = str(it["bjdCode"])
P(f"K-APT bjdCode 매핑 {len(bjd)}건")

txt = io.open(DATA_JS, encoding="utf-8").read()
m = re.search(r"(const COMPLEX_DATA = )(\[.*\])(;)", txt, re.S)
data = json.loads(m.group(2))
def _lot(c):    # index.html lotKey()와 같은 규칙: 시군구|동|지번
    t = (c.get("addr") or "").split()
    if len(t) < 3: return None
    out = t[:1]
    for w in t[1:]:
        if not w.endswith(("시", "군", "구", "도")): break
        out.append(w)
    return f"{' '.join(out)}|{t[-2]}|{t[-1]}"
def _rent(c):   # index.html ctype(c)==="rent"
    st = c.get("saleType") or ""
    return not c.get("future") and (st == "임대" or (not st and bool(c.get("lh"))))
# 같은 지번에 실거래 기록이 있는 거래0건 기록은 이름만 다른 같은 단지다. 앱이 실거래 기록에 합치므로
# (index.html C 생성부) 평형을 받아도 쓰이지 않는다 — 한도만 쓴다. 임대 구분 기록은 앱이 남기므로 받는다.
TRADED = {_lot(c) for c in data if c.get("hasT")} - {None}
targets = [c for c in data if not c.get("hasT") and c.get("addr")
           and c.get("areaSrc") not in ("vworld", "bldrgst", "bldrgst_live")]
_n = len(targets)
targets = [c for c in targets if _rent(c) or _lot(c) not in TRADED]
print(f"실거래 기록과 같은 지번이라 건너뜀 {_n - len(targets)}건")
# 소단지부터 받는다. 대장은 세대당 여러 행이라 대단지 1곳이 80회 이상 호출을 쓴다(월계주공1단지 81회).
# 일일 10,000건 한도에서 순서만 바꿔도 하루에 실측되는 단지 수가 몇 배로 는다. 대단지는 앱에서
# 단지를 열 때 실시간 조회(runLiveAppraise)가 따로 받는다.
targets.sort(key=lambda c: c.get("units") or 10**6)
P(f"대상(거래0건·미보정) {len(targets)}건")
# --fetch-only: 조회만 하고 data.js는 안 건드린다(며칠 걸리는 조회를 세션과 분리해 돌릴 때).
# --apply-only: 조회 없이 체크포인트 성공분만 data.js에 반영. 세션이 끊길 때마다 조회 성공분이
#               반영되지 못하고 쌓이기만 해서(929건 성공, 반영 174건) 둘을 분리했다.
APPLY_ONLY, FETCH_ONLY = "--apply-only" in sys.argv, "--fetch-only" in sys.argv
if APPLY_ONLY: targets = []
else: single_instance(os.path.join(SC, ".pipeline.lock"))

done = {}
if os.path.exists(CKPT):
    done = json.load(io.open(CKPT, encoding="utf-8"))
    P(f"체크포인트 {len(done)}건 — 이어서 진행")

KEY = lambda c: f"{c.get('nm','')}|{c.get('umd','')}|{c.get('addr','')}"

# 예전 90쪽 상한에 걸려 제외(False)됐던 대단지를 한 번만 되살린다. 근거는 조회 로그의 "80p 진행중" 단지명.
if not APPLY_ONLY and not done.get("__requeue90__"):
    _big = set(re.findall(r"\.\.\.(.+?) 페이지네이션 80p", io.open(LOG.name, encoding="utf-8", errors="replace").read()))
    _n = 0
    for c in targets:
        if c["nm"] in _big and done.get(KEY(c)) is False:
            done[KEY(c)] = None; _n += 1
    done["__requeue90__"] = 1
    P(f"90쪽 상한으로 제외됐던 대단지 {_n}건을 재조회 대상으로 되돌림")

def kakao_bcode(addr):
    try:
        r = requests.get("https://dapi.kakao.com/v2/local/search/address.json",
                         headers={"Authorization": f"KakaoAK {KAKAO}"},
                         params={"query": addr}, timeout=10)
        docs = r.json().get("documents") or []
        if docs and docs[0].get("address"):
            return docs[0]["address"].get("b_code")
    except Exception:
        pass
    return None

def cluster(vals, tol=0.6):
    vals = sorted(vals); cl = []
    for v in vals:
        if cl and v - cl[-1][-1] <= tol: cl[-1].append(v)
        else: cl.append([v])
    return sorted([{"a": round(sum(g)/len(g), 2), "n": len(g)} for g in cl],
                  key=lambda x: -x["n"])

stat = collections.Counter()
errs = collections.Counter()

STREAK = [0]   # 연속 한도오류 수. 일일한도 소진 뒤엔 남은 수천 건을 헛돌며 실패 처리하므로 멈춘다(11.09 실행: 5,000건 낭비)
def work(c):
    k = KEY(c)
    if STREAK[0] >= 30 or QUOTA_LEFT[0] == 0 or HOLD[0]:
        return
    if done.get(k) is not None:
        # None = 일시 실패(API·한도) → 재시도. False = 대장을 받아봤지만 쓸 실측이 없음(확정) → 스킵.
        # 확정 실패까지 None이면 매일 처음부터 다시 조회해 한도를 헛쓴다.
        # 성공(None이 아닌 값)만 캐시로 스킵한다. 실패는 done[k]=None으로 기록되는데,
        # 이걸 "처리 완료"로 오판해 재시도를 막으면 안 된다 — 실제로 첫 실행에서
        # API 순간부하로 11,591건이 KeyError('response')로 실패했는데, 원인이 풀린
        # 뒤 재실행해도 이 로직 때문에 전부 조용히 스킵될 뻔했다.
        stat["캐시"] += 1; return
    bc = bjd.get(c.get("kaptCode") or "") or kakao_bcode(c["addr"])
    if not bc or len(str(bc)) != 10:
        with _lk: done[k]=None; stat["실패_법정동코드"]+=1
        return
    mm = JIBUN.search(c["addr"].strip())
    if not mm:
        with _lk: done[k]=None; stat["실패_지번파싱"]+=1
        return
    bun, ji = mm.group(1).zfill(4), (mm.group(2) or "0").zfill(4)
    bc = str(bc)
    rows, total = [], None
    try:
        for page in range(1, MAXP + 1):
            if page % 20 == 0:
                P(f"    ...{c['nm']} 페이지네이션 {page}p 진행중 (누적 {len(rows)}건)")
            r = rate_limited_get(HUB, {"serviceKey": BKEY, "sigunguCd": bc[:5],
                "bjdongCd": bc[5:], "bun": bun, "ji": ji, "numOfRows": "100",
                "pageNo": str(page), "_type": "json"}, 40)
            body = r.json()["response"]["body"]
            if total is None:
                total = int(body.get("totalCount") or 0)
                if not total: break
                if total > MAXP * 100:   # 첫 쪽의 totalCount로 판정 — 예전엔 90쪽을 다 받고서야 버렸다
                    with _lk: done[k]=False; stat["대장4만행초과"]+=1
                    return
                if QUOTA_LEFT[0] is not None and QUOTA_LEFT[0] - total / 100 < RESERVE:
                    HOLD[0] = True       # 미처리로 남긴다(done 기록 없음) — 내일 한도가 차면 처음부터 받는다
                    return
            it = (body.get("items") or {}).get("item") or []
            if isinstance(it, dict): it = [it]
            if not it: break
            rows += it
            if len(rows) >= total: break
        if total and len(rows) < total:   # 중간 쪽이 비어 일부만 받음 — 성공으로 저장하면 평형이 빠진 채 반영된다
            raise IOError("대장 일부만 수신")
    except Exception as e:
        with _lk:
            done[k] = None
            stat["실패_API"] += 1
            errs[type(e).__name__ + ": " + str(e)[:80]] += 1
            STREAK[0] = STREAK[0] + 1 if isinstance(e, RuntimeError) else 0
            if STREAK[0] == 30:
                P("  !! 한도오류 30연속 — 일일한도 소진으로 판단, 조회 중단 후 성공분만 반영")
        return
    STREAK[0] = 0
    if not rows:
        with _lk: done[k]=False; stat["대장자료없음"]+=1
        return

    expos = [x for x in rows if "전유" in str(x.get("exposPubuseGbCdNm") or "")]
    mix = collections.Counter(str(x.get("mainPurpsCdNm") or "(미상)").strip() for x in expos)
    housing = [x for x in expos if HOUSING.match(str(x.get("mainPurpsCdNm") or "").strip())]
    areas = [float(x["area"]) for x in housing if x.get("area") and float(x["area"]) > 0]
    if len(areas) < 5:
        with _lk: done[k]=False; stat["주거전유부족"]+=1
        return

    if c.get("units"):
        diff = abs(len(areas) - c["units"]) / c["units"]
        if diff > 0.5:
            with _lk: done[k]=False; stat["K-APT세대수불일치"]+=1
            return
        stat["검증일치" if diff <= 0.05 else "검증경고"] += 1

    with _lk:
        done[k] = {"areas": cluster(areas)[:6], "n": len(areas),
                   "mix": dict(mix.most_common(6))}
        stat["성공"] += 1

with ThreadPoolExecutor(max_workers=1) as ex:   # 레이트리미터가 직렬화하므로 1개로 충분   # 6이면 건축HUB가 자주 끊긴다
    for i, _ in enumerate(ex.map(work, targets)):
        if (i + 1) % 20 == 0:   # 200이면 대단지 구간에서 저장 간격이 몇 시간이라 중단 시 손실이 크다
            with _lk:
                snap = dict(done)
            dump_json(CKPT, snap)
            P(f"  진행 {i+1}/{len(targets)}  오늘 잔여한도 {QUOTA_LEFT[0]}  {dict(stat)}")
            if QUOTA_LEFT[0] == 0 or HOLD[0]:
                P("  !! 일일한도(10,000건) 소진 — 내일 다시 실행하면 이어서 받는다" if QUOTA_LEFT[0] == 0 else
                  f"  !! 앱 조회용 {RESERVE}건을 남기고 멈춤(잔여 {QUOTA_LEFT[0]}) — 내일 다시 실행하면 이어서 받는다"); break
            if errs:
                P(f"     오류 상위: {dict(collections.Counter(errs).most_common(3))}")

if not APPLY_ONLY:   # 반영 전용 실행이 동시에 도는 조회 프로세스의 더 새 체크포인트를 덮어쓰지 않게
    dump_json(CKPT, done)
P(f"\n조회 완료: {dict(stat)}")
if FETCH_ONLY:
    print("DONE fetch-only", dict(stat)); sys.exit(0)

applied = 0
for c in data:
    if c.get("hasT"): continue
    r = done.get(KEY(c))
    if not r:
        # 예전 형식으로 반영된 단지도 같은 면적 한계로 정리(남수원현대 1.99㎡ 등)
        c["areas"] = [a for a in c.get("areas") or [] if 12 <= a["a"] <= 300] or c.get("areas")
        continue
    # 대장 잡음 제거: 창고·지분조각(0.05~7㎡)과 관리동·상가 오분류(738㎡, 1,573㎡)가 전유 1건씩 섞여 있다.
    # 12~300㎡이면서 전체의 0.5% 이상(최소 2세대)인 평형만 채택. 천호금호 27.61㎡×232세대 같은 소형은 유지.
    ok = [a for a in r["areas"] if 12 <= a["a"] <= 300 and a["n"] >= max(2, 0.005 * r["n"])]
    if not ok: continue
    c["areas"] = [{"a": a["a"], "n": 0, "u": c.get("unit", 0)} for a in ok]
    c["areaSrc"] = "bldrgst"
    c["areaN"] = r["n"]
    c["areaOk"] = 1
    applied += 1
P(f"data.js 반영 {applied}건")

nj = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
if nj == m.group(2):
    P("data.js 변경 없음 — 다시 쓰지 않음")
else:
    write_text(DATA_JS, txt[:m.start()] + m.group(1) + nj + m.group(3) + txt[m.end():])
    P(f"저장 완료 {len(nj)/1048576:.2f}MB")
print("DONE", applied, dict(stat))
