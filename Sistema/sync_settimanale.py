import os
import sys
import time
import json
import requests
import datetime
try:
    from Sistema.fuso_orario import TZ_ITALIA, now_it
except ImportError:
    try:
        from fuso_orario import TZ_ITALIA, now_it
    except ImportError:
        try:
            import zoneinfo
            TZ_ITALIA = zoneinfo.ZoneInfo("Europe/Rome")
        except Exception:
            TZ_ITALIA = datetime.timezone(datetime.timedelta(hours=1))
        def now_it():
            return datetime.datetime.now(TZ_ITALIA)
from dotenv import dotenv_values

sys.stdout.reconfigure(encoding='utf-8')


CONFIG_STRUMENTI = {
    "AUD/NZD": {"epic": "CS.D.AUDNZD.MINI.IP"},
    "CAD/JPY": {"epic": "CS.D.CADJPY.MINI.IP"},
    "CHF/JPY": {"epic": "CS.D.CHFJPY.MINI.IP"},
    "EUR/JPY": {"epic": "CS.D.EURJPY.MINI.IP"},
    "GBP/JPY": {"epic": "CS.D.GBPJPY.MINI.IP"},
    "GBP/USD": {"epic": "CS.D.GBPUSD.MINI.IP"},
    "USD/CAD": {"epic": "CS.D.USDCAD.MINI.IP"},
    "USD/CHF": {"epic": "CS.D.USDCHF.MINI.IP"},
    "USD/JPY": {"epic": "CS.D.USDJPY.MINI.IP"},
    "Spot Gold": {"epic": "CS.D.CFEGOLD.CBE.IP"},
    "US 500 Cash": {"epic": "IX.D.SPTRD.IBE.IP"}
}

TIMEFRAMES = ["HOUR", "HOUR_4", "DAY"]
FILE_LOCK_SYNC = "sync_settimanale.json"

def now_it():
    return datetime.datetime.now(TZ_ITALIA)

def get_clean_name(nome):
    return nome.replace("/", "_").replace(" ", "_")

def trova_percorso_file(nome_file):
    for base in ["/data/Logs_e_Cache", "/data", "../Logs_e_Cache", "Logs_e_Cache", "."]:
        if os.path.exists(base) and os.path.isdir(base):
            return os.path.join(base, nome_file)
    return nome_file

def leggi_stato_sync():
    path = trova_percorso_file(FILE_LOCK_SYNC)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def salva_stato_sync(data):
    path = trova_percorso_file(FILE_LOCK_SYNC)
    try:
        tmp = f"{path}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)
    except Exception as e:
        print(f"⚠️ Impossibile salvare stato sync: {e}")

def invia_ntfy(titolo, messaggio, tag="arrows_counterclockwise"):
    env_paths = ["FIORDOK_DEMO/.env", "/data/FIORDOK_DEMO/.env", "../FIORDOK_DEMO/.env", ".env"]
    topic = None
    for ep in env_paths:
        if os.path.exists(ep):
            cfg = dotenv_values(ep)
            topic = cfg.get("NTFY_TOPIC")
            if topic:
                break
    if not topic:
        topic = "Macchinetta_Alert"
        
    try:
        try:
            from Sistema.notifiche_manager import invia_notifica as invia_notifica_centralizzata
            ok, dett = invia_notifica_centralizzata(
                topic=topic,
                titolo=titolo,
                messaggio=messaggio,
                tags=tag,
                prioritario=False,
                prefisso_conto="MACCHINETTA"
            )
            return
        except Exception:
            pass

        orario = now_it().strftime("%H:%M:%S")
        headers = {
            "Title": f"[MACCHINETTA] {titolo}".encode('utf-8'),
            "Tags": tag
        }
        requests.post(f"https://ntfy.sh/{topic}", data=f"[{orario}] {messaggio}".encode('utf-8'), headers=headers, timeout=5)
    except Exception:
        pass

