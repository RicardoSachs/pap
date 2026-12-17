@echo off
rem Doble clic para REINICIAR el tablero: cierra el que este corriendo y lo
rem vuelve a abrir con el codigo que hay ahora en la carpeta.
rem
rem Hace falta despues de actualizar la carpeta (un zip nuevo, un git pull):
rem "Tablero SPP.bat" solo abre el navegador cuando el tablero ya responde,
rem asi que el servidor viejo sigue en memoria y las pantallas nuevas no
rem aparecen (o salen vacias) hasta cerrarlo.
rem
rem Cierra SOLO los procesos cuya linea de comando es el uvicorn del tablero
rem en este puerto, lleve o no otras opciones antes (--host): asi tambien
rem cierra el que abrio una version anterior. No se busca por titulo de
rem ventana: en Windows Terminal el titulo pertenece a la terminal entera, y
rem cerrarla se llevaria tambien las otras pestanas (el scheduler, por
rem ejemplo).

set "PUERTO=8000"
cd /d "%~dp0"

echo Cerrando el tablero que esta corriendo...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'cmd.exe' -or $_.Name -eq 'python.exe') -and $_.CommandLine -match 'uvicorn web\.api\.main:app .*--port %PUERTO%\b' } | ForEach-Object { taskkill /PID $_.ProcessId /T /F 2>$null | Out-Null }"

rem Esperar a que el puerto quede libre antes de levantar el nuevo.
set /a intentos=0
:esperar
curl -s -m 1 http://127.0.0.1:%PUERTO%/api/health | findstr "ok" >nul
if not %errorlevel%==0 goto abrir
set /a intentos+=1
if %intentos% geq 15 (
  echo.
  echo El tablero sigue respondiendo. Cierra a mano la ventana "Tablero SPP (API)"
  echo y vuelve a abrir este archivo.
  pause
  exit /b 1
)
timeout /t 1 /nobreak >nul
goto esperar

:abrir
call "Tablero SPP.bat"
