@echo off
chcp 65001 >nul
REM 법무법인제이엘 AI 감정평가 — 자료 갱신 (하루 한 번 실행)
REM 공공데이터 일일 호출 한도 때문에 하루에 다 받지 못하는 자료를 이어받는다.
REM 한도에 걸리면 각 단계가 스스로 멈추고, 다음 날 다시 실행하면 이어서 받는다.
REM Claude 없이 동작한다.

cd /d "%~dp0pipeline"
set PYTHONIOENCODING=utf-8

echo [1/4] 건축물대장 평형 조회 (한도까지)
python -u 22_fix_areas_bldrgst.py --fetch-only

echo [2/4] 조회된 평형을 data.js에 반영
python -u 22_fix_areas_bldrgst.py --apply-only

echo [3/4] 부동산원 가격지수 갱신 (시점수정)
python -u 23_time_index.py

echo [4/4] 전세 실거래 수집 (한도까지) 및 색인
python -u 24_rent_index.py

echo.
echo 끝났습니다. 감정앱을 새로고침(Ctrl+F5)하면 반영됩니다.
pause
