@echo off
rem Doppio clic: risposte sul telefono, nessuna finestra sul PC.
rem Compare solo un QR code da inquadrare, che si chiude quando il telefono si collega.
rem Per chiudere l'assistente usa il pulsante "Termina" sulla pagina del telefono.
cd /d "%~dp0"
start "" ".venv\Scripts\pythonw.exe" assistente.py --telefono %*