def scrivi_log_console(tag, messaggio):
    """Scrive direttamente in console_live.log di tutti i conti per renderlo visibile nella sottotab Varie."""
    orario = now_it().strftime("%H:%M:%S")
    riga = f"[{orario}] [{tag}] {messaggio}\n"
    target_dirs = [".", "/data"]
    for acc in ["FIORDOK_DEMO", "DANY_DEMO", "BONGIOLO_DEMO"]:
        target_dirs.extend([acc, f"../{acc}", f"/data/{acc}"])
    for d in set(target_dirs):
        if os.path.exists(d) and os.path.isdir(d):
            log_p = os.path.join(d, "console_live.log")
            try:
                righe = []
                if os.path.exists(log_p):
                    with open(log_p, "r", encoding="utf-8") as f:
                        righe = f.readlines()
                righe.append(riga)
                if len(righe) > 1500:
                    righe = righe[-1500:]
                tmp = f"{log_p}.tmp.{os.getpid()}"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.writelines(righe)
                os.replace(tmp, log_p)
            except Exception:
                pass

def trova_env_fiordok():
    for p in ["FIORDOK_DEMO/.env", "/data/FIORDOK_DEMO/.env", "../FIORDOK_DEMO/.env", ".env"]:
        if os.path.exists(p):
            return p
    return None

