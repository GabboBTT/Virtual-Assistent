"""Modalità telefono: le risposte compaiono su una pagina web aperta dal telefono.

Sul PC non resta nessuna finestra: all'avvio compare solo un QR code da inquadrare,
che si chiude da solo appena il telefono si collega. Il server ascolta sulla rete
locale (stessa Wi-Fi del telefono) e l'indirizzo contiene un codice casuale, così
chi è sulla stessa rete non può aprire la pagina senza averlo.

TelefonoUI ha la stessa interfaccia della finestra (post(kind, text)), quindi App
non sa se sta parlando con la finestra o con il telefono.
"""

import asyncio
import ipaddress
import json
import os
import secrets
import socket
import subprocess
import threading
import tkinter as tk
from http import HTTPStatus

PORTA_PREDEFINITA = 8765


# ---------------------------------------------------------------------------
# Indirizzo sulla rete locale
# ---------------------------------------------------------------------------

def _interfacce_windows():
    """[(ip, nome_interfaccia)] via PowerShell; lista vuota se non disponibile."""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-NetIPAddress -AddressFamily IPv4 | Select-Object IPAddress,InterfaceAlias "
             "| ConvertTo-Json"],
            capture_output=True, text=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        dati = json.loads(out.stdout or "[]")
        dati = dati if isinstance(dati, list) else [dati]
        return [(d["IPAddress"], d.get("InterfaceAlias") or "") for d in dati]
    except Exception:
        return []


