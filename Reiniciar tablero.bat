@echo off
rem Doble clic para REINICIAR el tablero: cierra el que este corriendo y lo
rem vuelve a abrir con el codigo que hay ahora en la carpeta.
rem
rem Hace falta despues de actualizar la carpeta (un zip nuevo, un git pull):
rem "Tablero SPP.bat" solo abre el navegador cuando el tablero ya responde,
rem asi que el servidor viejo sigue en memoria y las pantallas nuevas no
rem aparecen hasta cerrarlo.
rem
rem Cierra SOLO la ventana "Tablero SPP (API)" que abre "Tablero SPP.bat".
rem No toca el scheduler ni ninguna otra ventana.

cd /d "%~dp0"

echo Cerrando el tablero que esta corriendo...
taskkill /FI "WINDOWTITLE eq Tablero SPP (API)*" /T /F >nul 2>&1

rem Esperar a que el puerto quede libre antes de levantar el nuevo.
set /a intentos=0
:esperar
curl -s -m 1 http://127.0.0.1:8000/api/health | findstr "ok" >nul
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
