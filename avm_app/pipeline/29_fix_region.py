# -*- coding: utf-8 -*-
"""다른 시·군·구에 좌표가 찍힌 실거래 단지를 제자리로 옮긴다 (2026-12-30).

원인: 02번(경기 최초 수집)이 '경기도 {읍면동} {지번}'으로 지오코딩했다. 시군구가 빠져 있어, 같은 동이름·지번이
다른 시에도 있으면 카카오가 돌려준 첫 결과(엉뚱한 시)를 그대로 받았다.
  예) 용인 기흥구 중동 1101 신동백롯데캐슬에코2단지 → 부천 원미구 중동 1101 (그 자리의 실제 단지는 연화마을 쌍용)
      화성 동탄 청계동 단지들 → 의왕 청계동 · 시흥 은계(은행동) 단지들 → 성남 중원구 은행동
그 결과 지도 위치·주소·시점수정 지역·인근 단지의 비교사례가 모두 틀렸고, 제자리에는 같은 단지가 '거래 0건'으로 따로 떠 있었다.

판정: 27번이 받아 둔 최근 12개월 실거래는 시군구코드별 파일이다. 단지명·동·지번이 같은 거래가
      이 기록의 주소 지역 코드에는 없고 다른 지역 코드에만 있으면 그 지역이 진짜다.
조치: ① '{진짜 지역} {읍면동} {지번}'으로 카카오 주소검색 → 주소·좌표 교체(돌아온 주소의 지역이 맞을 때만)
      ② 옮긴 단지를 사례로 쓰던/쓰게 될 거래 0건 단지의 비준(comps)을 15번과 같은 계산으로 다시 낸다
         (15번을 임시 사본에 돌려 해당 단지의 비준 필드만 가져온다 — 다른 필드는 건드리지 않는다).
그 뒤 27·24·25번 --index-only로 색인을 다시 만든다(지역키가 바뀌므로).

사용법: python 29_fix_region.py [--dry]     (다시 돌려도 안전 — 옮길 것이 없으면 아무것도 바꾸지 않는다)
"""
import sys, io as _io
if hasattr(sys.stdout, "buffer"):
    sys.stdout = _io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = _io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
import os, io, re, json, glob, time, shutil, tempfile, subprocess, collections
import requests
from dotenv import load_dotenv
from _atomic import write_text

_HERE = os.path.dirname(os.path.abspath(__file__))
_APP = os.path.dirname(_HERE)
_REPO = os.path.dirname(_APP)
for _p in (os.path.join(_REPO, "apartment_notice_analyzer", ".env"),
           os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(_REPO))), "apartment_notice_analyzer", ".env")):
    if os.path.exists(_p):
        load_dotenv(_p); break
KAKAO = os.getenv("KAKAO_REST_API_KEY")
SC = os.path.join(_HERE, "data")
DATA_JS = os.path.join(_APP, "data.js")
DRY = "--dry" in sys.argv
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
norm = lambda s: re.sub(r"\(.*?\)|아파트|[\s\-·.,]", "", s or "").lower()

txt = io.open(DATA_JS, encoding="utf-8").read()
m = re.search(r"(const COMPLEX_DATA = )(\[.*\])(;)", txt, re.S)
data = json.loads(m.group(2))
bylot = collections.defaultdict(list)
for c in data:
    l = lot(c.get("addr"))
    if l: bylot[l].append(c)

# 최근 12개월 실거래: (동, 지번, 단지명) → 시군구코드
grp, lots_by_code = collections.defaultdict(set), collections.defaultdict(set)
for f in glob.glob(os.path.join(SC, "trades_recent", "*.json")):
    code = os.path.basename(f)[:5]
    for v in json.load(io.open(f, encoding="utf-8")).values():
        for r in v["rows"]:
            if not r[0]: continue
            dg = r[0].split()[-1]
            grp[(dg, r[1], norm(r[2]))].add(code); lots_by_code[code].add(f"{dg}|{r[1]}")
assert grp, "trades_recent가 비어 있다 — 27번을 먼저 돌린다"
code2reg = {}      # 27번과 같은 다수결
for code, lots in lots_by_code.items():
    vote = collections.Counter(reg_key(c["addr"]) for l in lots for c in bylot.get(l, ()))
    if vote:
        top, n = vote.most_common(1)[0]
        if n >= 3 and n / sum(vote.values()) >= 0.6: code2reg[code] = top

mis = []
for c in data:
    l = lot(c.get("addr"))
    if not c.get("hasT") or not l: continue
    dg, jb = l.split("|")
    regs = {code2reg.get(k) for k in grp.get((dg, jb, norm(c["nm"])), ())} - {None}
    if len(regs) == 1 and reg_key(c["addr"]) not in regs: mis.append((c, regs.pop()))
