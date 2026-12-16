@echo off
chcp 65001 >nul
REM 법무법인제이엘 AI 감정평가 — 자료 갱신 (하루 한 번 실행)
REM 건축물대장 평형은 일일 한도(10,000건) 때문에 하루에 다 받지 못한다. 한도에 닿으면 스스로
REM 멈추고, 다음 날 다시 실행하면 이어서 받는다. 전세·분양권은 이미 받은 시군구를 건너뛴다.
REM Claude 없이 동작한다.

cd /d "%~dp0pipeline"
set PYTHONIOENCODING=utf-8

echo [1/5] 건축물대장 평형 조회 (한도까지)
python -u 22_fix_areas_bldrgst.py --fetch-only

echo [2/5] 조회된 평형을 data.js에 반영
python -u 22_fix_areas_bldrgst.py --apply-only

echo [3/5] 부동산원 가격지수 갱신 (시점수정)
python -u 23_time_index.py

echo [4/5] 전세 실거래 수집 (한도까지) 및 색인
python -u 24_rent_index.py

echo [5/5] 분양권 전매 실거래 수집 및 색인
python -u 25_presale_index.py

echo.
echo 끝났습니다. 감정앱을 새로고침(Ctrl+F5)하면 반영됩니다.
pause