def esegui_sync_candele(forza=False):
    """
    Esegue la sincronizzazione settimanale di 60 candele per H1, H4, D1
    utilizzando solo le credenziali FIORDOK e distribuendo a tutti i conti.
    """
    now = now_it()
    chiave_settimana = f"{now.year}-W{now.isocalendar()[1]}"
    stato = leggi_stato_sync()

    if not forza:
        # Verifica se già eseguito questa settimana
        if stato.get(chiave_settimana, {}).get("stato") == "SUCCESS":
            return False, f"Già eseguito per la settimana {chiave_settimana}"

    env_path = trova_env_fiordok()
    if not env_path:
        return False, "File .env di FIORDOK non trovato"

    cfg = dotenv_values(env_path)
    api_key = cfg.get("IG_API_KEY")
    username = cfg.get("IG_USERNAME")
    password = cfg.get("IG_PASSWORD")

    if not api_key or not username or not password:
        return False, "Credenziali IG incomplete nel file .env"

    msg_avvio = f"🔄 Avvio sincronizzazione settimanale candele in tranquillità (Settimana {chiave_settimana})..."
    print(msg_avvio)
    scrivi_log_console("SYNC", f"⏳ Avvio lettura settimanale candele (33 file storici, cadenza calma 5s)...")
    from ig_request_manager import ig_api_request

    auth_payload = {"identifier": username, "password": password}
    auth_headers = {
        "X-IG-API-KEY": api_key,
        "Version": "2",
        "Content-Type": "application/json",
        "Accept": "application/json; charset=UTF-8"
    }

    auth_resp = ig_api_request(
        "POST",
        "https://demo-api.ig.com/gateway/deal/session",
        headers=auth_headers,
        payload=auth_payload,
        timeout=10,
        logger_func=lambda tag, msg: print(f"[{tag}] {msg}")
    )

    if not auth_resp or auth_resp.status_code != 200:
        msg_err = f"Autenticazione IG fallita: {auth_resp.status_code if auth_resp else 'Timeout/Errore'}"
        print(f"❌ {msg_err}")
        return False, msg_err

    cst = auth_resp.headers.get("CST")
    xst = auth_resp.headers.get("X-SECURITY-TOKEN")
    req_headers = {
        "X-IG-API-KEY": api_key,
        "CST": cst,
        "X-SECURITY-TOKEN": xst,
        "Version": "3",
        "Accept": "application/json; charset=UTF-8"
    }

    # Circuit breaker: test chiamata singola protetta da rate limiter
    test_url = "https://demo-api.ig.com/gateway/deal/prices/CS.D.GBPJPY.MINI.IP?resolution=HOUR&max=1"
    test_r = ig_api_request("GET", test_url, headers=req_headers, timeout=10, logger_func=lambda tag, msg: print(f"[{tag}] {msg}"))
    if not test_r or test_r.status_code == 403:
        msg_err = "Circuit breaker: Quota IG non disponibile (403), sincronizzazione annullata."
        print(f"🛑 {msg_err}")
        invia_ntfy("SYNC SETTIMANALE BLOCCATA", msg_err, "warning")
        return False, msg_err

    target_dirs = [".", "Logs_e_Cache", "/data", "/data/Logs_e_Cache"]
    for acc in ["FIORDOK_DEMO", "DANY_DEMO", "BONGIOLO_DEMO", "FIORDOK_REALE"]:
        target_dirs.extend([acc, f"../{acc}", f"/data/{acc}"])

    valid_target_dirs = [d for d in set(target_dirs) if os.path.exists(d) and os.path.isdir(d)]

    totale_file_aggiornati = 0
    totale_candele = 0
    totale_attesi = len(CONFIG_STRUMENTI) * len(TIMEFRAMES) # 11 * 3 = 33
    file_falliti = []
    idx_progresso = 0

    print(f"⏳ Inizio scarico rilassato: {totale_attesi} file totali con pausa di 5 secondi tra ciascuno...")

    def _scarica_e_salva_singolo(nome, epic, clean, tf, tentativi_max=3):
        for attempt in range(1, tentativi_max + 1):
            url = f"https://demo-api.ig.com/gateway/deal/prices/{epic}?resolution={tf}&max=60&pageSize=0"
            r = ig_api_request("GET", url, headers=req_headers, timeout=12, logger_func=lambda tag, msg: print(f"[{tag}] {msg}"))
            if r and r.status_code == 200:
                prices = r.json().get("prices", [])
                if len(prices) >= 20:
                    fname = f"candele_{clean}_{tf}.json"
                    max_keep = 500 if tf == "HOUR" else 60
                    for d in valid_target_dirs:
                        dest = os.path.join(d, fname)
                        try:
                            merged_list = prices
                            if os.path.exists(dest):
                                try:
                                    with open(dest, "r", encoding="utf-8") as f_old:
                                        old_data = json.load(f_old)
                                    if isinstance(old_data, list) and old_data:
                                        ig_snaps = {c.get("snapshotTime"): c for c in prices if c.get("snapshotTime")}
                                        if ig_snaps:
                                            min_ig_snap = min(ig_snaps.keys())
                                            # Conserva solo lo storico più vecchio della finestra IG ufficiale,
                                            # rimuovendo eventuali candele fantasma create localmente nei festivi
                                            snaps = {
                                                c.get("snapshotTime"): c
                                                for c in old_data
                                                if c.get("snapshotTime") and c.get("snapshotTime") < min_ig_snap
                                            }
                                            snaps.update(ig_snaps)
                                            merged_list = sorted(snaps.values(), key=lambda x: x.get("snapshotTime", ""))[-max_keep:]
                                except Exception:
                                    pass
                            tmp = f"{dest}.tmp.{os.getpid()}"
                            with open(tmp, "w", encoding="utf-8") as f:
                                json.dump(merged_list, f, indent=2)
                            os.replace(tmp, dest)
                        except Exception:
                            pass
                    return True, len(prices)
            print(f"⚠️ Tentativo {attempt}/{tentativi_max} per {nome} [{tf}] non riuscito (status={r.status_code if r else 'Timeout'}). Pausa di recupero 10s...")
            time.sleep(10.0)
        return False, 0

    # Primo passaggio: tutti i 33 file con cadenza calma di 5 secondi
    for nome, info in CONFIG_STRUMENTI.items():
        epic = info["epic"]
        clean = get_clean_name(nome)

        for tf in TIMEFRAMES:
            idx_progresso += 1
            print(f"[{idx_progresso}/{totale_attesi}] Richiesta {nome} [{tf}]...")
            ok, n_c = _scarica_e_salva_singolo(nome, epic, clean, tf, tentativi_max=2)
            if ok:
                totale_file_aggiornati += 1
                totale_candele += n_c
                print(f"  ✅ {nome} [{tf}]: {n_c} candele salvate con successo.")
            else:
                print(f"  ❌ {nome} [{tf}]: Fallito primo passaggio.")
                file_falliti.append((nome, epic, clean, tf))

            # Pausa prudenziale di 5 secondi tra ogni richiesta per rispettare i server IG
            time.sleep(5.0)

    # Secondo passaggio di recupero: se qualche file è fallito, ritenta con calma aggiuntiva (8s)
    if file_falliti:
        print(f"🔄 Avvio secondo passaggio di recupero per {len(file_falliti)} file non completati...")
        time.sleep(15.0)
        ancora_falliti = []
        for nome, epic, clean, tf in file_falliti:
            print(f"[RECUPERO] Richiesta {nome} [{tf}]...")
            ok, n_c = _scarica_e_salva_singolo(nome, epic, clean, tf, tentativi_max=3)
            if ok:
                totale_file_aggiornati += 1
                totale_candele += n_c
                print(f"  ✅ [RECUPERO OK] {nome} [{tf}]: {n_c} candele salvate.")
            else:
                print(f"  ❌ [RECUPERO FALLITO] {nome} [{tf}].")
                ancora_falliti.append(f"{nome} {tf}")
            time.sleep(8.0)
        file_falliti = ancora_falliti

    # Verifica rigorosa: SUCCESS solo ed esclusivamente se 33 su 33 sono stati aggiornati
    if totale_file_aggiornati == totale_attesi:
        stato[chiave_settimana] = {
            "stato": "SUCCESS",
            "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"),
            "file_aggiornati": totale_file_aggiornati,
            "totale_candele": totale_candele
        }
        salva_stato_sync(stato)
        msg_ok = f"Sincronizzazione completata al 100%: {totale_file_aggiornati}/{totale_attesi} file aggiornati ({totale_candele} candele totali distribuite su tutti i conti)."
        print(f"✅ {msg_ok}")
        scrivi_log_console("SYNC", f"✅ Lettura settimanale completata con successo: {totale_file_aggiornati}/{totale_attesi} file aggiornati al 100% ({totale_candele} candele distribuite).")
        invia_ntfy("SYNC CANDLE SETTIMANALE 100% OK", msg_ok, "white_check_mark")
        return True, msg_ok
    else:
        stato[chiave_settimana] = {
            "stato": "PARTIAL",
            "timestamp": now.strftime("%Y-%m-%d %H:%M:%S"),
            "file_aggiornati": totale_file_aggiornati,
            "totale_candele": totale_candele,
            "mancanti": file_falliti
        }
        salva_stato_sync(stato)
        msg_warn = f"Attenzione: Sincronizzazione parziale ({totale_file_aggiornati}/{totale_attesi} file). Mancanti: {', '.join(file_falliti)}. Verrà ritentato al prossimo controllo."
        print(f"⚠️ {msg_warn}")
        scrivi_log_console("SYNC", f"⚠️ Lettura settimanale parziale: {totale_file_aggiornati}/{totale_attesi} file. Mancanti: {', '.join(file_falliti)}. Verrà ritentato tra 15 min.")
        invia_ntfy("SYNC CANDLE SETTIMANALE PARZIALE", msg_warn, "warning")
        return False, msg_warn