P(f"실거래 단지 {sum(1 for c in data if c.get('hasT'))}곳 중 다른 지역에 찍힌 것 {len(mis)}곳")
if not mis: sys.exit(0)
if DRY:
    for c, reg in mis: P(f"  {c['nm']}: {c['addr']} → {reg}")
    sys.exit(0)
assert KAKAO, "KAKAO_REST_API_KEY 없음"

def geocode(q):
    for _ in range(3):
        try:
            r = requests.get("https://dapi.kakao.com/v2/local/search/address.json",
                             headers={"Authorization": f"KakaoAK {KAKAO}"}, params={"query": q}, timeout=10)
            if r.status_code == 200: return r.json().get("documents") or []
        except requests.RequestException:
            pass
        time.sleep(1)
    return None

log, moved, stat = [], [], collections.Counter()
for c, reg in mis:
    umd = c.get("umd") or c["addr"].split()[-2]
    jb = c.get("jibun") or c["addr"].split()[-1]
    docs = geocode(f"{reg} {umd} {jb}")
    time.sleep(0.08)
    if docs is None: stat["조회 실패"] += 1; continue
    d = next((x for x in docs if reg_key(x.get("address_name")) == reg and lot(x.get("address_name")) == lot(c["addr"])), None)
    if not d: stat["그 지역에서 주소를 찾지 못함"] += 1; continue
    old = {"addr": c["addr"], "lat": c["lat"], "lng": c["lng"]}
    c["addr"], c["lat"], c["lng"] = d["address_name"], round(float(d["y"]), 6), round(float(d["x"]), 6)
    c["road"] = (d.get("road_address") or {}).get("address_name") or ""
    log.append({"nm": c["nm"], "from": old["addr"], "to": c["addr"]}); moved.append(c); stat["옮김"] += 1
P("결과:", dict(stat))
if not moved: sys.exit(0)

# ② 비준 재구축 — 15번을 임시 사본에 돌린다(15번은 data.js를 통째로 다시 쓰므로 원본에 직접 돌리지 않는다)
def dumps(rows): return json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
tmp = tempfile.mkdtemp(prefix="avm29_")
try:
    tp = os.path.join(tmp, "avm_app", "pipeline"); os.makedirs(os.path.join(tp, "data"))
    shutil.copy(os.path.join(_HERE, "15_apply_kapt_basis.py"), tp)
    shutil.copy(os.path.join(SC, "kapt_basis.json"), os.path.join(tp, "data"))
    def run15(rows):
        io.open(os.path.join(tmp, "avm_app", "data.js"), "w", encoding="utf-8").write(txt[:m.start()] + m.group(1) + dumps(rows) + m.group(3) + txt[m.end():])
        r = subprocess.run([sys.executable, os.path.join(tp, "15_apply_kapt_basis.py")], capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert r.returncode == 0, r.stderr[-2000:]
        t2 = io.open(os.path.join(tmp, "avm_app", "data.js"), encoding="utf-8").read()
        return json.loads(re.search(r"const COMPLEX_DATA = (\[.*\]);", t2, re.S).group(1))
    # 옮기기 전 자료로도 한 번 돌려, 두 결과가 다른 단지(= 옮긴 단지의 영향을 받는 단지)만 고친다
    before = json.loads(m.group(2))
    base, new = run15(before), run15(data)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
assert len(base) == len(new) == len(data)
F = ("comps", "unit", "fadj", "ageCoef", "ageSrc", "ageApplied", "ageAdj")
pick = lambda c: {k: c.get(k) for k in F}
n_re = n_drift = 0
for cur, b0, b1, c in zip(before, base, new, data):
    if c.get("hasT") or pick(b0) == pick(b1): continue      # 옮긴 단지의 영향을 받지 않음
    # 15번을 마지막으로 돌린 뒤 평형이 대장 실측으로 바뀐 단지는 옮기기 전 계산(b0)도 현재 값과 다르다.
    # 그래도 고친다 — 그대로 두면 수십 km 떨어진 단지가 사례로 남는다.
    n_drift += (cur.get("comps"), cur.get("unit")) != (b0.get("comps"), b0.get("unit"))
    for k in F:
        if b1.get(k) is not None: c[k] = b1[k]
    for a in c.get("areas") or []: a["u"] = c["unit"]
    n_re += 1
P(f"비준 재구축 {n_re}곳 (그중 평형 실측 반영 등으로 종전 계산과도 달랐던 곳 {n_drift})")

write_text(DATA_JS, txt[:m.start()] + m.group(1) + dumps(data) + m.group(3) + txt[m.end():])
lf = os.path.join(SC, "fix_region_log.json")
prev = json.load(io.open(lf, encoding="utf-8")) if os.path.exists(lf) else []
write_text(lf, json.dumps(prev + log, ensure_ascii=False, indent=0))
P(f"data.js 저장 — 옮긴 단지 {len(moved)}곳. 이어서 27·24·25번을 --index-only로 돌린다")
