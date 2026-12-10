@echo off
REM Configura o ambiente (venv + dependencias + KB) e roda os testes offline e ao vivo.
REM Saida completa em run_tests.log
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set LOG=run_tests.log
echo ==== %date% %time% ==== > %LOG%
where py >nul 2>&1 && (set PY=py -3) || (set PY=python)
if not exist .venv\Scripts\python.exe (
  echo [setup] criando .venv >> %LOG%
  %PY% -m venv .venv >> %LOG% 2>&1
)
set VPY=.venv\Scripts\python.exe
%VPY% --version >> %LOG% 2>&1
echo [setup] pip install >> %LOG%
%VPY% -m pip install -q --disable-pip-version-check -r requirements.txt >> %LOG% 2>&1
echo [setup] pip exit=%errorlevel% >> %LOG%
echo [diag] llm >> %LOG%
%VPY% diag_llm.py >> %LOG% 2>&1
echo [kb] ingestao >> %LOG%
%VPY% -m kb.index --rebuild "Posso devolver item usado?" >> %LOG% 2>&1
%VPY% -m kb.index "Qual a previsao do tempo em Toquio amanha?" >> %LOG% 2>&1
echo [test] offline >> %LOG%
%VPY% -m pytest -q -p no:cacheprovider >> %LOG% 2>&1
echo [test] live >> %LOG%
set RUN_LIVE=1
%VPY% -m pytest -m live -v -s -p no:cacheprovider >> %LOG% 2>&1
echo [test] live exit=%errorlevel% >> %LOG%
echo [demo] >> %LOG%
%VPY% agent.py demo >> %LOG% 2>&1
echo ==== FIM ==== >> %LOG%
