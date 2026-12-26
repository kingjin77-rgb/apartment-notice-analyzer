@echo off
chcp 65001 >nul
REM JL AI appraisal app - daily data refresh. Exit code 1 when any step failed.
REM see pipeline\README.md. Keep comments ASCII: long Korean REM lines were split and run as commands.

cd /d "%~dp0pipeline"
set PYTHONIOENCODING=utf-8
set FAIL=0

echo ==== %date% %time%

echo [1/5] 건축물대장 평형 조회 (한도까지)
python -u 22_fix_areas_bldrgst.py --fetch-only || set FAIL=1

echo [2/5] 조회된 평형을 data.js에 반영
python -u 22_fix_areas_bldrgst.py --apply-only || set FAIL=1

echo [3/5] 부동산원 가격지수 갱신 (시점수정)
python -u 23_time_index.py || set FAIL=1

echo [4/5] 전세 실거래 수집 (한도까지) 및 색인
python -u 24_rent_index.py || set FAIL=1

echo [5/5] 분양권 전매 실거래 수집 및 색인
python -u 25_presale_index.py || set FAIL=1

echo.
if %FAIL%==1 echo 일부 단계가 실패했습니다 - 위 오류를 확인하세요.
if %FAIL%==0 echo 끝났습니다. 감정앱을 새로고침(Ctrl+F5)하면 반영됩니다.
pause
exit /b %FAIL%