def indirizzi_rete_locale():
    """IP privati del PC, il più probabile (Wi-Fi/Ethernet di casa) per primo.
    Esclude VPN (es. 100.x), WSL/Hyper-V (vEthernet) e indirizzi automatici 169.254.x."""
    if os.environ.get("TELEFONO_IP"):
        return [os.environ["TELEFONO_IP"]]
    candidati = _interfacce_windows()
    if not candidati:
        nomi = {a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
        candidati = [(ip, "") for ip in nomi]

    def punteggio(c):
        ip, nome = c
        n = nome.lower()
        p = 0
        if "wi-fi" in n or "wlan" in n or "wireless" in n:
            p -= 30
        elif n.startswith("ethernet"):
            p -= 20
        if "vethernet" in n or "vpn" in n or "wsl" in n or "virtual" in n:
            p += 50
        if ip.startswith("192.168."):
            p -= 3
        elif ip.startswith("10."):
            p -= 2
        return p

    validi = []
    for ip, nome in candidati:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if a.is_private and not a.is_loopback and not a.is_link_local \
                and a not in ipaddress.ip_network("100.64.0.0/10"):
            validi.append((ip, nome))
    return [ip for ip, _ in sorted(validi, key=punteggio)]


# ---------------------------------------------------------------------------
# Server e stato della pagina
# ---------------------------------------------------------------------------

class TelefonoUI:
    def __init__(self, on_termina=None, on_riavvia_audio=None, porta=None):
        self.on_termina = on_termina              # coroutine function
        self.on_riavvia_audio = on_riavvia_audio
        self.porta = int(porta or os.environ.get("TELEFONO_PORTA") or PORTA_PREDEFINITA)
        self.codice = secrets.token_urlsafe(6)
        self.indirizzi = indirizzi_rete_locale()
        self.connesso = threading.Event()         # il telefono si è collegato almeno una volta
        self.fine = threading.Event()             # sessione terminata: il processo può uscire
        self.loop = None
        self.client = set()
        self.stato = {"status": "Avvio…", "domanda": "", "anteprima": False,
                      "risposta": "", "errori": []}

    @property
    def url(self):
        ip = self.indirizzi[0] if self.indirizzi else "127.0.0.1"
        return f"http://{ip}:{self.porta}/{self.codice}"

    # --- stessa interfaccia della finestra ---------------------------------
    def post(self, kind, text=""):
        if self.loop is None:
            self._applica(kind, text)
        else:
            self.loop.call_soon_threadsafe(self._applica, kind, text)

    def _applica(self, kind, text):
        s = self.stato
        if kind == "status":
            s["status"] = text
        elif kind == "anteprima":
            s["domanda"], s["anteprima"] = text, True
        elif kind == "domanda":
            s["domanda"], s["anteprima"] = text, False
        elif kind == "nuova_risposta":
            s["risposta"], s["errori"] = "", []
        elif kind == "token":
            s["risposta"] += text
        elif kind == "errore":
            s["errori"].append(text)
        self._invia({"tipo": kind, "testo": text})

    def _invia(self, messaggio):
        if self.client:
            from websockets.asyncio.server import broadcast
            broadcast(self.client, json.dumps(messaggio))

    # --- server -------------------------------------------------------------
    async def avvia_server(self):
        from websockets.asyncio.server import serve
        self.loop = asyncio.get_running_loop()
        for tentativo in range(10):
            try:
                self.server = await serve(self._gestisci, "0.0.0.0", self.porta,
                                          process_request=self._richiesta_http,
                                          ping_interval=20, ping_timeout=20)
                break
            except OSError:
                self.porta += 1          # porta occupata: provo la successiva
        else:
            raise OSError("nessuna porta libera per il server del telefono")
        print(f"[telefono] pagina: {self.url}", flush=True)
        if len(self.indirizzi) > 1:
            altri = ", ".join(f"http://{ip}:{self.porta}/{self.codice}" for ip in self.indirizzi[1:])
            print(f"[telefono] se non si apre, prova: {altri}", flush=True)

    def _richiesta_http(self, connection, request):
        percorso = request.path.split("?")[0].rstrip("/")
        if percorso == f"/{self.codice}/ws":
            return None                                  # handshake WebSocket
        if percorso == f"/{self.codice}":
            r = connection.respond(HTTPStatus.OK, PAGINA)
            del r.headers["Content-Type"]
            r.headers["Content-Type"] = "text/html; charset=utf-8"
            r.headers["Cache-Control"] = "no-store"
            return r
        return connection.respond(HTTPStatus.NOT_FOUND, "Not found\n")

    async def _gestisci(self, ws):
        self.client.add(ws)
        self.connesso.set()
        try:
            await ws.send(json.dumps({"tipo": "stato", "stato": self.stato}))
            async for msg in ws:
                try:
                    azione = json.loads(msg).get("azione")
                except (json.JSONDecodeError, AttributeError):
                    continue
                if azione == "riavvia_audio" and self.on_riavvia_audio:
                    self.on_riavvia_audio()
                elif azione == "termina":
                    asyncio.create_task(self._termina())
        except Exception:
            pass
        finally:
            self.client.discard(ws)

    async def _termina(self):
        self._applica("status", "Salvo gli appunti della sessione…")
        try:
            if self.on_termina:
                await self.on_termina()
        finally:
            self._applica("status", "Sessione chiusa. Puoi chiudere questa pagina.")
            self._invia({"tipo": "chiuso"})
            await asyncio.sleep(0.5)
            self.fine.set()


# ---------------------------------------------------------------------------
# Finestra con il QR code (solo finché il telefono non si collega)
# ---------------------------------------------------------------------------

def mostra_qr(ui, titolo="Assistente · collega il telefono"):
    """Blocca il thread principale finché il telefono non si collega (la finestra si chiude
    da sola) o finché l'utente non chiude la finestra (in quel caso restituisce False)."""
    import qrcode

    root = tk.Tk()
    root.title(titolo)
    root.configure(bg="white")
    root.attributes("-topmost", True)
    root.resizable(False, False)

    q = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
    q.add_data(ui.url)
    q.make(fit=True)
    matrice = q.get_matrix()
    lato = 8
    dim = len(matrice) * lato
    c = tk.Canvas(root, width=dim, height=dim, bg="white", highlightthickness=0)
    c.pack(padx=24, pady=(20, 8))
    for y, riga in enumerate(matrice):
        for x, pieno in enumerate(riga):
            if pieno:
                c.create_rectangle(x * lato, y * lato, (x + 1) * lato, (y + 1) * lato,
                                   fill="black", outline="black")

    tk.Label(root, text="Inquadra con la fotocamera del telefono\n(stessa rete Wi-Fi del PC)",
             bg="white", font=("Segoe UI", 11)).pack()
    tk.Label(root, text=ui.url, bg="white", fg="#1a5fb4", font=("Consolas", 10)).pack(pady=(6, 2))
    stato = tk.Label(root, text="In attesa del telefono…", bg="white", fg="#777",
                     font=("Segoe UI", 9))
    stato.pack(pady=(0, 16))

    esito = {"collegato": False}

    def controlla():
        if ui.connesso.is_set():
            esito["collegato"] = True
            root.destroy()
        elif ui.fine.is_set():
            root.destroy()
        else:
            root.after(200, controlla)

    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.after(200, controlla)
    root.mainloop()
    return esito["collegato"]


# ---------------------------------------------------------------------------
# Pagina per il telefono
# ---------------------------------------------------------------------------

PAGINA = """<!doctype html>
<html lang="it">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#16181d">
<meta name="robots" content="noindex">
<title>Note</title>
<style>
  :root { --bg:#16181d; --fg:#f2f2f2; --muted:#8a8f98; --q:#7cc4ff; --qp:#4f7ea6;
          --err:#ff7b72; --btn:#262a33; --fs:26px; }
  * { box-sizing:border-box; }
  html, body { margin:0; height:100%; background:var(--bg); color:var(--fg);
               font-family:-apple-system, "Segoe UI", Roboto, sans-serif; }
  body { display:flex; flex-direction:column; padding:max(12px, env(safe-area-inset-top)) 16px
         max(12px, env(safe-area-inset-bottom)); }
  #barra { display:flex; align-items:center; gap:8px; font-size:12px; color:var(--muted); }
  #punto { width:8px; height:8px; border-radius:50%; background:#c0392b; flex:none; }
  #punto.ok { background:#2ecc71; }
  #status { flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  #domanda { color:var(--q); font-size:16px; line-height:1.35; margin:10px 0 8px;
             min-height:1.35em; }
  #domanda.anteprima { color:var(--qp); }
  #domanda.anteprima::after { content:" …"; }
  #risposta { flex:1; overflow-y:auto; font-size:var(--fs); line-height:1.35;
              white-space:pre-wrap; overflow-wrap:anywhere; }
  .err { color:var(--err); font-size:15px; display:block; margin-top:8px; }
  #comandi { display:flex; gap:8px; margin-top:10px; }
  button { flex:1; background:var(--btn); color:var(--fg); border:0; border-radius:10px;
           padding:12px 0; font-size:15px; }
  button:active { opacity:.7; }
  #termina { color:var(--err); }
  #chiuso { display:none; text-align:center; color:var(--muted); margin-top:30vh; font-size:18px; }
</style>
</head>
<body>
  <div id="barra"><span id="punto"></span><span id="status">Connessione…</span></div>
  <div id="domanda"></div>
  <div id="risposta"></div>
  <div id="chiuso">Sessione chiusa.<br>Gli appunti sono salvati sul PC.</div>
  <div id="comandi">
    <button id="meno" aria-label="Testo più piccolo">A−</button>
    <button id="piu" aria-label="Testo più grande">A+</button>
    <button id="audio">Riavvia audio</button>
    <button id="termina">Termina</button>
  </div>
<script>
(() => {
  const $ = id => document.getElementById(id);
  const risp = $("risposta"), dom = $("domanda");
  let ws = null, attesa = 500, chiuso = false, nascostaDa = 0;
  // Titolo della scheda: se la pagina è in background (es. sei su Notion) segnala
  // che è arrivata una domanda o una risposta, visibile nell'elenco delle schede.
  const TITOLO = "Note";
  const segnala = t => { if (document.hidden) document.title = t; };
  let fs = 26;
  try { fs = parseInt(localStorage.getItem("fs")) || 26; } catch (e) {}
  const font = d => { fs = Math.max(14, Math.min(60, fs + d));
    document.documentElement.style.setProperty("--fs", fs + "px");
    try { localStorage.setItem("fs", fs); } catch (e) {} };
  font(0);

  const aggiungiErrore = t => { const s = document.createElement("span");
    s.className = "err"; s.textContent = t; risp.appendChild(s); };
  const scorri = () => { risp.scrollTop = risp.scrollHeight; };

  function applica(m) {
    switch (m.tipo) {
      case "stato": {
        const s = m.stato;
        $("status").textContent = s.status;
        dom.textContent = s.domanda; dom.classList.toggle("anteprima", !!s.anteprima);
        risp.textContent = s.risposta; (s.errori || []).forEach(aggiungiErrore); scorri();
        break; }
      case "status": $("status").textContent = m.testo; break;
      case "anteprima": dom.textContent = m.testo; dom.classList.add("anteprima"); break;
      case "domanda":
        dom.textContent = m.testo; dom.classList.remove("anteprima");
        if (navigator.vibrate) navigator.vibrate(60);
        segnala("● Domanda… — Note");
        break;
      case "nuova_risposta": risp.textContent = ""; break;
      case "token": risp.appendChild(document.createTextNode(m.testo)); scorri();
        segnala("● Risposta pronta — Note"); break;
      case "errore": aggiungiErrore(m.testo); scorri(); break;
      case "chiuso":
        chiuso = true; risp.style.display = "none"; dom.style.display = "none";
        $("comandi").style.display = "none"; $("chiuso").style.display = "block"; break;
    }
  }

  function connetti(forza) {
    if (!forza && ws && ws.readyState < 2) return;   // già connesso o in connessione
    if (ws) { const vecchio = ws; ws = null; try { vecchio.close(); } catch (e) {} }
    const s = new WebSocket(location.href.replace(/^http/, "ws").replace(/[?#].*$/, "")
                            .replace(/\\/?$/, "/ws"));
    ws = s;
    // Ogni (ri)connessione riceve dal PC lo stato completo: domanda e risposta attuali.
    s.onopen = () => { if (ws === s) { $("punto").classList.add("ok"); attesa = 500; } };
    s.onmessage = e => { if (ws === s) try { applica(JSON.parse(e.data)); } catch (err) {} };
    s.onclose = () => {
      if (ws !== s) return;                  // socket vecchio, già sostituito
      $("punto").classList.remove("ok");
      if (chiuso) return;
      $("status").textContent = "Disconnesso dal PC, riprovo…";
      setTimeout(() => { if (ws === s) connetti(true); }, attesa);
      attesa = Math.min(attesa * 2, 5000);
    };
  }
  const invia = azione => { if (ws && ws.readyState === 1) ws.send(JSON.stringify({azione})); };

  $("meno").onclick = () => font(-2);
  $("piu").onclick = () => font(+2);
  $("audio").onclick = () => invia("riavvia_audio");
  $("termina").onclick = () => {
    if (confirm("Terminare la sessione? Il PC salverà gli appunti e chiuderà l'assistente."))
      invia("termina");
  };
  // In background il telefono può sospendere la pagina e lasciare il collegamento
  // "morto" anche se risulta aperto: al ritorno, dopo più di 2 s, mi ricollego
  // sempre, così domanda e risposta sono subito quelle aggiornate.
  const torna = () => {
    document.title = TITOLO;
    if (chiuso) return;
    if (nascostaDa && Date.now() - nascostaDa > 2000) connetti(true); else connetti();
    nascostaDa = 0;
  };
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) nascostaDa = Date.now(); else torna();
  });
  window.addEventListener("pageshow", e => { if (e.persisted) connetti(true); });
  connetti();
})();
</script>
</body>
</html>
"""
