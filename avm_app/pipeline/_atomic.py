# -*- coding: utf-8 -*-
"""22~25번 공용: 중간에 꺼져도 파일이 반쪽으로 남지 않는 쓰기 + 중복 실행 방지.

open(path, "w")는 여는 순간 파일을 비운다. 쓰는 도중 꺼지면(절전·종료) 몇 주치 조회
체크포인트나 data.js가 잘린 채 남아 다음 실행부터 전부 죽는다. 임시 파일에 다 쓴 뒤 바꿔치기한다.
"""
import io, json, os, sys, time

def write_text(path, text):
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        f.write(text); f.flush(); os.fsync(f.fileno())
    for _ in range(5):
        try:
            os.replace(tmp, path); return
        except PermissionError:   # 백신·앱이 잠깐 잡고 있을 때
            time.sleep(1)
    os.replace(tmp, path)

def dump_json(path, obj):
    write_text(path, json.dumps(obj, ensure_ascii=False))

_lock = None
def single_instance(lock_path):
    """같은 조회가 이미 돌고 있으면 조용히 끝낸다(예약 실행 중 배치파일을 또 더블클릭한 경우)."""
    global _lock
    import msvcrt
    _lock = open(lock_path, "a+")
    _lock.seek(0)
    try:
        msvcrt.locking(_lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        print("다른 자료갱신이 실행 중 — 이번 실행은 건너뜀"); sys.exit(0)

if __name__ == "__main__":   # 자체 점검
    import subprocess, tempfile
    d = tempfile.mkdtemp(); f = os.path.join(d, "a.json")
    dump_json(f, {"가": 1}); dump_json(f, {"가": 2})
    assert json.load(io.open(f, encoding="utf-8")) == {"가": 2} and not os.path.exists(f + ".tmp")
    single_instance(os.path.join(d, "l"))
    r = subprocess.run([sys.executable, "-c", "import _atomic,sys; _atomic.single_instance(sys.argv[1]); print('GOT')",
                        os.path.join(d, "l")], capture_output=True, text=True, encoding="utf-8", cwd=os.path.dirname(os.path.abspath(__file__)))
    assert "GOT" not in r.stdout and r.returncode == 0, r
    print("ok")
