"""Docente simulato per provare l'assistente: legge delle domande ad alta voce dalle casse.

Uso:
    python simula_docente.py                 # domande d'esempio (Computer Vision, FER-2013)
    python simula_docente.py domande.txt     # una battuta per riga, le righe con # ignorate

Per ogni battuta: la legge con una voce di Windows (di default la voce maschile italiana
"Cosimo"), poi aspetta che tu risponda a voce e prema Invio per passare alla successiva.
Funziona con l'assistente già avviato (finestra o --telefono): l'assistente sente la voce
dalle casse come se arrivasse da Zoom, e la tua dal microfono.

La sintesi vocale è locale (Windows), non manda il testo a nessun servizio.
"""
import json
import subprocess
import sys
import tempfile
import winsound
from pathlib import Path

VOCE = "Cosimo"   # altre voci: Elsa (italiano, femminile), David/Mark (inglese)

DOMANDE = [
    "Buongiorno. Allora, ho visto il report che mi ha mandato. Mi presenti brevemente il progetto.",
    "Bene. Il dataset è FER-2013. Perché ha usato la macro-F1 e non solo l'accuratezza?",
    "Vedo che ha fatto una baseline con HOG e SVM. Oggi in generale si usano le reti, "
    "però queste tecniche classiche le abbiamo viste a lezione e hanno ancora senso.",
    "Ecco, appunto: perché HOG va così peggio della rete?",
    "Passiamo alla rete. Perché una rete così piccola, la ResNet-Lite?",
    "E a cosa servono le connessioni residue, con così pochi strati?",
    "Lei ha usato il label smoothing. Il merito del modello B è del label smoothing o del sampling?",
    "Ho visto che ha provato anche MobileNetV2 preaddestrata su ImageNet. Perché va peggio?",
    "Mi parli un attimo della classe disgust.",
    "Ultima cosa: Grad-CAM. Lei pensa che dimostri che il modello guarda le zone giuste del volto?",
    "Va bene, grazie, abbiamo finito.",
]

SCRIPT_PS = r"""
param([string]$Lista, [string]$Voce)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Attendi($op, $tipo) {
    $t = $asTask.MakeGenericMethod($tipo).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; $t.Result
}
[Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType = WindowsRuntime] | Out-Null
$s = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
$v = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices | Where-Object { $_.DisplayName -like "*$Voce*" } | Select-Object -First 1
if (-not $v) { Write-Error "Voce '$Voce' non installata"; exit 2 }
$s.Voice = $v
foreach ($e in (Get-Content -Raw -Encoding UTF8 $Lista | ConvertFrom-Json)) {
    $flusso = Attendi ($s.SynthesizeTextToStreamAsync($e.testo)) ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
    $in = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($flusso)
    $out = [System.IO.File]::Create($e.file)
    $in.CopyTo($out); $out.Close(); $in.Close()
}
"""


def sintetizza(battute, cartella, voce=VOCE):
    """Crea un WAV per battuta con la sintesi vocale di Windows (OneCore, locale)."""
    voci = [{"testo": t, "file": str(cartella / f"battuta_{i:02d}.wav")}
            for i, t in enumerate(battute)]
    lista = cartella / "battute.json"
    lista.write_text(json.dumps(voci, ensure_ascii=False), encoding="utf-8")
    script = cartella / "sintesi.ps1"
    script.write_text(SCRIPT_PS, encoding="utf-8-sig")
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        str(script), "-Lista", str(lista), "-Voce", voce],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"Sintesi vocale fallita:\n{r.stderr.strip()}")
    return [v["file"] for v in voci]


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    battute = DOMANDE
    if len(sys.argv) > 1:
        righe = Path(sys.argv[1]).read_text(encoding="utf-8-sig").splitlines()
        battute = [r.strip() for r in righe if r.strip() and not r.lstrip().startswith("#")]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        print(f"Preparo {len(battute)} battute con la voce {VOCE}…", flush=True)
        file = sintetizza(battute, Path(tmp))
        print("Pronto. Assicurati che l'assistente sia in ascolto.\n")
        input("Premi Invio per iniziare l'interrogazione… ")
        for i, (testo, wav) in enumerate(zip(battute, file), 1):
            print(f"\n[{i}/{len(battute)}] Docente: {testo}", flush=True)
            winsound.PlaySound(wav, winsound.SND_FILENAME)
            if i < len(battute):
                input("   → Rispondi a voce, poi premi Invio per la prossima domanda… ")
    print("\nSimulazione finita. Chiudi l'assistente (Termina sul telefono) per il riassunto.")


if __name__ == "__main__":
    main()