_LAST_CHECK_TS = 0

def controlla_schedulazione_settimanale(nome_conto):
    """
    Chiamata dal loop del motore ogni minuto.
    Esegue lo scarico solo se:
    1. Il conto è FIORDOK_DEMO (gli altri conti leggono i file distribuiti su PVC).
    2. È Lunedì (weekday == 0).
    3. L'orario è >= 05:40 italiane (dopo il reset quota IG ~05:31 e ben prima del cambio candela H1 delle 06:00).
    4. Non è ancora stato completato con SUCCESS per la settimana corrente (se PARTIAL, ritenta dopo 15 minuti).
    """
    global _LAST_CHECK_TS
    if nome_conto != "FIORDOK_DEMO":
        return

    now_ts = time.time()
    if now_ts - _LAST_CHECK_TS < 60:
        return
    _LAST_CHECK_TS = now_ts

    now = now_it()
    # 0 = Lunedì, ore >= 05:40 (dopo il reset IG delle ~05:31 e con margine prima delle 06:00)
    if now.weekday() == 0 and (now.hour > 5 or (now.hour == 5 and now.minute >= 40)):
        chiave_settimana = f"{now.year}-W{now.isocalendar()[1]}"
        stato = leggi_stato_sync()
        info_settimana = stato.get(chiave_settimana, {})
        stato_corrente = info_settimana.get("stato")
        
        # Se già completato con successo al 100%, non fare nulla
        if stato_corrente == "SUCCESS":
            return
            
        # Se era PARTIAL o non eseguito, esegui (con debouncing di almeno 15 minuti dall'ultimo tentativo)
        last_ts_str = info_settimana.get("timestamp")
        if last_ts_str:
            try:
                last_dt = datetime.datetime.strptime(last_ts_str, "%Y-%m-%d %H:%M:%S")
                if (now.replace(tzinfo=None) - last_dt).total_seconds() < 900:
                    return # attende 15 minuti prima del retry
            except Exception:
                pass
                
        esegui_sync_candele(forza=False)

if __name__ == "__main__":
    if "--force" in sys.argv:
        success, message = esegui_sync_candele(forza=True)
        print(f"Risultato (FORZATO): success={success}, msg={message}")
    else:
        print("Verifica schedulazione settimanale (Lunedì ore 05:40)...")
        controlla_schedulazione_settimanale("FIORDOK_DEMO")
        print("Controllo completato.")
