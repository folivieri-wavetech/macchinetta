import json
import time
import os
import uuid
import re
import requests
import traceback
import datetime
from ig_request_manager import ig_api_request, rate_limiter
import sys
import socket
import hashlib
try:
    from Sistema.fuso_orario import TZ_ITALIA, now_it
except ImportError:
    try:
        from fuso_orario import TZ_ITALIA, now_it
    except ImportError:
        try:
            from zoneinfo import ZoneInfo
            TZ_ITALIA = ZoneInfo("Europe/Rome")
        except Exception:
            TZ_ITALIA = datetime.timezone(datetime.timedelta(hours=1))
        def now_it():
            return datetime.datetime.now(TZ_ITALIA)

from dotenv import dotenv_values

from macchinetta_trend.core_engine import (
    CoreEngine,
    Candle,
    calcola_parametri_stop_tf,
    valuta_trigger_trend,
)
from macchinetta_trend.position_manager import Position
from macchinetta_trend.ombra_manager import (
    carica_ombra,
    salva_ombra,
    chiudi_ombra_su_storico,
    calcola_tk_kj_locali_ombra
)
from trend_deals_manager import (
    registra_deal_trend,
    rimuovi_deal_trend,
    carica_deal_trend,
    get_tutti_deal_trend_account,
    sincronizza_deal_trend_con_ig
)
try:
    from oneshot_deals_manager import get_tutti_deal_oneshot_account
except ImportError:
    def get_tutti_deal_oneshot_account(_account_dir=None):
        return set()

# --- MAPPA TIMEFRAMES (IN MINUTI) ---
TF_MAP = {
    "MINUTE_2": 2,
    "MINUTE_3": 3,
    "MINUTE_5": 5,
    "MINUTE_10": 10,
    "MINUTE_15": 15,
    "MINUTE_30": 30,
    "HOUR": 60,
    "HOUR_2": 120,
    "HOUR_3": 180,
    "HOUR_4": 240,
    "DAY": 1440
}

# --- CONFIGURAZIONI GLOBALI ---
FILE_MEMORIA = "memoria_trend.json"
FILE_MEMORIA_LEGACY = "memoria_parametri.json"
FILE_TOKEN = "token_ig.json"
STATO_SISTEMA = "stato_sistema.json"
CONSOLE_LOG_FILE = "console_live.log"
STATO_TREND = "stato_trend.json"
ULTIMO_LOG_ATTESA = {}
LIVE_OHLC_TRACKER = {}
FILE_LIVE_TRACKER = "live_ohlc_tracker.json"
LAST_TRACKER_SAVE = 0
LOCAL_CANDELE_CACHE = {}
LAST_RADAR_SCAN = 0
FRIDAY_23_CLOSED_DONE = set()
LAST_SAFEGUARD_FRIDAY = 0

def carica_live_tracker():
    """Carica lo stato persistito del LIVE_OHLC_TRACKER da disco (resilienza assoluta a riavvii/deploy)."""
    global LIVE_OHLC_TRACKER
    candidati = [FILE_LIVE_TRACKER]
    for altro in ["FIORDOK_DEMO", "BONGIOLO_DEMO", "DANY_DEMO", "Logs_e_Cache", "."]:
        candidati.extend([
            os.path.join("..", altro, FILE_LIVE_TRACKER),
            os.path.join("/data", altro, FILE_LIVE_TRACKER),
            os.path.join(altro, FILE_LIVE_TRACKER),
            os.path.join("/data", FILE_LIVE_TRACKER)
        ])
    for fpath in candidati:
        if os.path.exists(fpath):
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data:
                    count = 0
                    for k_str, val in data.items():
                        parts = k_str.split("__")
                        if len(parts) == 2 and isinstance(val, dict):
                            k = (parts[0], parts[1])
                            if k not in LIVE_OHLC_TRACKER:
                                LIVE_OHLC_TRACKER[k] = val
                                count += 1
                    if count > 0:
                        print_log("SISTEMA", f"💾 [TRACKER LIVE] Ricaricati da {fpath} i dati in corso per {count} candele.")
                        break
            except Exception as e:
                pass

def salva_live_tracker():
    """Salva atomicamente LIVE_OHLC_TRACKER su disco per non perdere Open, High, Low reali."""
    try:
        data = {}
        for (nome, tf), val in LIVE_OHLC_TRACKER.items():
            k_str = f"{nome}__{tf}"
            data[k_str] = val
        tmp = f"{FILE_LIVE_TRACKER}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, FILE_LIVE_TRACKER)
        
        # Backup anche su Logs_e_Cache per renderlo accessibile tra pod / conti
        for cache_dir in ["../Logs_e_Cache", "/data/Logs_e_Cache"]:
            if os.path.isdir(cache_dir):
                dst = os.path.join(cache_dir, FILE_LIVE_TRACKER)
                tmp_c = f"{dst}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
                with open(tmp_c, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
                os.replace(tmp_c, dst)
                break
    except Exception:
        pass

# --- TRACKER E COOLDOWN DEI TENTATIVI (REGOLA FERREA MAX 5 TENTATIVI) ---
COOLDOWN_OPERAZIONI = {}
CANDLE_FAILURES = {}

def is_operazione_in_cooldown(tipo_op, id_chiave):
    t_scadenza = COOLDOWN_OPERAZIONI.get((tipo_op, str(id_chiave)), 0)
    return time.time() < t_scadenza

def attiva_cooldown_operazione(tipo_op, id_chiave, durata_sec=300):
    COOLDOWN_OPERAZIONI[(tipo_op, str(id_chiave))] = time.time() + durata_sec

if len(sys.argv) < 2:
    print("🚨 ERRORE: Devi specificare il nome della cartella del conto all'avvio!")
    sys.exit()

NOME_CONTO = sys.argv[1]
if not os.path.isdir(NOME_CONTO):
    print(f"🚨 ERRORE: La cartella '{NOME_CONTO}' non esiste.")
    sys.exit()

os.chdir(NOME_CONTO)
if ".." not in sys.path:
    sys.path.insert(0, "..")
if "/data" not in sys.path:
    sys.path.insert(0, "/data")
BASE_URL = "https://api.ig.com/gateway/deal" if "_REALE" in NOME_CONTO.upper() else "https://demo-api.ig.com/gateway/deal"
config = dotenv_values(".env")

# Vocabolario base
CONFIG_STRUMENTI = {
    "AUD/NZD": {"epic": "CS.D.AUDNZD.MINI.IP", "moltiplicatore": 0.0001, "decimali": 5, "valuta": "NZD", "valore_punto": 1, "tp_kj_distance_h1": 100},
    "CAD/JPY": {"epic": "CS.D.CADJPY.MINI.IP", "moltiplicatore": 0.01, "decimali": 3, "valuta": "JPY", "valore_punto": 100, "tp_kj_distance_h1": 100},
    "CHF/JPY": {"epic": "CS.D.CHFJPY.MINI.IP", "moltiplicatore": 0.01, "decimali": 3, "valuta": "JPY", "valore_punto": 100, "tp_kj_distance_h1": 100},
    "EUR/JPY": {"epic": "CS.D.EURJPY.MINI.IP", "moltiplicatore": 0.01, "decimali": 3, "valuta": "JPY", "valore_punto": 100, "tp_kj_distance_h1": 100},
    "GBP/JPY": {"epic": "CS.D.GBPJPY.MINI.IP", "moltiplicatore": 0.01, "decimali": 3, "valuta": "JPY", "valore_punto": 100, "tp_kj_distance_h1": 100},
    "GBP/USD": {"epic": "CS.D.GBPUSD.MINI.IP", "moltiplicatore": 0.0001, "decimali": 5, "valuta": "USD", "valore_punto": 1, "tp_kj_distance_h1": 100},
    "USD/CAD": {"epic": "CS.D.USDCAD.MINI.IP", "moltiplicatore": 0.0001, "decimali": 5, "valuta": "CAD", "valore_punto": 1, "tp_kj_distance_h1": 100},
    "USD/CHF": {"epic": "CS.D.USDCHF.MINI.IP", "moltiplicatore": 0.0001, "decimali": 5, "valuta": "CHF", "valore_punto": 1, "tp_kj_distance_h1": 100},
    "USD/JPY": {"epic": "CS.D.USDJPY.MINI.IP", "moltiplicatore": 0.01, "decimali": 3, "valuta": "JPY", "valore_punto": 100, "tp_kj_distance_h1": 100},
    "Spot Gold": {"epic": "CS.D.CFEGOLD.CBE.IP", "moltiplicatore": 1.0, "decimali": 2, "valuta": "EUR", "valore_punto": 1, "tp_kj_distance_h1": 200},
    "US 500 Cash": {"epic": "IX.D.SPTRD.IBE.IP", "moltiplicatore": 1.0, "decimali": 2, "valuta": "EUR", "valore_punto": 1, "tp_kj_distance_h1": 100}
}


def pips_to_price(nome, pips):
    """Restituisce il delta di prezzo corrispondente a N pips reali per lo strumento."""
    mult = CONFIG_STRUMENTI.get(nome, {}).get("moltiplicatore", 0.0001)
    return pips * mult

def format_price_ig(nome, price):
    """Arrotonda e formatta il prezzo esattamente con i decimali richiesti da IG."""
    dec = CONFIG_STRUMENTI.get(nome, {}).get("decimali", 5)
    return round(float(price), dec)

# --- CENTRALIZZAZIONE NOTIFICHE PUSH CON CIRCUIT BREAKER ---
try:
    from Sistema.notifiche_manager import invia_notifica as invia_notifica_centralizzata
except ImportError:
    try:
        from notifiche_manager import invia_notifica as invia_notifica_centralizzata
    except ImportError:
        invia_notifica_centralizzata = None

_REGISTRO_NOTIFICHE_TREND = {}
_FINESTRA_NOTIFICHE_TREND = []

def invia_notifica(titolo, messaggio, tags="rotating_light", cooldown_identico_sec=60, max_notifiche_minuto=20):
    """Invia notifica push NTFY con Circuit Breaker e Rate Limiting avanzato."""
    topic = config.get("NTFY_TOPIC")
    if not topic:
        return

    if invia_notifica_centralizzata:
        ok, dett = invia_notifica_centralizzata(
            topic=topic,
            titolo=titolo,
            messaggio=messaggio,
            tags=tags,
            prioritario=True,
            prefisso_conto=NOME_CONTO,
            cooldown_dedup_sec=cooldown_identico_sec
        )
        if not ok and "Sospensione attiva" in dett:
            print_log("SISTEMA", dett)
        return

    # Fallback locale
    now = time.time()
    chiave = (str(titolo).strip(), str(messaggio).strip())
    if (now - _REGISTRO_NOTIFICHE_TREND.get(chiave, 0)) < cooldown_identico_sec:
        return

    global _FINESTRA_NOTIFICHE_TREND
    _FINESTRA_NOTIFICHE_TREND = [t for t in _FINESTRA_NOTIFICHE_TREND if (now - t) < 60]
    if len(_FINESTRA_NOTIFICHE_TREND) >= max_notifiche_minuto:
        print_log("SISTEMA", f"🛡️ [ANTI-FLOOD] Limite di {max_notifiche_minuto} notifiche/min raggiunto. Soppressa: {titolo}")
        return

    _REGISTRO_NOTIFICHE_TREND[chiave] = now
    _FINESTRA_NOTIFICHE_TREND.append(now)

    try:
        orario = now_it().strftime("%H:%M:%S")
        headers = {"Title": f"[{NOME_CONTO}] {titolo}".encode('utf-8'), "Tags": tags}
        requests.post(f"https://ntfy.sh/{topic}", data=f"[{orario}] {messaggio}".encode('utf-8'), headers=headers, timeout=5)
    except Exception as e:
        print_log("SISTEMA", f"⚠️ Errore invio notifica Push: {e}")

FILE_NOTIFICHE_SISTEMA_DEDUP = "notifiche_sistema_dedup.json"

def invia_notifica_sistema(chiave_evento, titolo, messaggio, tags="information_source", cooldown_sec=14400):
    """Invia notifica unificata di sistema con Circuit Breaker e de-duplicazione globale tra tutti i pod."""
    topic = config.get("NTFY_TOPIC")
    if not topic:
        return

    if invia_notifica_centralizzata:
        ok, dett = invia_notifica_centralizzata(
            topic=topic,
            titolo=titolo,
            messaggio=messaggio,
            tags=tags,
            prioritario=False,
            prefisso_conto="MACCHINETTA",
            chiave_dedup=chiave_evento,
            cooldown_dedup_sec=cooldown_sec
        )
        if ok:
            print_log("SISTEMA", f"📢 Notifica di Sistema inviata: {titolo}")
        elif "Sospensione attiva" in dett:
            print_log("SISTEMA", dett)
        return

    # Fallback locale se notifiche_manager non disponibile
    target_path = None
    for base in ["/data/Logs_e_Cache", "../Logs_e_Cache", "Logs_e_Cache", "."]:
        if os.path.exists(base):
            target_path = os.path.join(base, FILE_NOTIFICHE_SISTEMA_DEDUP)
            break
    if not target_path:
        target_path = FILE_NOTIFICHE_SISTEMA_DEDUP

    now_ts = time.time()
    stato_notifiche = {}
    if os.path.exists(target_path):
        try:
            with open(target_path, "r", encoding="utf-8") as f:
                stato_notifiche = json.load(f)
        except Exception:
            stato_notifiche = {}

    if (now_ts - stato_notifiche.get(chiave_evento, 0)) < cooldown_sec:
        return

    stato_notifiche[chiave_evento] = now_ts
    stato_notifiche = {k: v for k, v in stato_notifiche.items() if (now_ts - v) < 7 * 86400}
    try:
        with open(target_path, "w", encoding="utf-8") as f:
            json.dump(stato_notifiche, f, indent=2)
    except Exception:
        pass

    try:
        orario = now_it().strftime("%H:%M:%S")
        headers = {"Title": f"[MACCHINETTA] {titolo}".encode('utf-8'), "Tags": tags}
        requests.post(f"https://ntfy.sh/{topic}", data=f"[{orario}] {messaggio}".encode('utf-8'), headers=headers, timeout=5)
        print_log("SISTEMA", f"📢 Notifica di Sistema inviata: {titolo}")
    except Exception as e:
        print_log("SISTEMA", f"⚠️ Errore invio notifica Sistema: {e}")

def verifica_notifiche_sistema_transizioni():
    """Verifica e notifica le transizioni temporali globali della Macchinetta (una sola volta a livello di sistema)."""
    now_t = now_it()
    wd = now_t.weekday()
    t = now_t.time()

    # 1. Venerdì ore 22:45 -> Sospensione operatività weekend
    if wd == 4 and datetime.time(22, 45) <= t <= datetime.time(23, 0):
        chiave = f"freeze_weekend_{now_t.strftime('%Y_%m_%d')}"
        invia_notifica_sistema(
            chiave,
            "SOSPENSIONE WEEKEND",
            "Fino a domenica alle 21:57:59",
            tags="pause_button",
            cooldown_sec=7200
        )

    # 2. Domenica ore 21:58 -> Inizio Pausa Rollover apertura mercati
    elif wd == 6 and datetime.time(21, 58) <= t <= datetime.time(22, 15):
        chiave = f"rollover_domenica_{now_t.strftime('%Y_%m_%d')}"
        invia_notifica_sistema(
            chiave,
            "START PAUSA ROLLOVER",
            "Fino alle 00:15",
            tags="crescent_moon",
            cooldown_sec=7200
        )

    # 3. Lun-Gio ore 22:45 -> Rollover notturno
    elif wd in (0, 1, 2, 3) and datetime.time(22, 45) <= t <= datetime.time(23, 0):
        chiave = f"rollover_notte_{now_t.strftime('%Y_%m_%d')}"
        invia_notifica_sistema(
            chiave,
            "PAUSA ROLLOVER NOTTURNA",
            "Fino alle 00:15",
            tags="crescent_moon",
            cooldown_sec=7200
        )

    # 4. Lunedì-Venerdì ore 00:15 -> Fine Rollover e ripresa attività normale
    elif wd in (0, 1, 2, 3, 4) and datetime.time(0, 15) <= t <= datetime.time(0, 30):
        chiave = f"fine_rollover_{now_t.strftime('%Y_%m_%d')}"
        invia_notifica_sistema(
            chiave,
            "STOP PAUSA ROLLOVER",
            "Ripresa regolare operatività",
            tags="sunny",
            cooldown_sec=7200
        )

    # 5. Alert Quota Storica IG se in esaurimento (controllo centralizzato)
    # Notifica SOLO quando la quota sta scendendo (fascia 500-1000). 
    # Quando è < 500 o già azzerata a 0, il Circuit Breaker è già attivo e non si inviano alert ripetuti in attesa del reset domenicale.
    rem_quota = get_remaining_quota_ig()
    if 500 <= rem_quota < 1000:
        chiave = f"quota_ig_warning_{now_t.strftime('%Y_%m_%d')}"
        invia_notifica_sistema(
            chiave,
            "DATI IG IN ESAURIMENTO",
            f"Quota residua: {rem_quota}. Attivazione protezione automatica",
            tags="warning",
            cooldown_sec=43200
        )

def print_log(strumento, messaggio):
    msg_up = messaggio.upper()
    is_tent = any(k in msg_up for k in [
        "TENTATIV", "RETRY", "CIRCUIT BREAKER", "FALLIT", "NON ANDAT", 
        "RI-TENTATIV", "RATE LIMIT", "RIFIUTO API", "BACKOFF"
    ]) or any(code in msg_up for code in [" 403 ", "HTTP 403", "STATUS 403", "ERRORE 403", "[403]"])
    if is_tent:
        ora = now_it().strftime("%d/%m %H:%M:%S")
    else:
        ora = now_it().strftime("%H:%M:%S")
    riga = f"[{ora}] [{strumento}] {messaggio}"
    print(f"[{NOME_CONTO}] {riga}")
    try:
        righe = []
        if os.path.exists(CONSOLE_LOG_FILE):
            with open(CONSOLE_LOG_FILE, "r", encoding="utf-8") as f:
                righe = f.readlines()
        righe.append(riga + "\n")
        if len(righe) > 1500:
            righe = righe[-1500:]
        with open(CONSOLE_LOG_FILE, "w", encoding="utf-8") as f:
            f.writelines(righe)
    except Exception:
        pass

CACHE_ULTIMI_KJ_FILE = "cache_ultimi_rilevamenti_kj.json"

def estrai_valori_kj_tk_riga(riga):
    """Estrae KJ, TK e ATR21 dall'evento registrato a candela chiusa."""
    if not riga or not isinstance(riga, str):
        return None, None, None
    kj_val, tk_val, atr_val = None, None, None
    m_kj = re.search(r"KJ(?:55)?:\s*([0-9]+(?:\.[0-9]+)?)", riga)
    if m_kj:
        try: kj_val = float(m_kj.group(1))
        except Exception: pass
    m_tk = re.search(r"TK(?:21)?:\s*([0-9]+(?:\.[0-9]+)?)", riga)
    if m_tk:
        try: tk_val = float(m_tk.group(1))
        except Exception: pass
    m_atr = re.search(r"ATR(?:21)?:\s*([0-9]+(?:\.[0-9]+)?)", riga)
    if m_atr:
        try: atr_val = float(m_atr.group(1))
        except Exception: pass
    return kj_val, tk_val, atr_val

def leggi_cache_ultimi_kj_motore():
    """Legge la cache certificata dei rilevamenti KJ55-TK21 a candela chiusa."""
    for base in [".", "..", "FIORDOK_DEMO", "DANY_DEMO", "BONGIOLO_DEMO", "Logs_e_Cache"]:
        p = os.path.join(base, CACHE_ULTIMI_KJ_FILE)
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    if isinstance(d, dict) and d:
                        return d
            except Exception:
                pass
    return {}

def aggiorna_cache_ultimo_kj_motore(nome, tf_lbl, riga):
    try:
        data = {}
        if os.path.exists(CACHE_ULTIMI_KJ_FILE):
            with open(CACHE_ULTIMI_KJ_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        if nome not in data:
            data[nome] = {}
        data[nome][tf_lbl] = riga
        tmp = f"{CACHE_ULTIMI_KJ_FILE}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, CACHE_ULTIMI_KJ_FILE)
    except Exception:
        pass

def get_eur_rate(valuta, prezzi):
    if valuta == "EUR":
        return 1.0
    eur_usd = prezzi.get("EUR/USD")
    eur_jpy = prezzi.get("EUR/JPY")
    usd_jpy = prezzi.get("USD/JPY")
    gbp_usd = prezzi.get("GBP/USD")
    if not eur_usd and eur_jpy and usd_jpy:
        eur_usd = eur_jpy / usd_jpy
    elif not eur_usd:
        eur_gbp = prezzi.get("EUR/GBP")
        if eur_gbp and gbp_usd:
            eur_usd = eur_gbp * gbp_usd
        elif gbp_usd:
            eur_usd = 1.08
        else:
            eur_usd = 1.08
    if valuta == "USD":
        return 1.0 / eur_usd
    if valuta == "GBP":
        return (gbp_usd / eur_usd) if gbp_usd else (1.25 / eur_usd)
    if valuta == "CAD":
        usd_cad = prezzi.get("USD/CAD")
        if usd_cad: return 1.0 / (eur_usd * usd_cad)
    if valuta == "CHF":
        usd_chf = prezzi.get("USD/CHF")
        if usd_chf: return 1.0 / (eur_usd * usd_chf)
    if valuta == "JPY":
        if eur_jpy: return 1.0 / eur_jpy
        if usd_jpy: return 1.0 / (eur_usd * usd_jpy)
    if valuta == "NZD":
        aud_nzd = prezzi.get("AUD/NZD")
        aud_cad = prezzi.get("AUD/CAD")
        usd_cad = prezzi.get("USD/CAD")
        if aud_nzd and aud_cad and usd_cad:
            eur_cad = eur_usd * usd_cad
            eur_nzd = (eur_cad / aud_cad) * aud_nzd
            return 1.0 / eur_nzd
        return 0.58 / eur_usd
    return 1.0

def ottieni_headers_ig():
    if not os.path.exists(FILE_TOKEN): return None
    try:
        with open(FILE_TOKEN, "r") as f: token_dati = json.load(f)
        return {
            "X-IG-API-KEY": config.get("IG_API_KEY"), 
            "CST": token_dati.get("CST"), 
            "X-SECURITY-TOKEN": token_dati.get("X-SECURITY-TOKEN"), 
            "Accept": "application/json"
        }
    except Exception: return None

# --- FUNZIONI API IG E RATE LIMITER ---
ig_rate_limiter = rate_limiter

def formatta_numero(valore, dec):
    if valore is None: return None
    r = round(float(valore), dec)
    return f"{r:.{dec}f}"

def chiamata_api_sicura(metodo, url, headers, payload=None, max_retries=4):
    headers_req = headers.copy()
    headers_req["Version"] = "2"
    return ig_api_request(metodo, url, headers_req, payload=payload, timeout=10, logger_func=print_log)

def verifica_conferma_deal(deal_ref, headers):
    h_conf = headers.copy()
    h_conf["Version"] = "1"
    for _ in range(3): 
        try:
            time.sleep(1.0)
            r = ig_api_request('GET', f"{BASE_URL}/confirms/{deal_ref}", h_conf, timeout=10, logger_func=print_log)
            if r and r.status_code == 200:
                data = r.json()
                if data.get("dealStatus") == "ACCEPTED":
                    return True, data
                elif data.get("dealStatus") == "REJECTED":
                    return False, data.get("reason", "Unknown")
        except Exception:
            pass
    return True, {}

def invia_ordine_mercato(nome_strumento, epic, valuta, direzione, size, headers, dec, limit_lvl=None, stop_lvl=None, etichetta="[ORDINE]"):
    size_str = str(int(size)) if float(size).is_integer() else str(size)
    dir_ig = "BUY" if direzione.upper() == "LONG" else "SELL"
    p = {
        "epic": epic, "expiry": "-", "direction": dir_ig, "size": size_str, 
        "orderType": "MARKET", "timeInForce": "EXECUTE_AND_ELIMINATE", 
        "guaranteedStop": False, "forceOpen": True, "currencyCode": valuta
    }
    if limit_lvl is not None: p["limitLevel"] = formatta_numero(limit_lvl, dec)
    if stop_lvl is not None: p["stopLevel"] = formatta_numero(stop_lvl, dec)
    
    id_op = f"{nome_strumento}_{etichetta}_{direzione}"
    if is_operazione_in_cooldown("ORDINE_MERCATO", id_op):
        print_log(nome_strumento, f"⏳ [COOLDOWN] Operazione {etichetta} {direzione} temporaneamente sospesa dopo 5 fallimenti precedenti.")
        return False, None, None

    MAX_TENTATIVI = 5
    for tentativo in range(1, MAX_TENTATIVI + 1): 
        try:
            payload_req = dict(p)
            payload_req["dealReference"] = f"TR_{uuid.uuid4().hex[:20].upper()}"
            r = ig_api_request('POST', f"{BASE_URL}/positions/otc", headers, payload=payload_req, timeout=10, logger_func=print_log)
            if r and r.status_code == 200:
                deal_ref = r.json().get("dealReference")
                real_level = None
                deal_id = None
                if deal_ref:
                    accettato, confirm_data = verifica_conferma_deal(deal_ref, headers)
                    if not accettato:
                        print_log(nome_strumento, f"❌ [IG REJECT] {etichetta} {direzione}: {confirm_data}")
                        if tentativo < MAX_TENTATIVI:
                            time.sleep(3.0)
                        continue
                    if isinstance(confirm_data, dict):
                        if confirm_data.get("level") is not None: real_level = float(confirm_data.get("level"))
                        if confirm_data.get("dealId"): deal_id = confirm_data.get("dealId")

                if real_level is None or deal_id is None:
                    try:
                        time.sleep(1.0)
                        resp_p = ig_api_request('GET', f"{BASE_URL}/positions", headers, timeout=10, logger_func=print_log)
                        if resp_p and resp_p.status_code == 200:
                            try:
                                excluded_oneshot = get_tutti_deal_oneshot_account(None)
                            except Exception:
                                excluded_oneshot = set()
                            p_list = [
                                pos for pos in resp_p.json().get('positions', [])
                                if pos['market']['epic'] == epic
                                and pos['position']['direction'] == dir_ig
                                and abs(float(pos['position']['size']) - float(size)) < 0.001
                                and str(pos.get('position', {}).get('dealId', '')).strip() not in excluded_oneshot
                                and not str(pos.get('position', {}).get('dealReference', '')).startswith('OS_')
                            ]
                            p_list.sort(key=lambda x: x.get('position', {}).get('createdDate', ''), reverse=True)
                            if p_list:
                                real_level = float(p_list[0]['position']['level'])
                                deal_id = p_list[0]['position']['dealId']
                    except Exception: pass

                if real_level is not None: real_level = round(float(real_level), dec)
                livello_log = f" a {formatta_numero(real_level, dec)}" if real_level is not None else ""
                print_log(nome_strumento, f"✅ {etichetta} eseguito con successo{livello_log}.")
                if deal_id:
                    registra_deal_trend(None, epic, deal_id, label=f"{nome_strumento} {etichetta}")
                return True, real_level, deal_id
            else:
                resp_txt = r.text if r else "Nessuna risposta"
                if tentativo < MAX_TENTATIVI:
                    print_log(nome_strumento, f"⚠️ [TENTATIVO {tentativo}/{MAX_TENTATIVI}] Rifiuto API {etichetta} {direzione}: {resp_txt}")
                    time.sleep(3.0)
        except Exception as e:
            if tentativo < MAX_TENTATIVI:
                print_log(nome_strumento, f"⚠️ [TENTATIVO {tentativo}/{MAX_TENTATIVI}] Eccezione Rete su {etichetta} {direzione}: {e}")
                time.sleep(3.0)
            
    print_log(nome_strumento, f"🛑 [TENTATIVI (5)] 5 tentativi per invio ordine a mercato {etichetta} {direzione} non andati a buon fine. Operazione interrotta.")
    attiva_cooldown_operazione("ORDINE_MERCATO", id_op, durata_sec=300)
    return False, None, None

def chiudi_parziale(nome_strumento, dealId, dir_chiusura, size, headers, etichetta="[POSIZIONE]"):
    id_op = f"DEAL_{dealId}"
    if is_operazione_in_cooldown("CHIUSURA", id_op):
        return False

    h = headers.copy()
    h["Version"] = "1"
    h["_method"] = "DELETE"
    size_str = str(int(size)) if float(size).is_integer() else str(size)
    p = {"dealId": dealId, "direction": dir_chiusura, "size": size_str, "orderType": "MARKET"}
    
    MAX_TENTATIVI = 5
    for tentativo in range(1, MAX_TENTATIVI + 1):
        try:
            r = ig_api_request('POST', f"{BASE_URL}/positions/otc", h, payload=p, timeout=10, logger_func=print_log)
            if r and r.status_code == 200:
                deal_ref = r.json().get("dealReference")
                if deal_ref:
                    accettato, confirm_data = verifica_conferma_deal(deal_ref, headers)
                    if not accettato:
                        reason = str(confirm_data)
                        if "POSITION_NOT_FOUND" in reason or "deal-not-found" in reason or "POSITION_NOT_AVAILABLE_TO_CLOSE" in reason:
                            print_log(nome_strumento, f"ℹ️ Chiusura {etichetta} ({dealId}): posizione già chiusa su IG.")
                            attiva_cooldown_operazione("CHIUSURA", id_op, durata_sec=300)
                            rimuovi_deal_trend(None, None, dealId, label=f"{nome_strumento} {etichetta}")
                            return True
                        if tentativo < MAX_TENTATIVI:
                            print_log(nome_strumento, f"⚠️ [TENTATIVO {tentativo}/{MAX_TENTATIVI}] [IG REJECT] Chiusura {etichetta}: {confirm_data}")
                            time.sleep(2.0)
                    else:
                        print_log(nome_strumento, f"✅ Chiusura {etichetta} eseguita con successo.")
                        attiva_cooldown_operazione("CHIUSURA", id_op, durata_sec=300)
                        rimuovi_deal_trend(None, None, dealId, label=f"{nome_strumento} {etichetta}")
                        return True
                else:
                    print_log(nome_strumento, f"✅ Chiusura {etichetta} inviata.")
                    attiva_cooldown_operazione("CHIUSURA", id_op, durata_sec=300)
                    rimuovi_deal_trend(None, None, dealId, label=f"{nome_strumento} {etichetta}")
                    return True
            else:
                resp_txt = r.text if r else "Nessuna risposta"
                if r and r.status_code == 400 and ("deal-not-found" in resp_txt or "POSITION_NOT_FOUND" in resp_txt or "POSITION_NOT_AVAILABLE_TO_CLOSE" in resp_txt):
                    print_log(nome_strumento, f"ℹ️ Chiusura {etichetta} ({dealId}): già liquidata su IG.")
                    attiva_cooldown_operazione("CHIUSURA", id_op, durata_sec=300)
                    rimuovi_deal_trend(None, None, dealId, label=f"{nome_strumento} {etichetta}")
                    return True
                if tentativo < MAX_TENTATIVI:
                    print_log(nome_strumento, f"⚠️ [TENTATIVO {tentativo}/{MAX_TENTATIVI}] Errore Chiusura {etichetta} ({dealId}): {resp_txt}")
                    time.sleep(2.0)
        except Exception as e:
            if tentativo < MAX_TENTATIVI:
                print_log(nome_strumento, f"⚠️ [TENTATIVO {tentativo}/{MAX_TENTATIVI}] Eccezione su Chiusura {etichetta}: {e}")
                time.sleep(2.0)
            
    print_log(nome_strumento, f"🛑 [TENTATIVI (5)] 5 tentativi per chiusura posizione {etichetta} ({dealId}) non andati a buon fine. Operazione interrotta per sicurezza.")
    attiva_cooldown_operazione("CHIUSURA", id_op, durata_sec=600)
    return False

def aggiorna_stop_posizione(deal_id, stop_level, headers, nome_strumento=""):
    """Invia a IG una richiesta PUT per aggiornare o impostare lo Stop Loss reale del deal."""
    url = f"{BASE_URL}/positions/otc/{deal_id}"
    payload = {"stopLevel": str(stop_level)} if stop_level is not None else {"stopLevel": None}
    try:
        r = ig_api_request('PUT', url, headers, payload=payload, timeout=10, logger_func=print_log)
        if r and r.status_code == 200:
            print_log(nome_strumento, f"🛡️ [IG STOP AGGIORNATO] Deal {deal_id}: Stop Loss fissato su IG a {stop_level}")
            return True
        else:
            msg_err = r.text if r else "Nessuna risposta"
            print_log(nome_strumento, f"ℹ️ [IG STOP INFO] Deal {deal_id}: {msg_err}")
            return False
    except Exception as e:
        print_log(nome_strumento, f"⚠️ Eccezione aggiorna_stop_posizione: {e}")
        return False

def filtra_posizioni_trend(pos_list, epic):
    """Filtra le posizioni per epic includendo SOLO ED ESCLUSIVAMENTE quelle registrate e appartenenti a Trend."""
    trend_deals = get_tutti_deal_trend_account(None)
    return [
        p for p in pos_list
        if p.get('market', {}).get('epic') == epic
        and p.get('position', {}).get('dealId') in trend_deals
    ]

def conta_posizioni_aperte_epic(epic, headers):
    """Conta quante posizioni reali appartenenti a TREND sono attualmente aperte su IG per questo epic."""
    try:
        r = ig_api_request("GET", f"{BASE_URL}/positions", headers=headers, timeout=10, logger_func=print_log)
        if r and r.status_code == 200:
            pos = filtra_posizioni_trend(r.json().get('positions', []), epic)
            return len(pos)
    except Exception as e:
        print_log("SISTEMA", f"Errore verifica posizioni IG Trend: {e}")
    return 0

def pulisci_posizioni_epic(nome, epic, headers):
    """Chiude ESCLUSIVAMENTE le posizioni TREND per quell'epic su IG con pacing anti-ingolfamento.
    Non tocca MAI posizioni aperte da Range o manuali."""
    try:
        r = ig_api_request("GET", f"{BASE_URL}/positions", headers=headers, timeout=10, logger_func=print_log)
        if r and r.status_code == 200:
            pos_list = filtra_posizioni_trend(r.json().get('positions', []), epic)
            for p in pos_list:
                pos_info = p.get('position', {})
                dir_c = "SELL" if pos_info.get('direction') == "BUY" else "BUY"
                deal_id = pos_info.get('dealId')
                sz = pos_info.get('dealSize', pos_info.get('size', 1))
                if deal_id:
                    chiudi_parziale(nome, deal_id, dir_c, sz, headers, etichetta="[CLEANUP_TREND]")
                    time.sleep(1.0)
    except Exception as e:
        print_log(nome, f"Errore pulizia reversal Trend: {e}")

# --- STATO MOTORE TREND ---
class StatoMotoreTrend:
    def __init__(self):
        self.motori = {}
        self.carica_stato()

    def carica_stato(self):
        if os.path.exists(STATO_TREND):
            try:
                with open(STATO_TREND, "r") as f:
                    data = json.load(f)
                    # Non ricarichiamo direttamente gli oggetti CoreEngine, li ricostruiremo
            except Exception as e:
                print_log("SISTEMA", f"Errore caricamento stato trend: {e}")
                
    def salva_stato(self):
        # TODO: Serializzare lo stato dei vari CoreEngine (numero trade, fase, etc) per crash recovery
        pass

stato_motore = StatoMotoreTrend()

def get_file_candele(nome, tf):
    clean = nome.replace("/", "_").replace(" ", "_")
    return f"candele_{clean}_{tf}.json"

def is_valid_candele(data, tf=None, check_freshness=True):
    if not data or len(data) < 2:
        return False
    try:
        highs = [float(c.get('highPrice', {}).get('bid', c.get('high', 0))) for c in data if c.get('highPrice', {}).get('bid') or c.get('high')]
        lows = [float(c.get('lowPrice', {}).get('bid', c.get('low', 0))) for c in data if c.get('lowPrice', {}).get('bid') or c.get('low')]
        if not highs or not lows:
            return False
        if (max(highs) - min(lows)) <= 1e-6:
            return False
            
        if tf and tf in TF_MAP:
            expected_min = TF_MAP[tf]
            times = []
            for c in data[:10]:
                st_str = c.get('snapshotTime')
                if st_str:
                    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M:00", "%Y-%m-%d %H:%M:%S"):
                        try:
                            times.append(datetime.datetime.strptime(st_str, fmt))
                            break
                        except Exception:
                            pass
            if len(times) >= 2:
                # Calcola delta tra candele consecutive dello stesso giorno lavorativo (evita weekend e gap session break)
                intra_deltas = []
                for i in range(1, len(times)):
                    if times[i].weekday() == times[i-1].weekday():
                        intra_deltas.append(round((times[i] - times[i-1]).total_seconds() / 60.0))
                if not intra_deltas and len(data) > 10:
                    for i in range(1, min(len(data), 30)):
                        st_a = data[i-1].get('snapshotTime', '')
                        st_b = data[i].get('snapshotTime', '')
                        try:
                            t_a = datetime.datetime.strptime(st_a[:19], "%Y/%m/%d %H:%M:%S")
                            t_b = datetime.datetime.strptime(st_b[:19], "%Y/%m/%d %H:%M:%S")
                            if t_a.weekday() == t_b.weekday():
                                intra_deltas.append(round((t_b - t_a).total_seconds() / 60.0))
                        except Exception:
                            pass
                if intra_deltas:
                    import statistics
                    med = statistics.median(intra_deltas)
                    if expected_min <= 15 and med >= 30:
                        return False
                    if expected_min == 60 and not (50 <= med <= 70):
                        return False
                    if expected_min == 240 and not (200 <= med <= 260):
                        return False
                    if expected_min >= 1440 and med < 720:
                        return False
                else:
                    # Fallback standard solo se non vi sono coppie dello stesso giorno
                    delta_m = round((times[1] - times[0]).total_seconds() / 60.0)
                    if expected_min <= 15 and delta_m >= 30:
                        return False
                    if expected_min == 60 and (delta_m < 30 or delta_m > 3600):
                        return False
                    if expected_min >= 1440 and delta_m < 720:
                        return False
                    
            # Controllo freschezza ultima candela (solo se richiesto esplicitamente)
            if check_freshness and not is_weekend_active():
                st_last = data[-1].get('snapshotTime')
                if st_last:
                    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M:00", "%Y-%m-%d %H:%M:%S"):
                        try:
                            last_dt = datetime.datetime.strptime(st_last, fmt).replace(tzinfo=TZ_ITALIA)
                            age_m = (now_it() - last_dt).total_seconds() / 60.0
                            max_age_tollerata = max(expected_min * 4, 30)
                            if age_m > max_age_tollerata:
                                return False
                            break
                        except Exception:
                            pass
        return True
    except Exception:
        return False

def aggrega_candele_multitf(candele_src, tf_src, tf_dest):
    m_src = TF_MAP.get(tf_src, 5)
    m_dest = TF_MAP.get(tf_dest, 60)
    if m_dest <= m_src:
        return []
    # Raggruppa le candele sorgente in base al boundary esatto del timeframe destinazione
    groups = {}
    for c in candele_src:
        st_str = c.get("snapshotTime")
        if not st_str:
            continue
        dt = None
        for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M:00", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.datetime.strptime(st_str, fmt)
                break
            except Exception:
                pass
        if not dt:
            continue
        offset = 60 if m_dest in (60, 240, 1440) else 0
        min_tot = dt.hour * 60 + dt.minute
        boundary_min = ((min_tot - offset) // m_dest) * m_dest + offset
        base_dt = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        target_dt = base_dt + datetime.timedelta(minutes=boundary_min)
        if m_dest >= 1440:
            target_snap = f"{target_dt.strftime('%Y/%m/%d')} 00:00:00"
        else:
            target_snap = target_dt.strftime("%Y/%m/%d %H:%M:00")
        
        if target_snap not in groups:
            groups[target_snap] = []
        groups[target_snap].append(c)

    res = []
    for snap_key in sorted(groups.keys()):
        chunk = groups[snap_key]
        try:
            o_bid = float(chunk[0].get('openPrice', {}).get('bid', chunk[0].get('open', 0)))
            h_bid = max(float(c.get('highPrice', {}).get('bid', c.get('high', 0))) for c in chunk)
            l_bid = min(float(c.get('lowPrice', {}).get('bid', c.get('low', 0))) for c in chunk)
            c_bid = float(chunk[-1].get('closePrice', {}).get('bid', chunk[-1].get('close', 0)))
            res.append({
                "snapshotTime": snap_key,
                "openPrice": {"bid": o_bid, "ask": o_bid, "lastTraded": None},
                "highPrice": {"bid": h_bid, "ask": h_bid, "lastTraded": None},
                "lowPrice": {"bid": l_bid, "ask": l_bid, "lastTraded": None},
                "closePrice": {"bid": c_bid, "ask": c_bid, "lastTraded": None}
            })
        except Exception:
            pass
    return res

def is_session_break_active(nome, dt=None):
    """
    Ritorna True se lo strumento si trova nella pausa tecnica giornaliera a mercato chiuso (23:00 - 00:00 italiana, Lunedì-Giovedì).
    Applicabile a Spot Gold (COMEX).
    Il venerdì alle 23:00 scatta invece il weekend per tutti (gestito da is_weekend_active).
    """
    if nome not in ("Spot Gold",):
        return False
    ora = dt if dt else now_it()
    # Lunedì (0), Martedì (1), Mercoledì (2), Giovedì (3) dalle 23:00 alle 23:59:59
    if ora.weekday() in (0, 1, 2, 3) and ora.hour == 23:
        return True
    return False

def allinea_candele_live(candele_locali, nome, tf, px_live):
    """Proietta il prezzo live per formare l'ombra della candela ATTUALE, senza inventare i buchi."""
    if not candele_locali or not px_live or not isinstance(px_live, (int, float)):
        return candele_locali
    if is_weekend_active():
        return candele_locali
    now_t = now_it()
    if is_session_break_active(nome, now_t):
        return candele_locali
        
    min_tf = TF_MAP.get(tf, 5)
    offset = 60 if min_tf in (60, 240, 1440) else 0
    min_tot = now_t.hour * 60 + now_t.minute
    boundary_min = ((min_tot - offset) // min_tf) * min_tf + offset
    base_dt = now_t.replace(hour=0, minute=0, second=0, microsecond=0)
    target_dt = base_dt + datetime.timedelta(minutes=boundary_min)
    
    try:
        last_t_str = candele_locali[-1].get("snapshotTime")
        last_dt = datetime.datetime.strptime(last_t_str, "%Y/%m/%d %H:%M:%S").replace(tzinfo=TZ_ITALIA)
    except Exception:
        return candele_locali

    if last_dt >= target_dt:
        return candele_locali
        
    snap_synth = target_dt.strftime("%Y/%m/%d %H:%M:00")
    last_c = candele_locali[-1]
    try:
        prev_close = (last_c['closePrice']['bid'] + last_c['closePrice']['ask']) / 2
    except Exception:
        prev_close = px_live
        
    synth_candle = {
        "snapshotTime": snap_synth,
        "openPrice": {"bid": prev_close, "ask": prev_close, "lastTraded": None},
        "highPrice": {"bid": max(prev_close, px_live), "ask": max(prev_close, px_live), "lastTraded": None},
        "lowPrice": {"bid": min(prev_close, px_live), "ask": min(prev_close, px_live), "lastTraded": None},
        "closePrice": {"bid": px_live, "ask": px_live, "lastTraded": None}
    }
    return list(candele_locali) + [synth_candle]

def carica_candele_locali(nome, tf, px_live=None):
    # Se presente in cache locale in memoria e valida (almeno 55 barre), usa subito la cache senza toccare il disco
    if (nome, tf) in LOCAL_CANDELE_CACHE:
        cached = LOCAL_CANDELE_CACHE[(nome, tf)]
        if len(cached) >= 55 and is_valid_candele(cached, tf, check_freshness=False):
            if px_live and isinstance(px_live, (int, float)):
                return allinea_candele_live(cached, nome, tf, px_live)
            return cached

    clean = nome.replace("/", "_").replace(" ", "_")
    fpath = get_file_candele(nome, tf)
    
    # 1. Controlla prima il file specifico locale
    local_data = []
    if os.path.exists(fpath):
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list) and is_valid_candele(data, tf, check_freshness=False):
                    local_data = data
                    if len(data) >= 55:
                        LOCAL_CANDELE_CACHE[(nome, tf)] = data[-500:] if tf == "HOUR" else data[-60:]
                        if px_live and isinstance(px_live, (int, float)):
                            return allinea_candele_live(data, nome, tf, px_live)
                        return data
        except Exception:
            pass
            
    # 2. Cerca across accounts (se ha almeno 55 barre ed è valido per il tf)
    candidati_dir = []
    for altro in ["FIORDOK_DEMO", "BONGIOLO_DEMO", "DANY_DEMO", "Logs_e_Cache", "."]:
        candidati_dir.extend([
            os.path.join("..", altro),
            os.path.join("/data", altro),
            altro,
            "/data"
        ])
    for cdir in set(candidati_dir):
        alt_path = os.path.join(cdir, f"candele_{clean}_{tf}.json")
        if os.path.exists(alt_path):
            try:
                with open(alt_path, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    if len(d) >= 55 and is_valid_candele(d, tf, check_freshness=False):
                        salva_candele_locali(nome, tf, d)
                        LOCAL_CANDELE_CACHE[(nome, tf)] = d[-500:] if tf == "HOUR" else d[-60:]
                        if px_live and isinstance(px_live, (int, float)):
                            return allinea_candele_live(d, nome, tf, px_live)
                        return d
            except Exception:
                pass

    # 3. Aggregazione da timeframe minori a maggiori
    tf_order = ["MINUTE_5", "MINUTE_15", "HOUR", "HOUR_4", "DAY"]
    for tf_try in tf_order:
        if tf_try == tf or TF_MAP.get(tf_try, 0) >= TF_MAP.get(tf, 0):
            continue
        fname = f"candele_{clean}_{tf_try}.json"
        for altro in ["FIORDOK_DEMO", "BONGIOLO_DEMO", "DANY_DEMO", ".", "Logs_e_Cache"]:
            alt_path = os.path.join("..", altro, fname) if altro != "." else fname
            if os.path.exists(alt_path):
                try:
                    with open(alt_path, "r", encoding="utf-8") as f:
                        d = json.load(f)
                        if is_valid_candele(d, tf_try, check_freshness=False):
                            c_agg = aggrega_candele_multitf(d, tf_try, tf)
                            # Se abbiamo storico locale precedente, FONDILO (merge) invece di sovrascrivere!
                            if local_data:
                                snaps = {c.get("snapshotTime"): c for c in local_data if c.get("snapshotTime")}
                                for c in c_agg:
                                    s = c.get("snapshotTime")
                                    if s:
                                        snaps[s] = c
                                merged = sorted(snaps.values(), key=lambda x: x.get("snapshotTime", ""))[-60:]
                                if len(merged) >= 55 and is_valid_candele(merged, tf, check_freshness=False):
                                    if px_live and isinstance(px_live, (int, float)):
                                        merged = allinea_candele_live(merged, nome, tf, px_live)
                                    salva_candele_locali(nome, tf, merged)
                                    LOCAL_CANDELE_CACHE[(nome, tf)] = merged[-60:]
                                    return merged
                            # Se non c'è storico locale, accetta l'aggregazione SOLO se ha almeno 55 candele!
                            elif len(c_agg) >= 55 and is_valid_candele(c_agg, tf, check_freshness=False):
                                if px_live and isinstance(px_live, (int, float)):
                                    c_agg = allinea_candele_live(c_agg, nome, tf, px_live)
                                salva_candele_locali(nome, tf, c_agg)
                                LOCAL_CANDELE_CACHE[(nome, tf)] = c_agg[-60:]
                                return c_agg
                except Exception:
                    pass

    # 4. Fallback: se local_data esiste (anche se con meno di 55 barre), usalo piuttosto che inventare dati
    if local_data:
        LOCAL_CANDELE_CACHE[(nome, tf)] = local_data[-60:]
        if px_live and isinstance(px_live, (int, float)):
            return allinea_candele_live(local_data, nome, tf, px_live)
        return local_data

    # 5. Ultima ratio: se non c'è dato su disco, non salvare MAI candele piatte che corrompono lo storico
    return []

FILE_QUOTA_IG = "ig_quota_status.json"

def get_remaining_quota_ig():
    for base in [".", ".."]:
        p = os.path.join(base, FILE_QUOTA_IG)
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    q = json.load(f)
                    return q.get("remainingAllowance", 10000)
            except Exception:
                pass
    return 10000

def salva_quota_ig(allowance_dict):
    if not allowance_dict or not isinstance(allowance_dict, dict):
        return
    for base in [".", ".."]:
        p = os.path.join(base, FILE_QUOTA_IG)
        try:
            with open(p, "w", encoding="utf-8") as f:
                json.dump(allowance_dict, f, indent=2)
        except Exception:
            pass

def salva_candele_locali(nome, tf, candele_list):
    clean = nome.replace("/", "_").replace(" ", "_")
    fname = f"candele_{clean}_{tf}.json"
    # REGOLA COMEX: Spot Gold non ha candela H1 alle 23:00
    if tf == "HOUR" and nome in ("Spot Gold",):
        candele_list = [c for c in candele_list if " 23:00:00" not in c.get("snapshotTime", "")]
    max_buf = 500 if tf == "HOUR" else 60
    min_buf = 396 if tf == "HOUR" else 55
    buffer_dati = candele_list[-max_buf:]
    
    target_dirs = [".", "/data", "Logs_e_Cache", "../Logs_e_Cache", "/data/Logs_e_Cache"]
    for acc in ["FIORDOK_DEMO", "DANY_DEMO", "BONGIOLO_DEMO"]:
        target_dirs.extend([f"../{acc}", f"/data/{acc}", acc])
        
    dati_da_salvare = buffer_dati
    for d in set(target_dirs):
        if os.path.exists(d) and os.path.isdir(d):
            dest = os.path.join(d, fname)
            salvataggio_locale = buffer_dati
            if len(buffer_dati) < min_buf and os.path.exists(dest):
                try:
                    with open(dest, "r", encoding="utf-8") as f_ex:
                        ex_list = json.load(f_ex)
                        if isinstance(ex_list, list) and len(ex_list) > len(buffer_dati):
                            snaps = {c.get("snapshotTime"): c for c in ex_list if c.get("snapshotTime")}
                            for c in buffer_dati:
                                s = c.get("snapshotTime")
                                if s:
                                    snaps[s] = c
                            merged = sorted(snaps.values(), key=lambda x: x.get("snapshotTime", ""))[-max_buf:]
                            if len(merged) > len(buffer_dati):
                                salvataggio_locale = merged
                                dati_da_salvare = merged
                except Exception:
                    pass
            try:
                tmp = f"{dest}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(salvataggio_locale, f, indent=2)
                os.replace(tmp, dest)
            except Exception:
                pass
    LOCAL_CANDELE_CACHE[(nome, tf)] = dati_da_salvare[-max_buf:]

# --- FUNZIONI CORE ---
def scarica_candele(epic, timeframe, limit=60, headers=None):
    # REGOLA FERREA: MAI richiedere più di 60 candele per nessun motivo (budget quota IG blindato)
    limit = min(int(limit or 60), 60)
    
    # CIRCUIT BREAKER: se la quota residua nota scende sotto 500 punti, stop chiamate preventivo
    rem_quota = get_remaining_quota_ig()
    if rem_quota < 500:
        print_log("SISTEMA", f"🛑 CIRCUIT BREAKER ATTIVO: Quota residua dati storici IG ({rem_quota}) inferiore a 500. Chiamata bloccata a monte.")
        return "QUOTA_ESAURITA"

    k_candle = (epic, timeframe)
    if is_operazione_in_cooldown("CANDELE", f"{epic}_{timeframe}"):
        return []

    h = headers.copy()
    h["Version"] = "3"
    url = f"{BASE_URL}/prices/{epic}?resolution={timeframe}&max={limit}&pageSize=0"
    try:
        r = ig_api_request("GET", url, headers=h, timeout=12, logger_func=print_log)
        if r is not None and r.status_code == 200:
            CANDLE_FAILURES[k_candle] = 0
            dati = r.json()
            # Tracciamento ufficiale quota IG
            allowance = dati.get("allowance")
            if allowance and isinstance(allowance, dict):
                salva_quota_ig(allowance)
            return dati.get('prices', [])
        elif r is not None and r.status_code == 403 and "historical-data-allowance" in r.text:
            salva_quota_ig({"remainingAllowance": 0, "status": "QUOTA_ESAURITA"})
            return "QUOTA_ESAURITA"
        else:
            CANDLE_FAILURES[k_candle] = CANDLE_FAILURES.get(k_candle, 0) + 1
            if CANDLE_FAILURES[k_candle] >= 5:
                print_log("SISTEMA", f"🛑 [TENTATIVI (5)] 5 tentativi per download candele {epic} ({timeframe}) non andati a buon fine. Pausa 15 minuti.")
                attiva_cooldown_operazione("CANDELE", f"{epic}_{timeframe}", durata_sec=900)
                CANDLE_FAILURES[k_candle] = 0
            else:
                if r is not None:
                    print_log("SISTEMA", f"⚠️ [TENTATIVO {CANDLE_FAILURES[k_candle]}/5] Errore IG fetching prezzi {epic}: {r.status_code} {r.text}")
            return []
    except Exception as e:
        CANDLE_FAILURES[k_candle] = CANDLE_FAILURES.get(k_candle, 0) + 1
        if CANDLE_FAILURES[k_candle] >= 5:
            print_log("SISTEMA", f"🛑 [TENTATIVI (5)] 5 tentativi per download candele {epic} ({timeframe}) non andati a buon fine. Pausa 15 minuti.")
            attiva_cooldown_operazione("CANDELE", f"{epic}_{timeframe}", durata_sec=900)
            CANDLE_FAILURES[k_candle] = 0
        else:
            print_log("SISTEMA", f"⚠️ [TENTATIVO {CANDLE_FAILURES[k_candle]}/5] Errore fetching prezzi {epic}: {e}")
        return []

def carica_memoria_trend_motore():
    if os.path.exists(FILE_MEMORIA):
        try:
            with open(FILE_MEMORIA, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    # Auto-migrazione da FILE_MEMORIA_LEGACY se memoria_trend.json non esiste ancora
    trend_mem = {}
    if os.path.exists(FILE_MEMORIA_LEGACY):
        try:
            with open(FILE_MEMORIA_LEGACY, "r", encoding="utf-8") as f:
                d_old = json.load(f)
            for k, v in d_old.items():
                if v.get("tipo_strategia") == "TREND":
                    trend_mem[k] = v
        except Exception:
            pass
    if trend_mem:
        try:
            tmp_f = f"{FILE_MEMORIA}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
            with open(tmp_f, "w", encoding="utf-8") as f:
                json.dump(trend_mem, f, indent=4)
            os.replace(tmp_f, FILE_MEMORIA)
        except Exception:
            pass
    return trend_mem

def aggiorna_memoria(nome, update_dict):
    try:
        p = carica_memoria_trend_motore()
        if nome in p:
            for k, v in update_dict.items():
                p[nome][k] = v
            tmp_f = f"{FILE_MEMORIA}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
            with open(tmp_f, "w", encoding="utf-8") as f:
                json.dump(p, f, indent=4)
            os.replace(tmp_f, FILE_MEMORIA)
    except Exception:
        pass

RADAR_LAST_ALERT = {} # (nome, tf) -> timestamp

def calcola_kj55_da_candele(candele_list, periods=55):
    """Calcola la mediana Donchian (Max+Min)/2 a 55 periodi sulle candele fornite."""
    if not candele_list:
        return None
    recent = candele_list[-periods:] if len(candele_list) >= periods else candele_list
    valid = []
    for c in recent:
        h = c.get('highPrice', {}).get('bid') or c.get('highPrice', {}).get('ask') or c.get('high')
        l = c.get('lowPrice', {}).get('bid') or c.get('lowPrice', {}).get('ask') or c.get('low')
        if h is not None and l is not None:
            try:
                vh, vl = float(h), float(l)
                if 0 < vh < 1e8 and 0 < vl < 1e8:
                    valid.append((vh, vl))
            except (ValueError, TypeError):
                pass
    min_needed = min(periods, 20)
    if not valid or len(valid) < min_needed:
        return None
    highest = max(v[0] for v in valid)
    lowest = min(v[1] for v in valid)
    return (highest + lowest) / 2.0

def calcola_atr_da_candele(candele_list, periods=21):
    """Calcola l'ATR a 21 periodi (formula standard Wilder). Restituisce il valore in delta prezzo."""
    if not candele_list or len(candele_list) < 2:
        return None
    trs = []
    for i in range(1, len(candele_list)):
        c_curr = candele_list[i]
        c_prev = candele_list[i-1]
        
        def _get_val(c, field):
            p = c.get(field)
            if isinstance(p, dict):
                return p.get('bid') or p.get('mid') or p.get('ask')
            return p
            
        h = _get_val(c_curr, 'highPrice') or c_curr.get('high')
        l = _get_val(c_curr, 'lowPrice') or c_curr.get('low')
        prev_close = _get_val(c_prev, 'closePrice') or c_prev.get('close')
        
        if h is not None and l is not None and prev_close is not None:
            try:
                vh, vl, vpc = float(h), float(l), float(prev_close)
                tr = max(vh - vl, abs(vh - vpc), abs(vl - vpc))
                trs.append(tr)
            except (ValueError, TypeError):
                pass
                
    if len(trs) < min(periods, 10):
        return None
        
    p_eff = min(periods, len(trs))
    atr_wilder = sum(trs[:p_eff]) / float(p_eff)
    for tr in trs[p_eff:]:
        atr_wilder = (atr_wilder * (periods - 1) + tr) / float(periods)
    return atr_wilder

def calcola_hma377_da_candele(candele_list, mult=0.0001):
    """Calcola la Hull Moving Average a 377 periodi su candele H1."""
    if not candele_list or len(candele_list) < 396:
        return None
    closes = []
    for c in candele_list:
        cp = c.get("closePrice")
        if isinstance(cp, dict):
            v = cp.get("bid") or cp.get("mid") or cp.get("ask")
        else:
            v = c.get("close")
        if v is not None:
            try:
                closes.append(float(v))
            except Exception:
                pass
    n = 377
    half_n = 188
    sqrt_n = 19
    req_len = n + sqrt_n
    if len(closes) < req_len:
        return None
        
    denom_half = half_n * (half_n + 1) // 2
    weights_half = list(range(1, half_n + 1))
    denom_full = n * (n + 1) // 2
    weights_full = list(range(1, n + 1))
    
    raw_diffs = []
    for i in range(n, len(closes) + 1):
        window = closes[:i]
        wma_half = sum(v * w for v, w in zip(window[-half_n:], weights_half)) / denom_half
        wma_full = sum(v * w for v, w in zip(window[-n:], weights_full)) / denom_full
        diff = 2.0 * wma_half - wma_full
        raw_diffs.append(diff)
        
    denom_sqrt = sqrt_n * (sqrt_n + 1) // 2
    weights_sqrt = list(range(1, sqrt_n + 1))
    
    hmas = []
    for i in range(sqrt_n, len(raw_diffs) + 1):
        window_diff = raw_diffs[:i]
        hma_val = sum(v * w for v, w in zip(window_diff[-sqrt_n:], weights_sqrt)) / denom_sqrt
        hmas.append(hma_val)
        
    if not hmas:
        return None
    curr = hmas[-1]
    prev = hmas[-2] if len(hmas) > 1 else curr
    d_slope = curr - prev
    tol = mult * 0.1
    slope = "CRESCENTE" if d_slope > tol else ("DECRESCENTE" if d_slope < -tol else "PIATTA")
    last_c = closes[-1]
    pos = "SOPRA" if last_c > curr else ("SOTTO" if last_c < curr else "SU HULL")
    return {
        "hma377": curr,
        "prev_hma377": prev,
        "slope": slope,
        "diff": d_slope,
        "last_close": last_c,
        "pos_vs_hull": pos
    }

HULL_TREND_FILE = "hull_trend.json"

def salva_hull_trend_motore(nome, hull_info):
    """Aggiorna il file hull_trend.json con l'ultimo rilevamento per lo strumento."""
    target_dirs = [".", "/data", "Logs_e_Cache", "../Logs_e_Cache", "/data/Logs_e_Cache"]
    for acc in ["FIORDOK_DEMO", "DANY_DEMO", "BONGIOLO_DEMO"]:
        target_dirs.extend([f"../{acc}", f"/data/{acc}", acc])
    
    dati_hull = {}
    for d in set(target_dirs):
        p = os.path.join(d, HULL_TREND_FILE)
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d_read = json.load(f)
                    if isinstance(d_read, dict) and d_read:
                        dati_hull.update(d_read)
                        break
            except Exception:
                pass
                
    dati_hull[nome] = {
        "hma377": round(hull_info["hma377"], 5),
        "prev_hma377": round(hull_info["prev_hma377"], 5),
        "slope": hull_info["slope"],
        "diff": hull_info["diff"],
        "last_close": hull_info["last_close"],
        "pos_vs_hull": hull_info["pos_vs_hull"],
        "time": now_it().strftime("%Y/%m/%d %H:%M:%S")
    }
    
    for d in set(target_dirs):
        if os.path.exists(d) and os.path.isdir(d):
            dest = os.path.join(d, HULL_TREND_FILE)
            try:
                tmp = f"{dest}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(dati_hull, f, indent=2)
                os.replace(tmp, dest)
            except Exception:
                pass

def is_giorno_festivo_chiuso(dt_o_date) -> bool:
    """Ritorna True nei giorni festivi di chiusura totale mercati (Natale 25/12 e Capodanno 01/01)."""
    if dt_o_date is None:
        return False
    return (dt_o_date.month == 12 and dt_o_date.day == 25) or (dt_o_date.month == 1 and dt_o_date.day == 1)


def garantisce_candele_venerdi_chiuse(prezzi_live=None):
    """
    Safeguard per il fine settimana:
    Se siamo nel weekend (venerdì dalle 23:00 in poi, sabato, o domenica prima della riapertura 21:58),
    verifica che per tutti gli strumenti le candele H4 (21:00) e D1 di venerdì siano chiuse e salvate.
    Se il venerdì era festivo chiuso (Natale/Capodanno), viene trattato come un sabato (nessuna candela generata).
    """
    global LAST_SAFEGUARD_FRIDAY
    ora = now_it()
    wd = ora.weekday()
    is_in_weekend = (wd == 4 and ora.hour >= 23) or (wd == 5) or (wd == 6 and ora.time() < datetime.time(21, 58))
    if not is_in_weekend:
        return

    now_ts = time.time()
    if LAST_SAFEGUARD_FRIDAY and (now_ts - LAST_SAFEGUARD_FRIDAY < 60):
        return
    LAST_SAFEGUARD_FRIDAY = now_ts

    days_back = 0 if wd == 4 else (1 if wd == 5 else 2)
    dt_venerdi = (ora - datetime.timedelta(days=days_back)).date()
    if is_giorno_festivo_chiuso(dt_venerdi):
        return
    str_venerdi = dt_venerdi.strftime("%Y/%m/%d")

    for nome in CONFIG_STRUMENTI:
        try:
            c_h1 = carica_candele_locali(nome, "HOUR")
            if not c_h1:
                continue
            h1_fri = [c for c in c_h1 if c.get("snapshotTime", "")[:10] == str_venerdi]
            if not h1_fri:
                continue

            # 1. Verifica H4 venerdì 21:00
            c_h4 = carica_candele_locali(nome, "HOUR_4")
            h4_snap_target = f"{str_venerdi} 21:00:00"
            has_h4_fri = any(c.get("snapshotTime") == h4_snap_target for c in c_h4)
            if not has_h4_fri:
                h1_for_h4 = [c for c in h1_fri if c.get("snapshotTime", "") >= h4_snap_target]
                if h1_for_h4:
                    o_val = float(h1_for_h4[0]["openPrice"]["bid"])
                    h_val = max(float(c["highPrice"]["bid"]) for c in h1_for_h4)
                    l_val = min(float(c["lowPrice"]["bid"]) for c in h1_for_h4)
                    c_val = float(h1_for_h4[-1]["closePrice"]["bid"])
                    dict_h4 = {
                        "snapshotTime": h4_snap_target,
                        "openPrice": {"bid": o_val, "ask": o_val, "lastTraded": None},
                        "highPrice": {"bid": h_val, "ask": h_val, "lastTraded": None},
                        "lowPrice": {"bid": l_val, "ask": l_val, "lastTraded": None},
                        "closePrice": {"bid": c_val, "ask": c_val, "lastTraded": None}
                    }
                    c_h4.append(dict_h4)
                    if len(c_h4) > 60:
                        c_h4 = c_h4[-60:]
                    salva_candele_locali(nome, "HOUR_4", c_h4)
                    print_log(nome, f"🛡️ [SAFEGUARD] Consolidata candela mancante H4 venerdì 21:00: O={o_val} H={h_val} L={l_val} C={c_val}")

            # 2. Verifica D1 venerdì
            c_d1 = carica_candele_locali(nome, "DAY")
            has_d1_fri = any(c.get("snapshotTime", "")[:10] == str_venerdi for c in c_d1)
            last_fri_h1_close = float(h1_fri[-1]["closePrice"]["bid"])
            need_update_d1 = not has_d1_fri
            if has_d1_fri:
                d1_entry = next(c for c in c_d1 if c.get("snapshotTime", "")[:10] == str_venerdi)
                if abs(float(d1_entry.get("closePrice", {}).get("bid", 0)) - last_fri_h1_close) > 1e-5:
                    need_update_d1 = True

            if need_update_d1:
                o_val = float(h1_fri[0]["openPrice"]["bid"])
                h_val = max(float(c["highPrice"]["bid"]) for c in h1_fri)
                l_val = min(float(c["lowPrice"]["bid"]) for c in h1_fri)
                c_val = last_fri_h1_close
                dict_d1 = {
                    "snapshotTime": f"{str_venerdi} 00:00:00",
                    "openPrice": {"bid": o_val, "ask": o_val, "lastTraded": None},
                    "highPrice": {"bid": h_val, "ask": h_val, "lastTraded": None},
                    "lowPrice": {"bid": l_val, "ask": l_val, "lastTraded": None},
                    "closePrice": {"bid": c_val, "ask": c_val, "lastTraded": None}
                }
                found = False
                for i_d, cd in enumerate(c_d1):
                    if cd.get("snapshotTime", "")[:10] == str_venerdi:
                        c_d1[i_d] = dict_d1
                        found = True
                        break
                if not found:
                    c_d1.append(dict_d1)
                if len(c_d1) > 60:
                    c_d1 = c_d1[-60:]
                salva_candele_locali(nome, "DAY", c_d1)
                print_log(nome, f"🛡️ [SAFEGUARD] Consolidata candela mancante D1 venerdì: O={o_val} H={h_val} L={l_val} C={c_val}")
        except Exception as e_sg:
            pass

def aggiorna_radar_trend(prezzi_live, memoria_attuale):
    """Scansiona tutti gli strumenti sui 3 TF (H1, H4, D1) per calcolare la distanza da KJ55 e inviare alert di prossimità."""
    if not prezzi_live:
        return
    global LAST_RADAR_SCAN
    now_ts = time.time()
    if now_ts - LAST_RADAR_SCAN < 15:
        return
    LAST_RADAR_SCAN = now_ts
    radar_data = {}
    tfs_radar = ["HOUR", "HOUR_4", "DAY"]
    tf_labels = {"HOUR": "H1", "HOUR_4": "H4", "DAY": "D1"}
    
    # Cache certificata dell'ultima candela chiusa (Unica Fonte di Verità condivisa con sottotab KJ55-TK21)
    cache_kj = leggi_cache_ultimi_kj_motore()
    
    for nome, cfg in CONFIG_STRUMENTI.items():
        px = prezzi_live.get(nome)
        if not px or not isinstance(px, (int, float)):
            continue
        mult = cfg.get("moltiplicatore", 0.0001)
        dec = cfg.get("decimali", 2)
        dati_mem = memoria_attuale.get(nome, {})
        is_in_trade = (dati_mem.get("stato") in ("LONG", "SHORT")) and dati_mem.get("attivo", False)
        
        radar_data[nome] = {
            "prezzo": px,
            "in_trade": is_in_trade,
            "direzione_trade": dati_mem.get("direzione", "") if is_in_trade else "",
            "timeframe_trade": format_tf_label(dati_mem.get("timeframe", "HOUR")),
            "timeframes": {}
        }
        
        for tf in tfs_radar:
            lbl = tf_labels[tf]
            # 1. Fonte primaria: valore certificato dell'ultima candela chiusa da cache_ultimi_rilevamenti_kj.json
            riga_cache = cache_kj.get(nome, {}).get(lbl)
            kj_c, tk_c, atr_c = estrai_valori_kj_tk_riga(riga_cache)
            
            if kj_c is not None:
                kj = kj_c
                tk = tk_c
                atr_pips_val = atr_c
            else:
                # 2. Fallback su candele chiuse da disco (RIGOROSAMENTE SENZA px_live)
                candele = carica_candele_locali(nome, tf)
                kj = calcola_kj55_da_candele(candele, periods=55)
                tk = calcola_kj55_da_candele(candele, periods=21)
                atr_tf = calcola_atr_da_candele(candele, periods=21)
                atr_pips_val = (atr_tf / mult) if atr_tf is not None else None

            if kj is not None:
                diff_pts = px - kj
                dist_pips = round(abs(diff_pts) / mult)
                dir_pos = "Possibile Entrata"
                is_vicino = (dist_pips < 20)
                tp_suggerito = max(40, int(round(atr_pips_val / 10.0) * 10)) if atr_pips_val is not None else 40

                radar_data[nome]["timeframes"][lbl] = {
                    "kj": kj,
                    "tk": tk,
                    "atr21": round(atr_pips_val, 1) if atr_pips_val is not None else None,
                    "tp": tp_suggerito,
                    "dist_pips": int(dist_pips),
                    "dir": dir_pos,
                    "vicino": is_vicino
                }
            else:
                tp_suggerito = max(40, int(round(atr_pips_val / 10.0) * 10)) if atr_pips_val is not None else 40
                radar_data[nome]["timeframes"][lbl] = {
                    "kj": None,
                    "tk": None,
                    "atr21": round(atr_pips_val, 1) if atr_pips_val is not None else None,
                    "tp": tp_suggerito,
                    "dist_pips": None,
                    "dir": "-",
                    "vicino": False
                }
        
        # Allineamento automatico continuo di current_kj, current_tk e current_atr21 per il timeframe configurato dello strumento
        tf_conf = dati_mem.get("timeframe", "HOUR")
        lbl_conf = tf_labels.get(tf_conf, "H1")
        kj_conf = radar_data[nome]["timeframes"].get(lbl_conf, {}).get("kj")
        tk_conf = radar_data[nome]["timeframes"].get(lbl_conf, {}).get("tk")
        atr21_conf = radar_data[nome]["timeframes"].get(lbl_conf, {}).get("atr21")
        if kj_conf is not None and (dati_mem.get("current_kj") != kj_conf or dati_mem.get("current_tk") != tk_conf or dati_mem.get("current_atr21") != atr21_conf):
            aggiorna_memoria(nome, {"current_kj": kj_conf, "current_tk": tk_conf, "current_atr21": atr21_conf})
            dati_mem["current_kj"] = kj_conf
            dati_mem["current_tk"] = tk_conf
            dati_mem["current_atr21"] = atr21_conf
                
    ts_radar = now_it().strftime("%d/%m/%Y %H:%M:%S")
    try:
        tmp_r = f"radar_trend.json.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
        with open(tmp_r, "w", encoding="utf-8") as f_r:
            json.dump({"radar_trend": radar_data, "radar_trend_ts": ts_radar}, f_r, indent=4)
        os.replace(tmp_r, "radar_trend.json")
    except Exception:
        pass

def _is_consecutive_candle(prev_snap, cur_snap, max_gap_sec):
    try:
        dt_p = datetime.datetime.strptime(str(prev_snap)[:19], "%Y/%m/%d %H:%M:%S")
        dt_c = datetime.datetime.strptime(str(cur_snap)[:19], "%Y/%m/%d %H:%M:%S")
        return 0 < (dt_c - dt_p).total_seconds() <= max_gap_sec
    except Exception:
        return True


def aggiorna_candele_live_globale(prezzi_live, prezzi_bid_ask=None):
    """
    Costruttore continuo di candele OHLC da tick streaming IG a ZERO chiamate API.
    Aggiorna in tempo reale M5, H1, H4 e D1 per TUTTI i 10 strumenti in CONFIG_STRUMENTI,
    anche quando gli strumenti sono spenti, FLAT o in RANGE, mantenendo i file sempre
    freschi, continui e privi di buchi temporali.
    Ritorna un dizionario di candele appena chiuse nel ciclo: {(nome, tf): closed_candle_dict}
    """
    if not prezzi_live or is_weekend_active():
        return {}

    now_t = now_it()
    min_tot = now_t.hour * 60 + now_t.minute
    candele_chiuse = {}
    is_venerdi_23 = (now_t.weekday() == 4 and now_t.hour == 23)
    is_festivo_chiuso = is_giorno_festivo_chiuso(now_t)
    
    for nome, cfg in CONFIG_STRUMENTI.items():
        live_px = prezzi_live.get(nome)
        if not live_px or not isinstance(live_px, (int, float)):
            continue

        mkt_status = None
        if isinstance(prezzi_bid_ask, dict):
            raw_st = (prezzi_bid_ask.get(nome) or {}).get("status")
            if raw_st:
                mkt_status = str(raw_st).strip().upper()
        is_mkt_closed = is_festivo_chiuso or (mkt_status is not None and mkt_status != "TRADEABLE")
            
        for tf in ["HOUR", "HOUR_4", "DAY"]:
            # Se per questo strumento e timeframe la chiusura anticipata del venerdì sera è già avvenuta, salta
            if is_venerdi_23 and (nome, tf, now_t.date()) in FRIDAY_23_CLOSED_DONE:
                continue

            min_tf = TF_MAP.get(tf, 60)
            # REGOLA FERREA H4: Chiusure rigorosamente alle 01:00, 05:00, 09:00, 13:00, 17:00, 21:00 ora italiana
            offset = 60 if min_tf in (60, 240, 1440) else 0
            boundary_min = ((min_tot - offset) // min_tf) * min_tf + offset
            base_dt = now_t.replace(hour=0, minute=0, second=0, microsecond=0)
            curr_dt = base_dt + datetime.timedelta(minutes=boundary_min)
            curr_snap = curr_dt.strftime("%Y/%m/%d %H:%M:00")
            
            # CHIUSURA WEEKEND VENERDÌ 23:00:
            # Alle 23:00 del venerdì i mercati chiudono. Le candele H4 (delle 21:00) e D1 (del venerdì)
            # devono chiudersi alle 23:00 come se fosse l'01:00 di sabato mattina.
            if is_venerdi_23 and tf in ("HOUR_4", "DAY"):
                curr_snap = f"{base_dt.strftime('%Y/%m/%d')} 23:00:00"

            # REGOLA APERTURA DOMENICA E CHIUSURA 01:00 LUNEDÌ (FOREX, GOLD):
            # - Forex apre domenica alle 22:00: 3 candele H1 (22:00, 23:00, 00:00).
            # - Gold apre lunedì alle 00:00: 1 candela H1 (00:00).
            # - All'01:00 di lunedì scatta la chiusura per TUTTI gli 11 strumenti:
            #   * H4 chiude aggregando le prime ore (Forex 3h: 22:00-01:00, Gold 1h: 00:00-01:00).
            #   * D1 chiude con data di DOMENICA (per Forex aggrega le 3h, per Gold aggrega l'ora 00:00-01:00).
            # - Dalle 01:00 di lunedì parte la candela D1 del Lunedì per tutti.
            
            tracker = LIVE_OHLC_TRACKER.get((nome, tf))
            if not tracker:
                # Durante la chiusura del venerdì, festivi o mercato IG non TRADEABLE non aprire tracker
                if is_venerdi_23 or is_mkt_closed:
                    continue
                # Durante la pausa tecnica (23:00-00:00) per Spot Gold non aprire tracker H1
                if tf == "HOUR" and is_session_break_active(nome, now_t):
                    continue

                init_open = live_px
                init_high = live_px
                init_low = live_px
                
                c_loc = carica_candele_locali(nome, tf)
                if c_loc:
                    last_c = c_loc[-1]
                    if tf == "HOUR":
                        is_after_break = (nome in ("Spot Gold",) and " 00:00:00" in curr_snap)
                        is_after_weekend = (now_t.weekday() == 6 and now_t.hour == 22) or (now_t.weekday() == 0 and now_t.hour == 0)
                        is_cont = _is_consecutive_candle(last_c.get("snapshotTime"), curr_snap, 5400)
                        if not is_after_break and not is_after_weekend and is_cont and last_c.get("closePrice"):
                            try:
                                prev_close = float(last_c["closePrice"]["bid"])
                                init_open = prev_close
                                init_high = max(prev_close, live_px)
                                init_low = min(prev_close, live_px)
                            except Exception:
                                pass
                    elif tf == "HOUR_4":
                        try:
                            c_h1 = carica_candele_locali(nome, "HOUR")
                            h1_in_h4 = [c for c in c_h1 if c.get("snapshotTime") and curr_snap <= c["snapshotTime"]]
                            if h1_in_h4:
                                init_open = float(h1_in_h4[0]["openPrice"]["bid"])
                                init_high = max(max(float(c["highPrice"]["bid"]) for c in h1_in_h4), live_px)
                                init_low = min(min(float(c["lowPrice"]["bid"]) for c in h1_in_h4), live_px)
                            elif last_c.get("closePrice") and _is_consecutive_candle(last_c.get("snapshotTime"), curr_snap, 18000):
                                init_open = float(last_c["closePrice"]["bid"])
                                init_high = max(init_open, live_px)
                                init_low = min(init_open, live_px)
                        except Exception:
                            pass
                    elif tf == "DAY":
                        try:
                            c_h1 = carica_candele_locali(nome, "HOUR")
                            h1_today = [c for c in c_h1 if c.get("snapshotTime") and curr_snap[:10] in c["snapshotTime"]]
                            if h1_today:
                                init_open = float(h1_today[0]["openPrice"]["bid"])
                                init_high = max(max(float(c["highPrice"]["bid"]) for c in h1_today), live_px)
                                init_low = min(min(float(c["lowPrice"]["bid"]) for c in h1_today), live_px)
                            elif last_c.get("closePrice") and _is_consecutive_candle(last_c.get("snapshotTime"), curr_snap, 93600):
                                init_open = float(last_c["closePrice"]["bid"])
                                init_high = max(init_open, live_px)
                                init_low = min(init_open, live_px)
                        except Exception:
                            pass

                LIVE_OHLC_TRACKER[(nome, tf)] = {
                    "snap": curr_snap,
                    "open": init_open,
                    "high": init_high,
                    "low": init_low,
                    "close": live_px
                }
                salva_live_tracker()
            elif tracker["snap"] != curr_snap:
                # Candela conclusa al passaggio del boundary!
                closed_snap = tracker["snap"]

                # Evita di salvare candele di giorni festivi (25/12, 01/01) o barre completamente piatte chiuse durante mercato fermo
                is_closed_snap_festivo = ("/12/25 " in str(closed_snap) or "/01/01 " in str(closed_snap))
                is_tracker_flat = float(tracker.get("high", 0.0) or 0.0) <= float(tracker.get("low", 0.0) or 0.0)
                if is_closed_snap_festivo or (is_mkt_closed and is_tracker_flat):
                    LIVE_OHLC_TRACKER.pop((nome, tf), None)
                    salva_live_tracker()
                    continue

                # REGOLA COMEX: Spot Gold non ha candela H1 alle 23:00
                # Scarta la candela fake e reimposta il tracker sulla nuova candela (es. 00:00)
                if tf == "HOUR" and nome in ("Spot Gold",) and " 23:00:00" in closed_snap and not is_venerdi_23:
                    LIVE_OHLC_TRACKER[(nome, tf)] = {
                        "snap": curr_snap,
                        "open": live_px,
                        "high": live_px,
                        "low": live_px,
                        "close": live_px
                    }
                    salva_live_tracker()
                    continue

                closed_candle_dict = {
                    "snapshotTime": closed_snap,
                    "openPrice": {"bid": tracker["open"], "ask": tracker["open"], "lastTraded": None},
                    "highPrice": {"bid": tracker["high"], "ask": tracker["high"], "lastTraded": None},
                    "lowPrice": {"bid": tracker["low"], "ask": tracker["low"], "lastTraded": None},
                    "closePrice": {"bid": tracker["close"], "ask": tracker["close"], "lastTraded": None}
                }
                
                # Certificazione dell'Open per H1: verifica continuità assoluta rispetto alla chiusura precedente
                if tf == "HOUR":
                    is_after_break = (nome in ("Spot Gold",) and " 00:00:00" in closed_snap)
                    is_after_weekend = (now_t.weekday() == 6 and now_t.hour == 22) or (now_t.weekday() == 0 and now_t.hour == 0)
                    try:
                        c_prev_all = carica_candele_locali(nome, "HOUR")
                        prior_c = [c for c in c_prev_all if c.get("snapshotTime") and c["snapshotTime"] < closed_snap]
                        if prior_c and not is_after_break and not is_after_weekend and _is_consecutive_candle(prior_c[-1].get("snapshotTime"), closed_snap, 5400):
                            certified_open = float(prior_c[-1]["closePrice"]["bid"])
                            closed_candle_dict["openPrice"] = {"bid": certified_open, "ask": certified_open, "lastTraded": None}
                            closed_candle_dict["highPrice"]["bid"] = max(closed_candle_dict["highPrice"]["bid"], certified_open)
                            closed_candle_dict["highPrice"]["ask"] = closed_candle_dict["highPrice"]["bid"]
                            closed_candle_dict["lowPrice"]["bid"] = min(closed_candle_dict["lowPrice"]["bid"], certified_open)
                            closed_candle_dict["lowPrice"]["ask"] = closed_candle_dict["lowPrice"]["bid"]
                    except Exception:
                        pass

                # Arricchimento per HOUR_4: unisci e consolida con le candele H1 orarie già chiuse
                if tf == "HOUR_4":
                    try:
                        c_h1 = carica_candele_locali(nome, "HOUR")
                        h1_match = [c for c in c_h1 if c.get("snapshotTime") and closed_snap <= c["snapshotTime"] < curr_snap]
                        if h1_match:
                            o_val = float(h1_match[0]["openPrice"]["bid"])
                            h_val = max(max(float(c["highPrice"]["bid"]) for c in h1_match), tracker["high"])
                            l_val = min(min(float(c["lowPrice"]["bid"]) for c in h1_match), tracker["low"])
                            c_val = float(h1_match[-1]["closePrice"]["bid"]) if h1_match[-1].get("closePrice") else tracker["close"]
                            closed_candle_dict["openPrice"] = {"bid": o_val, "ask": o_val, "lastTraded": None}
                            closed_candle_dict["highPrice"] = {"bid": h_val, "ask": h_val, "lastTraded": None}
                            closed_candle_dict["lowPrice"] = {"bid": l_val, "ask": l_val, "lastTraded": None}
                            closed_candle_dict["closePrice"] = {"bid": c_val, "ask": c_val, "lastTraded": None}
                    except Exception:
                        pass

                # Arricchimento per DAY: unisci e consolida con le candele H1 orarie del giorno
                elif tf == "DAY":
                    try:
                        c_h1 = carica_candele_locali(nome, "HOUR")
                        h1_match = [c for c in c_h1 if c.get("snapshotTime") and closed_snap <= c["snapshotTime"] < curr_snap]
                        if h1_match:
                            o_val = float(h1_match[0]["openPrice"]["bid"])
                            h_val = max(max(float(c["highPrice"]["bid"]) for c in h1_match), tracker["high"])
                            l_val = min(min(float(c["lowPrice"]["bid"]) for c in h1_match), tracker["low"])
                            c_val = float(h1_match[-1]["closePrice"]["bid"]) if h1_match[-1].get("closePrice") else tracker["close"]
                            closed_candle_dict["openPrice"] = {"bid": o_val, "ask": o_val, "lastTraded": None}
                            closed_candle_dict["highPrice"] = {"bid": h_val, "ask": h_val, "lastTraded": None}
                            closed_candle_dict["lowPrice"] = {"bid": l_val, "ask": l_val, "lastTraded": None}
                            closed_candle_dict["closePrice"] = {"bid": c_val, "ask": c_val, "lastTraded": None}
                            closed_candle_dict["snapshotTime"] = f"{closed_snap[:10]} 00:00:00"
                    except Exception:
                        pass

                # Reset tracker per la nuova candela (o memorizzazione chiusura weekend / mercato chiuso)
                if is_venerdi_23:
                    FRIDAY_23_CLOSED_DONE.add((nome, tf, now_t.date()))
                    LIVE_OHLC_TRACKER.pop((nome, tf), None)
                elif is_mkt_closed:
                    LIVE_OHLC_TRACKER.pop((nome, tf), None)
                else:
                    new_open = float(closed_candle_dict["closePrice"]["bid"])
                    LIVE_OHLC_TRACKER[(nome, tf)] = {
                        "snap": curr_snap,
                        "open": new_open,
                        "high": max(new_open, live_px),
                        "low": min(new_open, live_px),
                        "close": live_px
                    }
                salva_live_tracker()
                
                # Aggiornamento storico locale (FIFO: mantieni sempre ultime 60 candele, aggiornando se già presente)
                c_loc = carica_candele_locali(nome, tf)
                target_snap_c = closed_candle_dict["snapshotTime"]
                found_idx = None
                for idx, c in enumerate(c_loc):
                    st = c.get("snapshotTime", "")
                    if st == target_snap_c or (tf == "DAY" and st[:10] == target_snap_c[:10]):
                        found_idx = idx
                        break
                if found_idx is not None:
                    c_loc[found_idx] = closed_candle_dict
                else:
                    c_loc.append(closed_candle_dict)
                max_c = 500 if tf == "HOUR" else 60
                if len(c_loc) > max_c:
                    c_loc = c_loc[-max_c:]
                salva_candele_locali(nome, tf, c_loc)
                
                tf_lbl = "H4" if tf == "HOUR_4" else ("H1" if tf == "HOUR" else "D1")
                dec = CONFIG_STRUMENTI.get(nome, {}).get("decimali", 2)
                kj_agg = calcola_kj55_da_candele(c_loc, periods=55)
                tk_agg = calcola_kj55_da_candele(c_loc, periods=21)
                atr_agg = calcola_atr_da_candele(c_loc, periods=21)
                atr_str = ""
                if atr_agg is not None:
                    mult_strum = CONFIG_STRUMENTI.get(nome, {}).get("moltiplicatore", 0.0001)
                    atr_pips = atr_agg / mult_strum
                    atr_str = f" | ATR21: {int(round(atr_pips))}"

                kj_tk_str = ""
                if kj_agg is not None and tk_agg is not None:
                    kj_tk_str = f" | KJ: {kj_agg:.{dec}f} TK: {tk_agg:.{dec}f}"
                elif kj_agg is not None:
                    kj_tk_str = f" | KJ: {kj_agg:.{dec}f}"
                elif tk_agg is not None:
                    kj_tk_str = f" | TK: {tk_agg:.{dec}f}"
                
                o_val = closed_candle_dict['openPrice']['bid']
                h_val = closed_candle_dict['highPrice']['bid']
                l_val = closed_candle_dict['lowPrice']['bid']
                c_val = closed_candle_dict['closePrice']['bid']
                riga_log_candela = f"🕯️[{tf_lbl}]  {now_t.strftime('%H:%M')} | O: {o_val:.{dec}f} H: {h_val:.{dec}f} L: {l_val:.{dec}f} C: {c_val:.{dec}f}{atr_str}{kj_tk_str}"
                print_log(nome, riga_log_candela)
                candele_chiuse[(nome, tf)] = closed_candle_dict
                try:
                    riga_persistente = f"[{now_t.strftime('%H:%M:%S')}] [{nome}] {riga_log_candela}"
                    aggiorna_cache_ultimo_kj_motore(nome, tf_lbl, riga_persistente)
                except Exception:
                    pass
                if tf == "HOUR":
                    try:
                        mult_strum = CONFIG_STRUMENTI.get(nome, {}).get("moltiplicatore", 0.0001)
                        h_res = calcola_hma377_da_candele(c_loc, mult=mult_strum)
                        if h_res:
                            hma_v = h_res.get("hma377")
                            sl_v = h_res.get("slope")
                            arr = "▲" if sl_v == "CRESCENTE" else ("▼" if sl_v == "DECRESCENTE" else "")
                            ps_v = h_res.get("pos_vs_hull")
                            riga_hull_log = f"🌊[H1]  HULL 377: {hma_v:.{dec}f} | Pendenza: {sl_v} {arr} | Prezzo: {ps_v}"
                            print_log(nome, riga_hull_log)
                            salva_hull_trend_motore(nome, h_res)
                    except Exception:
                        pass

            else:
                # Se siamo in session break per Gold o mercato chiuso/festivo, non tracciare tick a mercato fermo
                if is_mkt_closed or (tf == "HOUR" and is_session_break_active(nome, now_t)):
                    continue
                # Aggiorna candela in corso
                tracker["high"] = max(tracker["high"], live_px)
                tracker["low"] = min(tracker["low"], live_px)
                tracker["close"] = live_px
                
    global LAST_TRACKER_SAVE
    t_now = time.time()
    if t_now - LAST_TRACKER_SAVE > 15:
        salva_live_tracker()
        LAST_TRACKER_SAVE = t_now

    return candele_chiuse

def format_tf_label(tf_val):
    tf_s = str(tf_val or "").upper()
    if tf_s in ("MINUTE_5", "M5"):
        return "M5"
    elif tf_s in ("MINUTE_15", "M15"):
        return "M15"
    elif tf_s in ("MINUTE_30", "M30"):
        return "M30"
    elif tf_s in ("HOUR", "HOUR_1", "H1"):
        return "H1"
    elif tf_s in ("HOUR_4", "H4"):
        return "H4"
    elif tf_s.startswith("MINUTE_"):
        return f"M{tf_s.replace('MINUTE_', '')}"
    elif tf_s.startswith("HOUR_"):
        return f"H{tf_s.replace('HOUR_', '')}"
    return tf_s if tf_s else "H1"

def _af_state_dict(engine):
    """Restituisce i campi Anti-Frullo correnti dell'Engine da persistere in memoria."""
    return {
        "af_level": int(getattr(engine, "af_level", 0) or 0),
        "af_box_low": getattr(engine, "af_box_low", None),
        "af_box_high": getattr(engine, "af_box_high", None),
        "af_box_kj_ref": getattr(engine, "af_box_kj_ref", None),
        "af_flat_candles": int(getattr(engine, "af_flat_candles", 0) or 0),
        "af_escape_candles": int(getattr(engine, "af_escape_candles", 0) or 0),
        "af_probe_active": bool(getattr(engine, "af_probe_active", False)),
        "af_entry_stop_price": getattr(engine, "af_entry_stop_price", None),
        "af_entry_stop_kind": getattr(engine, "af_entry_stop_kind", None),
        "core_candles_elapsed": int(getattr(engine, "core_candles_elapsed", 0) or 0),
    }


def _sync_af_state_from_mem(engine, dati, dir_sync="FLAT"):
    """Ripristina esclusivamente lo stato Anti-Frullo e paracadute iniziale da memoria_trend.json."""
    engine.af_level = int(dati.get("af_level", 0) or 0)
    engine.af_box_low = dati.get("af_box_low")
    engine.af_box_high = dati.get("af_box_high")
    engine.af_box_kj_ref = dati.get("af_box_kj_ref")
    engine.af_flat_candles = int(dati.get("af_flat_candles", 0) or 0)
    engine.af_escape_candles = int(dati.get("af_escape_candles", 0) or 0)
    engine.af_probe_active = bool(dati.get("af_probe_active", False))
    raw_af_sl = dati.get("af_entry_stop_price")
    if engine._is_af_entry_stop_valid(raw_af_sl, dir_sync):
        engine.af_entry_stop_price = raw_af_sl
        raw_kind = dati.get("af_entry_stop_kind")
        if raw_kind in ("af", "gold_cap"):
            engine.af_entry_stop_kind = raw_kind
        else:
            engine.af_entry_stop_kind = "af" if (engine.af_level > 0 or engine.af_probe_active) else ("gold_cap" if engine._is_gold_h1() else "af")
    else:
        engine.af_entry_stop_price = None
        engine.af_entry_stop_kind = None


def _riallinea_engine_da_candele(engine, candele_locali, is_candle_just_closed=False):
    """Riallinea storico candele, TK21/KJ55 in RAM e riferimento Core (KJ/TK) al timeframe corrente."""
    if not candele_locali:
        if engine.current_direction not in ("LONG", "SHORT") or not engine.pm.get_all_core_positions():
            engine.core_ref_line = "KJ"
            engine.core_ref_value = None
        return engine.current_tk, engine.current_kj
    subset = candele_locali[:-1] if (is_candle_just_closed and len(candele_locali) > 1) else candele_locali
    storic_candles = _raw_candele_to_objs(subset[-100:])
    if storic_candles:
        engine.seed_history(storic_candles)
        tk_calc = engine._calculate_donchian(engine.config.get("tk_periods", 21))
        kj_calc = engine._calculate_donchian(engine.config.get("kj_periods", 55))
        if tk_calc is not None:
            engine.current_tk = tk_calc
        if kj_calc is not None:
            engine.current_kj = kj_calc
    if engine.current_direction in ("LONG", "SHORT") and engine.pm.get_all_core_positions():
        ref_l, ref_v = engine._get_core_reference()
        engine.core_ref_line = ref_l
        engine.core_ref_value = ref_v
    else:
        engine.core_ref_line = "KJ"
        engine.core_ref_value = None
    return engine.current_tk, engine.current_kj


def _sync_engine_state_from_mem(engine, dati, stato_default="FLAT"):
    """Ripristina posizioni Core/Incrementi e stato Anti-Frullo da memoria_trend.json."""
    pos_core = dati.get("posizioni_core", [])
    pos_incr = dati.get("posizioni_incr", [])
    stato_corrente = dati.get("stato", stato_default)
    for idx_c, c_d in enumerate(pos_core):
        dir_pos = c_d.get("direction", stato_corrente)
        if idx_c == 0:
            pos = engine.pm.open_core(c_d.get("entry", 0), c_d.get("size", 1), dir_pos)
            pos.ticket = c_d.get("ticket")
            pos.opened_at = c_d.get("opened_at", 0)
        else:
            engine.pm.add_core_leg(
                c_d.get("entry", 0), c_d.get("size", 1), dir_pos,
                ticket=c_d.get("ticket"), opened_at=c_d.get("opened_at", 0)
            )
    for i_d in pos_incr:
        dir_pos = i_d.get("direction", stato_corrente)
        pos = engine.pm.open_increment(
            i_d.get("entry", 0),
            i_d.get("size", 1),
            dir_pos,
            ticket=i_d.get("ticket"),
            highest_price=i_d.get("highest_price"),
            lowest_price=i_d.get("lowest_price"),
            be_active=i_d.get("be_active", False),
            sl_price=i_d.get("sl_price")
        )
        pos.ticket = i_d.get("ticket")
    engine.trailing_sl_incr = dati.get("trailing_sl_incr")
    engine.trailing_sl_core = dati.get("trailing_sl_core")
    engine.signal_candle_active = dati.get("signal_candle_active", False)
    engine.signal_stop_price = dati.get("signal_stop_price")
    engine.signal_candle_tk_active = dati.get("signal_candle_tk_active", False)
    engine.signal_stop_price_tk = dati.get("signal_stop_price_tk")
    engine.current_tk = dati.get("current_tk")
    engine.current_kj = dati.get("current_kj")
    dir_sync = engine.current_direction if getattr(engine, "current_direction", "FLAT") in ("LONG", "SHORT") else stato_corrente
    if dir_sync in ("LONG", "SHORT") and pos_core:
        ref_l_sync, ref_v_sync = engine._get_core_reference()
        engine.core_ref_line = ref_l_sync
        engine.core_ref_value = ref_v_sync
    else:
        engine.core_ref_line = "KJ"
        engine.core_ref_value = None
    _sync_af_state_from_mem(engine, dati, dir_sync)
    raw_cce = dati.get("core_candles_elapsed")
    engine.core_candles_elapsed = int(raw_cce) if raw_cce is not None else (3 if (dir_sync in ("LONG", "SHORT") and pos_core) else 0)


def processa_eventi_engine(nome, engine, events, epic, valuta, size_i, headers, dec, auto_restart, dati):
    if not events:
        # Persisti sempre eventuali variazioni dello stato Anti-Frullo in FLAT (es. af_flat_candles o decadimento Box)
        af_cur = _af_state_dict(engine)
        af_changed = any(dati.get(k) != v for k, v in af_cur.items())
        if af_changed:
            af_up = dict(af_cur)
            prev_lvl = int(dati.get("af_level", 0) or 0)
            if prev_lvl >= 1 and af_cur["af_level"] == 0:
                ora_af = now_it().strftime("%d/%m %H:%M:%S")
                msg_decad = "📦 Anti-Frullo: sbloccato (KJ fuori Box/oltre soglia, limite candele FLAT o prezzo scappato per 2 candele) -> ritorno a Livello 0 normale."
                print_log(nome, msg_decad)
                storico_af = list(dati.get("storico_wip_trend", []))
                storico_af.append(f"[{ora_af}] {msg_decad}")
                af_up["storico_wip_trend"] = storico_af[-30:]
                dati["storico_wip_trend"] = af_up["storico_wip_trend"]
            aggiorna_memoria(nome, af_up)
            dati.update(af_up)
        return
    storico = dati.get("storico_wip_trend", [])
    ha_fatto_eventi = False
    tf_label = format_tf_label(dati.get("timeframe") or (engine.config.get("timeframe") if engine else "H1"))
    has_auto_start = any(e.get('type') == 'auto_start' for e in events)
    core_close_summary = None
    
    # Processiamo prima le chiusure e poi gli avvii/incrementi per garantire la sequenza logica corretta
    ordinati_events = sorted(events, key=lambda x: 0 if x.get('type') in ('core_closed', 'increment_closed', 'fifo_close', 'increments_cleared', 'tp_increment', 'reversal') else 1)
    
    for ev in ordinati_events:
        tipo = ev['type']
        ora_str = now_it().strftime("%d/%m %H:%M:%S")
        
        if tipo == 'auto_start':
            dir_auto = ev['direction']
            
            # --- SIGILLO DI SICUREZZA: ZERO POSIZIONI RESIDUE PRIMA DELLA NUOVA CORE ---
            pos_residue = conta_posizioni_aperte_epic(epic, headers)
            if pos_residue > 0:
                print_log(nome, f"🛑 [BLOCCO AUTO-RESTART] Rilevate {pos_residue} posizioni ancora aperte su IG! Pulizia obbligatoria prima della nuova Core...")
                pulisci_posizioni_epic(nome, epic, headers)
                time.sleep(1.0)
                pos_residue_2 = conta_posizioni_aperte_epic(epic, headers)
                if pos_residue_2 > 0:
                    print_log(nome, f"🚨 [BLOCCO REVERSAL] Core {dir_auto} annullata: {pos_residue_2} posizioni ancora bloccate su IG!")
                    invia_notifica(f"🚨 BLOCCO REVERSAL {tf_label}", f"[{nome}] Trovate {pos_residue_2} posizioni residue non chiuse su IG. Auto-Restart bloccato per sicurezza.", "sos")
                    engine.clear_positions_to_flat(keep_anti_frullo=True)
                    aggiorna_memoria(nome, {
                        "stato": "FLAT", "direzione": "", "posizioni_core": [], "posizioni_incr": [],
                        "trailing_sl_core": None, "trailing_sl_incr": None,
                        "signal_candle_active": False, "signal_stop_price": None,
                        "signal_candle_tk_active": False, "signal_stop_price_tk": None,
                        "bancomat_sl": None, **_af_state_dict(engine),
                    })
                    continue

            size_auto = ev.get('size', size_i)
            ok, real_lvl, deal_id = invia_ordine_mercato(nome, epic, valuta, dir_auto, size_auto, headers, dec, etichetta="[CORE AUTO-RESTART]")
            if ok:
                entry_px = real_lvl if real_lvl else ev['price']
                if engine.pm.core_position:
                    engine.pm.core_position.entry_price = entry_px
                    engine.pm.core_position.ticket = deal_id
                is_af_ev = bool(ev.get("is_probe") or ev.get("reason") == "anti_frullo_box_breakout")
                init_sl, init_kind = engine.compute_initial_entry_stop(entry_px, dir_auto, is_af=is_af_ev)
                engine.af_entry_stop_price = init_sl
                engine.af_entry_stop_kind = init_kind
                af_tag = ""
                if ev.get("is_probe"):
                    af_tag = f" [Sonda {size_auto:g}c]"
                elif ev.get("reason") == "anti_frullo_box_breakout":
                    af_tag = f" [Box Breakout {size_auto:g}c]"
                
                if core_close_summary:
                    msg = f"{core_close_summary} 🔄 Reverse {dir_auto}{af_tag} a {entry_px:.{dec}f}"
                    print_log(nome, msg)
                    body_rev = f"[{nome}] Reverse {dir_auto}{af_tag} a {entry_px:.{dec}f} (Chiusura prec.{pnl_str})"
                    invia_notifica(f"🔄 STP&REV {tf_label}", body_rev, "arrows_counterclockwise")
                else:
                    msg = f"🚀 Restart {dir_auto}{af_tag} a {entry_px:.{dec}f}"
                    print_log(nome, msg)
                    body_restart = f"[{nome}] {dir_auto}{af_tag} a {entry_px:.{dec}f}"
                    invia_notifica(f"🚀 RESTART {tf_label}", body_restart, "rocket")
                storico.append(f"[{ora_str}] {msg}")
                ha_fatto_eventi = True
                aggiorna_memoria(nome, {"stato": dir_auto, "direzione": dir_auto})
            else:
                engine.clear_positions_to_flat(keep_anti_frullo=True)
                aggiorna_memoria(nome, {
                    "stato": "FLAT", "direzione": "", "posizioni_core": [], "posizioni_incr": [],
                    "trailing_sl_core": None, "trailing_sl_incr": None,
                    "signal_candle_active": False, "signal_stop_price": None,
                    "signal_candle_tk_active": False, "signal_stop_price_tk": None,
                    **_af_state_dict(engine),
                })
                print_log(nome, "⚠️ Fallito Restart Core.")
                if core_close_summary:
                    print_log(nome, f"{core_close_summary} ➡️ FLAT")
                    body_fail = f"[{nome}] Core ({sz}){pnl_str} ➡️ FLAT"
                    invia_notifica(f"🛑 STOP KJ {tf_label}", body_fail, "warning")

        elif tipo == 'probe_promote':
            dir_pr = ev['direction']
            add_sz = ev.get('add_size', 0)
            leg_pos = ev.get('position')
            if add_sz and add_sz > 0:
                ok_pr, real_lvl_pr, deal_id_pr = invia_ordine_mercato(nome, epic, valuta, dir_pr, add_sz, headers, dec, etichetta="[PROMO SONDA]")
                if ok_pr and leg_pos is not None:
                    entry_pr = real_lvl_pr if real_lvl_pr else ev.get('price', 0)
                    leg_pos.entry_price = entry_pr
                    leg_pos.ticket = deal_id_pr
                    msg_pr = f"🚀 Promozione Sonda ➡️ Core Piena (+{add_sz:g}c -> {ev.get('target_size', size_i):g}c) a {entry_pr:.{dec}f}"
                    print_log(nome, msg_pr)
                    invia_notifica(f"🚀 PROMO SONDA {tf_label}", f"[{nome}] {msg_pr}", "rocket")
                    storico.append(f"[{ora_str}] {msg_pr}")
                    ha_fatto_eventi = True
                else:
                    if leg_pos in engine.pm.core_extra_positions:
                        engine.pm.core_extra_positions.remove(leg_pos)
                    engine.af_probe_active = True
                    engine.af_level = max(1, int(dati.get("af_level", 1) or 1))
                    engine.af_box_low = dati.get("af_box_low")
                    engine.af_box_high = dati.get("af_box_high")
                    engine.af_box_kj_ref = dati.get("af_box_kj_ref")

        elif tipo == 'af_entry_stop_cleared':
            if ev.get("entry_stop_kind") == "gold_cap":
                msg_clr = "🛡️ Conferma Trend: paracadute iniziale Cap Gold H1 sganciato (Core su KJ55 & Candela Segnale)."
            else:
                msg_clr = "🛡️ Conferma Trend: paracadute iniziale d'ingresso sganciato (Core su KJ55 & Candela Segnale)."
            print_log(nome, msg_clr)
            storico.append(f"[{ora_str}] {msg_clr}")
            ha_fatto_eventi = True
        
        elif tipo == 'increment_opened':
            dir_incr = ev['direction']
            pos = ev['position']
            ok, real_lvl, deal_id = invia_ordine_mercato(nome, epic, valuta, dir_incr, pos.size, headers, dec, etichetta="[INCREMENTO]")
            if ok:
                pos.entry_price = real_lvl if real_lvl else ev['price']
                pos.ticket = deal_id
                msg = f"➕ Open Incr {dir_incr} a {pos.entry_price:.{dec}f}"
                print_log(nome, msg)
                body_incr = f"[{nome}] {dir_incr} a {pos.entry_price:.{dec}f} (size {pos.size})"
                invia_notifica(f"➕ OPEN INCR {tf_label}", body_incr, "heavy_plus_sign")
                storico.append(f"[{ora_str}] {msg}")
                ha_fatto_eventi = True
            else:
                engine.pm.increments.remove(pos)
                
        elif tipo in ('core_closed', 'increment_closed', 'fifo_close', 'increments_cleared', 'tp_increment'):
            deal_id = ev.get('ticket')
            extra_legs = ev.get('extra_legs', []) if tipo == 'core_closed' else []
            if deal_id:
                dir_chiusura = "SELL" if ev['direction'] == "LONG" else "BUY"
                sz = ev.get('size', size_i)
                sz_close_main = ev.get('main_size', sz) if tipo == 'core_closed' else sz
                is_bancomat = (ev.get('reason') == 'bancomat')
                etichetta_tag = "[TP_INCR]" if tipo == 'tp_increment' else ("[BANCOMAT]" if is_bancomat else f"[{tipo.upper()}]")
                chiuso_ok = chiudi_parziale(nome, deal_id, dir_chiusura, sz_close_main, headers, etichetta=etichetta_tag)
                if chiuso_ok and extra_legs:
                    for lg in extra_legs:
                        l_id = lg.get('ticket')
                        if l_id:
                            l_dir = "SELL" if lg.get('direction', ev['direction']) == "LONG" else "BUY"
                            chiudi_parziale(nome, l_id, l_dir, lg.get('size', 1), headers, etichetta="[CORE_PROMO]")
                if not chiuso_ok:
                    print_log(nome, f"⚠️ Chiusura {etichetta_tag} su IG non riuscita (o in cooldown) per deal {deal_id}. Notifica sospesa.")
                    continue
                
                raw_diff = ev.get('pnl', 0)
                c_cfg = CONFIG_STRUMENTI.get(nome, {})
                mult = c_cfg.get("moltiplicatore", 1)
                valore_punto = c_cfg.get("valore_punto", 1)
                valuta_c = c_cfg.get("valuta", "USD")
                
                prezzi_live = {}
                try:
                    if os.path.exists(STATO_SISTEMA):
                        with open(STATO_SISTEMA, "r") as f_st:
                            prezzi_live = json.load(f_st).get("prezzi_live", {})
                except Exception:
                    pass
                
                rate = get_eur_rate(valuta_c, prezzi_live)
                pnl_eur = (raw_diff / mult) * valore_punto * rate
                pnl_str = f" [PnL: {pnl_eur:+.0f} €]"
                
                close_px = ev.get('price') or ev.get('exit_price') or prezzi_live.get(nome)
                px_str = f" a {close_px:.{dec}f}" if (close_px is not None and isinstance(close_px, (int, float))) else ""
                
                # Se la Core viene chiusa per Reversal / Stop Kijun, unifica in un unico messaggio telegrafico
                reversal_ev = next((e for e in events if e.get('type') == 'reversal'), None)
                if tipo == 'core_closed' and reversal_ev:
                    r_reason = reversal_ev.get("reason", "")
                    if "tp_kj_extension" in r_reason:
                        dist_p = reversal_ev.get("dist_kj_pips", 100)
                        tag_motivo = f"TP Estensione KJ (+{dist_p}p)"
                        tag_title = "TP ESTENSIONE KJ"
                    elif "trailing" in r_reason or "live_stop_trailing_core" in r_reason or "close_below_trailing_sl_core" in r_reason or "close_above_trailing_sl_core" in r_reason:
                        tag_motivo = "Trailing Core H1"
                        tag_title = "TRAILING CORE H1"
                    elif "live_stop_tk_break_min" in r_reason:
                        buf_p = reversal_ev.get("buffer_pips", 5)
                        tag_motivo = f"Stop TK21 (Break Min -{buf_p}p)"
                        tag_title = "STOP TK21 (BREAK MIN)"
                    elif "live_stop_tk_break_max" in r_reason:
                        buf_p = reversal_ev.get("buffer_pips", 5)
                        tag_motivo = f"Stop TK21 (Break Max +{buf_p}p)"
                        tag_title = "STOP TK21 (BREAK MAX)"
                    elif "live_stop_tk" in r_reason:
                        par_p = reversal_ev.get("paracadute_pips")
                        tag_motivo = f"Paracadute TK21 ({par_p}p)" if par_p else "Paracadute TK21"
                        tag_title = "PARACADUTE TK21"
                    elif "live_stop_kj_break_min" in r_reason:
                        buf_p = reversal_ev.get("buffer_pips", 5)
                        tag_motivo = f"Stop KJ55 (Break Min -{buf_p}p)"
                        tag_title = "STOP KJ55 (BREAK MIN)"
                    elif "live_stop_kj_break_max" in r_reason:
                        buf_p = reversal_ev.get("buffer_pips", 5)
                        tag_motivo = f"Stop KJ55 (Break Max +{buf_p}p)"
                        tag_title = "STOP KJ55 (BREAK MAX)"
                    elif "live_stop_entry_cap" in r_reason:
                        par_p = reversal_ev.get("paracadute_pips")
                        cap_p = reversal_ev.get("cap_pips", 15)
                        tag_motivo = f"Paracadute Cap {cap_p}p (KJ+{par_p}p)" if par_p is not None else f"Paracadute Cap {cap_p}p"
                        tag_title = f"PARACADUTE CAP {cap_p}P"
                    elif "live_stop_entry_af" in r_reason:
                        par_p = reversal_ev.get("paracadute_pips")
                        tag_motivo = f"Paracadute Iniziale AF ({par_p}p)" if par_p else "Paracadute Iniziale AF"
                        tag_title = "PARACADUTE INIZIALE AF"
                    elif "live_stop" in r_reason:
                        par_p = reversal_ev.get("paracadute_pips")
                        tag_motivo = f"Paracadute KJ55 ({par_p}p)" if par_p else "Paracadute KJ55"
                        tag_title = "PARACADUTE KJ55"
                    else:
                        tag_motivo = "Stop Trend"
                        tag_title = "STOP TREND"
                    core_close_summary = f"🛑 {tag_motivo} ({sz}){pnl_str}"
                    msg = f"🛑 {tag_motivo}: Close Core ({sz}){px_str}{pnl_str} ➡️ FLAT"
                    if not has_auto_start:
                        print_log(nome, msg)
                        body_close_core = f"[{nome}] Close Core ({sz}){px_str}{pnl_str} ➡️ FLAT"
                        invia_notifica(f"🛑 {tag_title} {tf_label}", body_close_core, "warning")
                elif tipo == 'tp_increment':
                    tp_p = ev.get('tp_pips', 20)
                    msg = f"🎯 TP Incr (+{tp_p}p) ({sz}){px_str}{pnl_str}"
                    print_log(nome, msg)
                    body_tp = f"[{nome}] Target (+{tp_p}p){px_str} (size {sz}){pnl_str}"
                    invia_notifica(f"🎯 TP INCR {tf_label}", body_tp, "dart")
                elif is_bancomat:
                    msg = f"💰 Bancomat ({sz}){px_str}{pnl_str}"
                    print_log(nome, msg)
                    body_banc = f"[{nome}] Incasso{px_str} (size {sz}){pnl_str}"
                    invia_notifica(f"💰 BANCOMAT {tf_label}", body_banc, "moneybag")
                elif tipo == 'fifo_close':
                    msg = f"➖ FIFO Incr ({sz}){px_str}{pnl_str}"
                    print_log(nome, msg)
                    body_fifo = f"[{nome}] Uscita FIFO{px_str} (size {sz}){pnl_str}"
                    invia_notifica(f"➖ FIFO INCR {tf_label}", body_fifo, "heavy_minus_sign")
                elif tipo == 'increment_closed':
                    r_inc = ev.get("reason", "")
                    if r_inc == "be_increment":
                        tag_inc = "BE Incr"
                        tag_title = "BE INCR"
                        ico = "shield"
                    elif r_inc == "trailing_increment":
                        tag_inc = "Trailing Incr"
                        tag_title = "TRAILING INCR"
                        ico = "chart_with_upwards_trend"
                    else:
                        tag_inc = "Close Incr"
                        tag_title = "CLOSE INCR"
                        ico = "heavy_minus_sign"
                    msg = f"➖ {tag_inc} ({sz}){px_str}{pnl_str}"
                    print_log(nome, msg)
                    body_inc = f"[{nome}] Uscita{px_str} (size {sz}){pnl_str}"
                    invia_notifica(f"➖ {tag_title} {tf_label}", body_inc, ico)
                elif tipo == 'increments_cleared':
                    r_incr = ev.get("reason", "")
                    if not r_incr:
                        inc_ev = next((e for e in events if e.get('type') == 'increments_cleared' and e.get('reason')), None)
                        if inc_ev:
                            r_incr = inc_ev.get('reason', '')
                    if "break_min" in r_incr:
                        buf_p = ev.get("buffer_pips") or (inc_ev.get("buffer_pips") if inc_ev else None) or 5
                        tag_tk = f"Stop TK (Break Min -{buf_p}p)"
                        title_tk = "STOP TK (BREAK MIN)"
                    elif "break_max" in r_incr:
                        buf_p = ev.get("buffer_pips") or (inc_ev.get("buffer_pips") if inc_ev else None) or 5
                        tag_tk = f"Stop TK (Break Max +{buf_p}p)"
                        title_tk = "STOP TK (BREAK MAX)"
                    elif "live_stop_tk" in r_incr:
                        par_p = ev.get("paracadute_pips") or (inc_ev.get("paracadute_pips") if inc_ev else None)
                        tag_tk = f"Paracadute TK ({par_p}p)" if par_p else "Paracadute TK"
                        title_tk = "PARACADUTE TK"
                    elif "trailing" in r_incr:
                        tag_tk = "Trailing TK"
                        title_tk = "TRAILING TK"
                    else:
                        tag_tk = "Stop TK"
                        title_tk = "STOP TK"
                    msg = f"🛑 {tag_tk}: Close Incr ({sz}){px_str}{pnl_str}"
                    print_log(nome, msg)
                    body_tk = f"[{nome}] Close Incr ({sz}){px_str}{pnl_str}"
                    invia_notifica(f"🛑 {title_tk} {tf_label}", body_tk, "heavy_minus_sign")
                else:
                    msg = f"➖ Close Core ({sz}){px_str}{pnl_str}"
                    print_log(nome, msg)
                    body_core_def = f"[{nome}] Uscita{px_str} (size {sz}){pnl_str}"
                    invia_notifica(f"➖ CLOSE CORE {tf_label}", body_core_def, "heavy_minus_sign")
                storico.append(f"[{ora_str}] {msg}")
                ha_fatto_eventi = True
                try:
                    from trend_trades_manager import salva_trade_chiuso_trend
                    clean_reason = re.sub(r"\[PnL:.*?\]", "", msg).strip().replace("➡️ FLAT", "").strip()
                    salva_trade_chiuso_trend(
                        conto=NOME_CONTO,
                        trade_dict={
                            "time_close": now_it().strftime("%Y-%m-%d %H:%M:%S"),
                            "instrument": nome,
                            "direction": ev.get("direction") or getattr(engine, "current_direction", "FLAT"),
                            "contracts": float(sz),
                            "open_price": float(ev.get("entry_price", 0.0) or 0.0),
                            "close_price": float(close_px) if (close_px is not None and isinstance(close_px, (int, float))) else 0.0,
                            "pnl_eur": round(float(pnl_eur), 2),
                            "deal_id": deal_id or "--",
                            "reason": clean_reason
                        }
                    )
                except Exception as e_save_trend:
                    print_log(nome, f"⚠️ Errore salvataggio storico trend: {e_save_trend}")
        
        elif tipo == 'signal_candle_kj':
            dir_s = ev.get('direction')
            stop_px = ev.get('stop_price')
            c_ext = ev.get('candle_low') if dir_s == "LONG" else ev.get('candle_high')
            ext_lbl = "Minimo" if dir_s == "LONG" else "Massimo"
            buf_p = ev.get('buffer_pips', 5)
            sign_str = f"-{buf_p}p" if dir_s == "LONG" else f"+{buf_p}p"
            msg_sig = f"⚠️ Candela chiusa oltre KJ. Candela Segnale attiva: Stop confermato a {stop_px:.{dec}f} ({ext_lbl} {c_ext:.{dec}f} {sign_str})"
            print_log(nome, msg_sig)
            storico.append(f"[{ora_str}] {msg_sig}")
            ha_fatto_eventi = True

        elif tipo == 'signal_candle_tk':
            dir_s = ev.get('direction')
            stop_px = ev.get('stop_price')
            c_ext = ev.get('candle_low') if dir_s == "LONG" else ev.get('candle_high')
            ext_lbl = "Minimo" if dir_s == "LONG" else "Massimo"
            buf_p = ev.get('buffer_pips', 5)
            sign_str = f"-{buf_p}p" if dir_s == "LONG" else f"+{buf_p}p"
            msg_sig = f"⚠️ Candela chiusa oltre TK. Candela Segnale TK attiva: Stop incrementi a {stop_px:.{dec}f} ({ext_lbl} {c_ext:.{dec}f} {sign_str})"
            print_log(nome, msg_sig)
            storico.append(f"[{ora_str}] {msg_sig}")
            ha_fatto_eventi = True

        elif tipo == 'increment_be_activated':
            sz = ev.get('size', size_i)
            be_px = ev.get('sl_price')
            be_p = ev.get('be_pips', 15)
            px_str = f" a {be_px:.{dec}f}" if (be_px is not None and isinstance(be_px, (int, float))) else ""
            msg = f"🛡️ BE Incr (+{be_p}p) ({sz}) protetto{px_str}"
            print_log(nome, msg)
            body_be = f"[{nome}] Protetto{px_str} (+{be_p}p, size {sz})"
            invia_notifica(f"🛡️ BE INCR {tf_label}", body_be, "shield")
            storico.append(f"[{ora_str}] {msg}")
            ha_fatto_eventi = True

        elif tipo == 'trailing_core_updated':
            stop_lvl = ev.get('stop_level')
            dist_p = ev.get('dist_kj_pips', 0)
            trail_p = ev.get('trail_pips', 30)
            px_str = f" a {stop_lvl:.{dec}f}" if (stop_lvl is not None and isinstance(stop_lvl, (int, float))) else ""
            msg_ts = f"🎯 Trailing Core {tf_label} ({trail_p}p) impostato{px_str} (Distanza KJ: {dist_p:.1f}p)"
            print_log(nome, msg_ts)
            body_trail = f"[{nome}] Stop{px_str} (+{trail_p}p | Dist. KJ: {dist_p:.1f}p)"
            invia_notifica(f"🎯 TRAILING CORE {tf_label}", body_trail, "dart")
            storico.append(f"[{ora_str}] {msg_ts}")
            ha_fatto_eventi = True
            aggiorna_memoria(nome, {"trailing_sl_core": stop_lvl})

            # Fissa / Rettifica Stop Loss reale su server IG se Core ha dealId
            if engine.pm.core_position and engine.pm.core_position.ticket:
                deal_id_core = engine.pm.core_position.ticket
                aggiorna_stop_posizione(deal_id_core, formatta_numero(stop_lvl, dec), headers, nome_strumento=nome)

            # Uniforma lo Stop Loss reale su IG anche per gli incrementi se TS Core è più protettivo
            dir_tr = engine.current_direction
            for inc in engine.pm.increments:
                if inc.ticket:
                    aggiorna_stop = False
                    if getattr(inc, 'sl_price', None) is None:
                        aggiorna_stop = True
                    elif dir_tr == "SHORT" and stop_lvl < inc.sl_price:
                        aggiorna_stop = True
                    elif dir_tr == "LONG" and stop_lvl > inc.sl_price:
                        aggiorna_stop = True
                    if aggiorna_stop:
                        aggiorna_stop_posizione(inc.ticket, formatta_numero(stop_lvl, dec), headers, nome_strumento=nome)

        elif tipo == 'trailing_core_cleared':
            dist_p = ev.get('dist_kj_pips', 0)
            msg_ts = f"🔄 Trailing Core {tf_label} DISATTIVATO: Prezzo in zona Kijun ({dist_p:.1f}p <= 40p). Core affidata a Kijun naturale."
            print_log(nome, msg_ts)
            body_trail = f"[{nome}] Prezzo in zona Kijun ({dist_p:.1f}p <= 40p). TS Core rimosso, gestione a Kijun naturale."
            invia_notifica(f"🔄 TS CORE RESET {tf_label}", body_trail, "arrows_counterclockwise")
            storico.append(f"[{ora_str}] {msg_ts}")
            ha_fatto_eventi = True
            aggiorna_memoria(nome, {"trailing_sl_core": None})
            if engine.pm.core_position and engine.pm.core_position.ticket:
                aggiorna_stop_posizione(engine.pm.core_position.ticket, None, headers, nome_strumento=nome)

        elif tipo == 'reversal':
            new_d = ev.get("new_direction", "FLAT")
            reason_str = ev.get("reason", "")
            has_core_in_events = any(e.get('type') == 'core_closed' for e in events)
            
            # Se la Core è già stata registrata con il relativo motivo e passaggio a FLAT, evitiamo il doppio messaggio
            if not has_core_in_events and not has_auto_start:
                if "tp_kj_extension" in reason_str:
                    dist_p = ev.get("dist_kj_pips", 100)
                    tag_motivo = f"TP Estensione KJ (+{dist_p}p)"
                elif "trailing" in reason_str or "live_stop_trailing_core" in reason_str or "close_below_trailing_sl_core" in reason_str or "close_above_trailing_sl_core" in reason_str:
                    tag_motivo = f"Trailing Core {tf_label}"
                elif "break_min" in reason_str:
                    buf_p = ev.get("buffer_pips", 5)
                    tag_motivo = f"Stop KJ (Break Min -{buf_p}p)"
                elif "break_max" in reason_str:
                    buf_p = ev.get("buffer_pips", 5)
                    tag_motivo = f"Stop KJ (Break Max +{buf_p}p)"
                elif "live_stop_entry_cap" in reason_str:
                    par_p = ev.get("paracadute_pips")
                    cap_p = ev.get("cap_pips", 15)
                    tag_motivo = f"Paracadute Cap {cap_p}p (KJ+{par_p}p)" if par_p is not None else f"Paracadute Cap {cap_p}p"
                elif "live_stop_entry_af" in reason_str:
                    par_p = ev.get("paracadute_pips")
                    tag_motivo = f"Paracadute Iniziale AF ({par_p}p)" if par_p else "Paracadute Iniziale AF"
                elif "live_stop" in reason_str:
                    par_p = ev.get("paracadute_pips")
                    tag_motivo = f"Paracadute KJ ({par_p}p)" if par_p else "Paracadute KJ"
                else:
                    tag_motivo = "Stop KJ"
                msg = f"🛑 {tag_motivo} ➡️ {new_d}"
                print_log(nome, msg)
                body_rev_direct = f"[{nome}] Stop KJ ➡️ {new_d}"
                invia_notifica(f"🛑 REVERSAL {tf_label}", body_rev_direct, "warning")
                storico.append(f"[{ora_str}] {msg}")
                ha_fatto_eventi = True
                
            pulisci_posizioni_epic(nome, epic, headers)
            if not auto_restart:
                engine.reset()
                aggiorna_memoria(nome, {"attivo": False, "stato": "FLAT", "direzione": "", "posizioni_core": [], "posizioni_incr": [], "trailing_sl_incr": None, "trailing_sl_core": None, "signal_candle_active": False, "signal_stop_price": None, "signal_candle_tk_active": False, "signal_stop_price_tk": None, "core_ref_line": "KJ", "core_ref_value": None, **_af_state_dict(engine)})
                print_log(nome, "💤 Auto-Restart disattivato. Macchina spenta.")
            else:
                aggiorna_memoria(nome, {"stato": "FLAT", "direzione": "", "posizioni_core": [], "posizioni_incr": [], "trailing_sl_incr": None, "trailing_sl_core": None, "signal_candle_active": False, "signal_stop_price": None, "signal_candle_tk_active": False, "signal_stop_price_tk": None, "core_ref_line": "KJ", "core_ref_value": None, **_af_state_dict(engine)})
            
    # Salvataggio posizioni aggiornate
    if engine.is_running:
        core_dict = [p.to_dict() for p in engine.pm.get_all_core_positions()]
        incr_dict = [p.to_dict() for p in engine.pm.increments]
        update_data = {
            "posizioni_core": core_dict, 
            "posizioni_incr": incr_dict,
            "trailing_sl_incr": engine.trailing_sl_incr,
            "trailing_sl_core": engine.trailing_sl_core,
            "signal_candle_active": getattr(engine, "signal_candle_active", False),
            "signal_stop_price": getattr(engine, "signal_stop_price", None),
            "signal_candle_tk_active": getattr(engine, "signal_candle_tk_active", False),
            "signal_stop_price_tk": getattr(engine, "signal_stop_price_tk", None),
            "core_ref_line": getattr(engine, "core_ref_line", "KJ"),
            "core_ref_value": getattr(engine, "core_ref_value", None),
            **_af_state_dict(engine)
        }

        if ha_fatto_eventi:
            if len(storico) > 30: storico = storico[-30:]
            update_data["storico_wip_trend"] = storico
        aggiorna_memoria(nome, update_data)
    elif events and not auto_restart:
        update_data_off = {
            "posizioni_core": [], "posizioni_incr": [], 
            "trailing_sl_incr": None, "trailing_sl_core": None,
            "signal_candle_active": False, "signal_stop_price": None,
            "signal_candle_tk_active": False, "signal_stop_price_tk": None,
            "core_ref_line": "KJ", "core_ref_value": None,
            **_af_state_dict(engine)
        }
        if ha_fatto_eventi:
            if len(storico) > 30: storico = storico[-30:]
            update_data_off["storico_wip_trend"] = storico
        aggiorna_memoria(nome, update_data_off)

def is_rollover_active():
    """
    Ritorna True se siamo nella finestra di Rollover notturno / apertura domenica:
    - Domenica sera: 21:58 - 23:59:59 (weekday 6)
    - Lun-Gio sera: 22:45 - 23:59:59 (weekday 0, 1, 2, 3)
    - Lun-Ven notte: 00:00 - 00:14:59 (weekday 0, 1, 2, 3, 4)
    - Venerdì sera: 22:45 - 23:00:59 (weekday 4, freeze operatività prima del weekend)
    """
    ora = now_it()
    t = ora.time()
    wd = ora.weekday()
    if wd == 6 and (datetime.time(21, 58) <= t <= datetime.time(23, 59, 59)):
        return True
    if wd in (0, 1, 2, 3) and (datetime.time(22, 45) <= t <= datetime.time(23, 59, 59)):
        return True
    if wd in (0, 1, 2, 3, 4) and (datetime.time(0, 0) <= t <= datetime.time(0, 14, 59)):
        return True
    if wd == 4 and (datetime.time(22, 45) <= t <= datetime.time(23, 0, 59)):
        return True
    return False

def is_weekend_active():
    """
    Ritorna True se siamo nel weekend a mercati chiusi:
    - Venerdì sera dalle 23:01 in poi (weekday 4, t >= 23:01, lasciando registrare la candela delle 23:00)
    - Sabato tutto il giorno (weekday 5)
    - Domenica fino alle 21:57:59 (weekday 6, t < 21:58)
    (Dalle 21:58 di domenica subentra la Pausa Rollover fino alle 00:15 di lunedì; i mercati aprono alle 22:00 e le candele vengono memorizzate regolarmente).
    """
    ora = now_it()
    t = ora.time()
    wd = ora.weekday()
    if wd == 4 and t >= datetime.time(23, 1):
        return True
    if wd == 5:
        return True
    if wd == 6 and t < datetime.time(21, 58):
        return True
    return False

OMBRA_ENGINES = {}

def _ombra_pnl_eur(camp, raw_diff, prezzi_live):
    nome = camp.get("nome", "")
    c_cfg = CONFIG_STRUMENTI.get(nome, {})
    mult = float(c_cfg.get("moltiplicatore", 1) or 1)
    valore_punto = float(c_cfg.get("valore_punto", 1) or 1)
    valuta_c = c_cfg.get("valuta", "EUR")
    rate = float(get_eur_rate(valuta_c, prezzi_live) or 1.0)
    return round((float(raw_diff or 0) / mult) * valore_punto * rate, 2)


def _formatta_motivo_chiusura_ombra(r_reason: str, buf_p: int = 5, paracadute_p: int = None) -> str:
    r = str(r_reason or "")
    if "live_stop_entry_cap" in r:
        return f"Paracadute Cap 15p (KJ+{paracadute_p}p)" if paracadute_p is not None else "Paracadute Cap 15p"
    if "live_stop_entry_af" in r:
        return f"Paracadute Iniziale AF ({paracadute_p}p)" if paracadute_p is not None else "Paracadute Iniziale AF"
    if "live_stop_tk_break_min" in r:
        return f"Stop TK21 (Break Min -{buf_p}p)"
    if "live_stop_tk_break_max" in r:
        return f"Stop TK21 (Break Max +{buf_p}p)"
    if "live_stop_tk" in r:
        return f"Paracadute TK21 ({paracadute_p}p)" if paracadute_p else "Paracadute TK21"
    if "live_stop_kj_break_min" in r:
        return f"Stop KJ55 (Break Min -{buf_p}p)"
    if "live_stop_kj_break_max" in r:
        return f"Stop KJ55 (Break Max +{buf_p}p)"
    if "live_stop_kj" in r:
        return f"Paracadute KJ55 ({paracadute_p}p)" if paracadute_p else "Paracadute KJ55"
    if "tp_kj_extension" in r:
        return "TP Estensione KJ55"
    return "Stop Core"


def processa_eventi_ombra(oid, camp, engine, events, prezzi_live, dec, tf):
    """Elabora gli eventi CoreEngine di una campagna Ombra senza alcuna chiamata IG."""
    nome = camp.get("nome", "")
    ora_str = now_it().strftime("%d/%m %H:%M:%S")
    tf_label = format_tf_label(tf)
    storico = camp.setdefault("storico", [])

    core_closed_ev = None
    core_pnl_eur = 0.0
    core_close_px = None
    rev_reason = ""
    cleared_ev = next((e for e in (events or []) if e.get("type") == "increments_cleared" and e.get("reason")), None)
    cleared_reason = cleared_ev.get("reason", "") if cleared_ev else ""

    for ev in (events or []):
        tipo = ev.get("type")
        if tipo == "increment_opened":
            dir_incr = ev.get("direction", camp.get("direzione", "LONG"))
            pos = ev.get("position")
            if pos is not None:
                pos.ticket = f"{oid}_INC_{uuid.uuid4().hex[:6].upper()}"
                msg = f"➕ Ombra Open Incr {dir_incr} ({pos.size:g}) @ {pos.entry_price:.{dec}f}"
                storico.append(f"[{ora_str}] {msg}")
                print_log(nome, f"[OMBRA {tf_label}] {msg}")
        elif tipo == "increment_be_activated":
            sl_p = ev.get("sl_price", 0)
            sz_i = ev.get("size", "")
            msg = f"🛡️ Ombra BE Incr ({sz_i}) -> SL {sl_p:.{dec}f}"
            storico.append(f"[{ora_str}] {msg}")
            print_log(nome, f"[OMBRA {tf_label}] {msg}")
        elif tipo in ("tp_increment", "fifo_close", "increment_closed"):
            pnl_eur = _ombra_pnl_eur(camp, ev.get("pnl", 0), prezzi_live)
            camp["pnl_realizzato_inc_eur"] = round(float(camp.get("pnl_realizzato_inc_eur", 0) or 0) + pnl_eur, 2)
            close_px = ev.get("price") or ev.get("exit_price") or prezzi_live.get(nome)
            px_str = f" @ {float(close_px):.{dec}f}" if isinstance(close_px, (int, float)) else ""
            sz_i = ev.get("size", "")
            r_inc = ev.get("reason", "") or cleared_reason
            buf_p_om = (cleared_ev.get("buffer_pips") if cleared_ev else None) or 5
            par_p_om = cleared_ev.get("paracadute_pips") if cleared_ev else None
            if tipo == "tp_increment":
                tag = f"🎯 Ombra TP Incr (+{ev.get('tp_pips', 0)}p)"
            elif r_inc == "bancomat":
                tag = "💰 Ombra Bancomat"
            elif tipo == "fifo_close":
                tag = "➖ Ombra FIFO Incr"
            elif r_inc == "be_increment":
                tag = "🛡️ Ombra BE Incr"
            elif r_inc == "trailing_increment":
                tag = "🎯 Ombra Trail Incr"
            elif "break_min" in r_inc:
                tag = f"🛑 Ombra Stop TK21 (Break Min -{buf_p_om}p)"
            elif "break_max" in r_inc:
                tag = f"🛑 Ombra Stop TK21 (Break Max +{buf_p_om}p)"
            elif "live_stop_tk" in r_inc:
                tag = f"🛑 Ombra Paracadute TK21 ({par_p_om}p)" if par_p_om else "🛑 Ombra Paracadute TK21"
            else:
                tag = "🛑 Ombra Close Incr"

            t_inc = ev.get("ticket")
            entry_inc = None
            for p_cl in reversed(getattr(engine.pm, "closed_positions", []) or []):
                if t_inc and getattr(p_cl, "ticket", None) == t_inc:
                    entry_inc = getattr(p_cl, "entry_price", None)
                    break

            inc_chiusi = list(camp.get("incrementi_chiusi", []))
            inc_chiusi.append({
                "ticket": t_inc,
                "direction": ev.get("direction", camp.get("direzione", "LONG")),
                "size": float(sz_i) if sz_i != "" else 0.0,
                "entry": float(entry_inc) if entry_inc is not None else None,
                "close": float(close_px) if isinstance(close_px, (int, float)) else None,
                "pnl_eur": pnl_eur,
                "motivo": tag,
                "ora": ora_str,
            })
            camp["incrementi_chiusi"] = inc_chiusi[-50:]

            msg = f"{tag} ({sz_i}){px_str} [{pnl_eur:+.2f} €]"
            storico.append(f"[{ora_str}] {msg}")
            print_log(nome, f"[OMBRA {tf_label}] {msg}")
        elif tipo in ("signal_candle_kj", "signal_candle_core"):
            ref_n = "TK21" if ev.get("ref_line") == "TK" else "KJ55"
            msg = f"🔔 Ombra Candela Segnale {ref_n} -> Stop {float(ev.get('stop_price', 0)):.{dec}f}"
            storico.append(f"[{ora_str}] {msg}")
            print_log(nome, f"[OMBRA {tf_label}] {msg}")
        elif tipo == "signal_candle_tk":
            msg = f"🔔 Ombra Candela Segnale TK21 -> Stop {float(ev.get('stop_price', 0)):.{dec}f}"
            storico.append(f"[{ora_str}] {msg}")
            print_log(nome, f"[OMBRA {tf_label}] {msg}")
        elif tipo == "core_closed":
            core_closed_ev = ev
            core_pnl_eur = _ombra_pnl_eur(camp, ev.get("pnl", 0), prezzi_live)
            core_close_px = ev.get("price") or ev.get("exit_price") or prezzi_live.get(nome) or camp.get("entry_price")
        elif tipo == "reversal":
            rev_reason = ev.get("reason", rev_reason)

    camp["posizioni_core"] = [engine.pm.core_position.to_dict()] if engine.pm.core_position else []
    camp["posizioni_incr"] = [p.to_dict() for p in engine.pm.increments]
    camp["current_tk"] = engine.current_tk
    camp["current_kj"] = engine.current_kj
    camp["trailing_sl_incr"] = engine.trailing_sl_incr
    camp["trailing_sl_core"] = engine.trailing_sl_core
    camp["signal_candle_active"] = bool(engine.signal_candle_active)
    camp["signal_stop_price"] = engine.signal_stop_price
    camp["signal_candle_tk_active"] = bool(engine.signal_candle_tk_active)
    camp["signal_stop_price_tk"] = engine.signal_stop_price_tk
    camp["core_ref_line"] = getattr(engine, "core_ref_line", "KJ")
    camp["core_ref_value"] = getattr(engine, "core_ref_value", None)
    camp["af_entry_stop_price"] = getattr(engine, "af_entry_stop_price", None)
    camp["af_entry_stop_kind"] = getattr(engine, "af_entry_stop_kind", None)
    camp["core_candles_elapsed"] = int(getattr(engine, "core_candles_elapsed", 0) or 0)
    camp["storico"] = storico[-80:]

    return (core_closed_ev is not None), core_close_px, rev_reason, core_pnl_eur


def _raw_candele_to_objs(raw_list):
    """Converte una lista di candele IG raw in oggetti Candle validi."""
    objs = []
    for rc in (raw_list or []):
        try:
            o_s = (float(rc["openPrice"]["bid"]) + float(rc["openPrice"]["ask"])) / 2.0
            h_s = (float(rc["highPrice"]["bid"]) + float(rc["highPrice"]["ask"])) / 2.0
            l_s = (float(rc["lowPrice"]["bid"]) + float(rc["lowPrice"]["ask"])) / 2.0
            cl_s = (float(rc["closePrice"]["bid"]) + float(rc["closePrice"]["ask"])) / 2.0
            if all(0 < v < 1e8 for v in (o_s, h_s, l_s, cl_s)):
                objs.append(Candle(o_s, h_s, l_s, cl_s))
        except Exception:
            pass
    return objs


def esegui_ciclo_ombra(prezzi_live, candele_appena_chiuse):
    """Gestisce tutte le campagne Trend Ombra attive sui conti DEMO a zero chiamate IG."""
    if "_REALE" in NOME_CONTO.upper():
        return

    ombra_data = carica_ombra(NOME_CONTO)
    attive = ombra_data.get("attive", {})

    for old_oid in list(OMBRA_ENGINES.keys()):
        if old_oid not in attive:
            OMBRA_ENGINES.pop(old_oid, None)

    if not attive:
        return

    in_rollover = is_rollover_active()
    in_weekend = is_weekend_active()

    for oid, camp in list(attive.items()):
        nome = camp.get("nome", "")
        if nome not in CONFIG_STRUMENTI:
            continue

        tf = camp.get("timeframe", "HOUR")
        dec = CONFIG_STRUMENTI[nome]["decimali"]
        pip_val = CONFIG_STRUMENTI[nome]["moltiplicatore"]
        size_i = float(camp.get("size", 1.0) or 1.0)
        size_max = float(camp.get("size_max", 10.0) or 10.0)
        scala = int(camp.get("scala", 2) or 2)
        min_body = int(camp.get("min_body", 10) or 10)
        direzione = camp.get("direzione", "LONG")

        c_loc_om = carica_candele_locali(nome, tf)
        atr21_om = None
        if c_loc_om:
            atr_raw_om = calcola_atr_da_candele(c_loc_om, periods=21)
            if atr_raw_om is not None and pip_val:
                atr21_om = round(atr_raw_om / pip_val, 1)

        camp_mod_ts = camp.get("modified_ts")
        if oid in OMBRA_ENGINES and OMBRA_ENGINES[oid].config.get("_ombra_mod_ts") != camp_mod_ts:
            OMBRA_ENGINES.pop(oid, None)

        if oid not in OMBRA_ENGINES:
            cfg = {
                "nome": nome,
                "size_i": size_i,
                "size_max": size_max,
                "scala": scala,
                "timeframe": tf,
                "tk_periods": 21,
                "kj_periods": 55,
                "min_body": min_body,
                "pip_value": pip_val,
                "max_kj_distance": 30.0,
                "max_entry_delay": 5,
                "auto_restart": False,
                "atr21_pips": atr21_om,
                "tp_kj_distance_h1": CONFIG_STRUMENTI[nome].get("tp_kj_distance_h1", 100),
                "_ombra_mod_ts": camp_mod_ts,
            }
            OMBRA_ENGINES[oid] = CoreEngine(cfg)
        else:
            OMBRA_ENGINES[oid].config.update({
                "nome": nome,
                "size_i": size_i,
                "size_max": size_max,
                "scala": scala,
                "timeframe": tf,
                "min_body": min_body,
                "pip_value": pip_val,
                "auto_restart": False,
                "atr21_pips": atr21_om,
                "tp_kj_distance_h1": CONFIG_STRUMENTI[nome].get("tp_kj_distance_h1", 100)
            })

        engine = OMBRA_ENGINES[oid]

        if not engine.is_running:
            pos_core = camp.get("posizioni_core", [])
            pos_incr = camp.get("posizioni_incr", [])
            if not pos_core:
                continue
            engine.is_running = True
            engine.current_direction = direzione
            for c_d in pos_core:
                p_c = engine.pm.open_core(c_d.get("entry", camp.get("entry_price", 0)), c_d.get("size", size_i), c_d.get("direction", direzione))
                p_c.ticket = c_d.get("ticket", f"{oid}_CORE")
                p_c.opened_at = c_d.get("opened_at", camp.get("created_ts", 0))
            for i_d in pos_incr:
                engine.pm.open_increment(
                    i_d.get("entry", 0),
                    i_d.get("size", 1),
                    i_d.get("direction", direzione),
                    ticket=i_d.get("ticket"),
                    highest_price=i_d.get("highest_price"),
                    lowest_price=i_d.get("lowest_price"),
                    be_active=i_d.get("be_active", False),
                    sl_price=i_d.get("sl_price")
                )
            engine.trailing_sl_incr = camp.get("trailing_sl_incr")
            engine.trailing_sl_core = camp.get("trailing_sl_core")
            engine.signal_candle_active = camp.get("signal_candle_active", False)
            engine.signal_stop_price = camp.get("signal_stop_price")
            engine.signal_candle_tk_active = camp.get("signal_candle_tk_active", False)
            engine.signal_stop_price_tk = camp.get("signal_stop_price_tk")
            engine.current_tk = camp.get("current_tk")
            engine.current_kj = camp.get("current_kj")
            engine.core_ref_line = camp.get("core_ref_line", "KJ")
            engine.core_ref_value = camp.get("core_ref_value")
            engine.af_entry_stop_price = camp.get("af_entry_stop_price")
            engine.af_entry_stop_kind = camp.get("af_entry_stop_kind")
            raw_cce_om = camp.get("core_candles_elapsed")
            engine.core_candles_elapsed = int(raw_cce_om) if raw_cce_om is not None else 3

        changed = False
        if not engine.candles:
            c_loc = carica_candele_locali(nome, tf)
            if c_loc:
                c_objs = _raw_candele_to_objs(c_loc[-100:])
                if c_objs:
                    engine.seed_history(c_objs)
                    if engine.current_tk is None:
                        engine.current_tk = engine._calculate_donchian(21)
                    if engine.current_kj is None:
                        engine.current_kj = engine._calculate_donchian(55)
                    if camp.get("current_tk") != engine.current_tk or camp.get("current_kj") != engine.current_kj:
                        camp["current_tk"] = engine.current_tk
                        camp["current_kj"] = engine.current_kj
                        changed = True

        if engine.current_tk is None or engine.current_kj is None:
            tk_f, kj_f = calcola_tk_kj_locali_ombra(NOME_CONTO, nome, tf)
            if tk_f is not None and kj_f is not None:
                engine.current_tk = tk_f
                engine.current_kj = kj_f
                camp["current_tk"] = tk_f
                camp["current_kj"] = kj_f
                changed = True

        live_px = prezzi_live.get(nome)

        # FASE 1: Controlli live intracandela (Paracadute KJ55 / TK21, Candela Segnale, TP/BE/Trail incrementi)
        if live_px is not None and not in_rollover and not in_weekend and engine.current_tk is not None and engine.current_kj is not None:
            prev_inc_state = [(p.be_active, p.sl_price) for p in engine.pm.increments]
            ev_live = engine.check_live_stops(float(live_px))
            new_inc_state = [(p.be_active, p.sl_price) for p in engine.pm.increments]
            if ev_live or new_inc_state != prev_inc_state:
                closed_core, close_px, rev_reason, core_pnl_eur = processa_eventi_ombra(oid, camp, engine, ev_live, prezzi_live, dec, tf)
                changed = True
                if closed_core:
                    rev_ev_om = next((e for e in (ev_live or []) if e.get("type") == "reversal"), {})
                    par_om, buf_om = calcola_parametri_stop_tf(tf, engine.config.get("atr21_pips"))
                    if rev_ev_om.get("paracadute_pips") is not None:
                        par_om = rev_ev_om.get("paracadute_pips")
                    motivo = _formatta_motivo_chiusura_ombra(rev_reason, buf_p=buf_om, paracadute_p=par_om)
                    chiudi_ombra_su_storico(
                        NOME_CONTO, oid, close_px, motivo, prezzi_live,
                        CONFIG_STRUMENTI, get_eur_rate,
                        pnl_core_override=core_pnl_eur, updated_campagna=camp
                    )
                    print_log(nome, f"[OMBRA {format_tf_label(tf)}] 🛑 Chiusa Core ({motivo}) @ {float(close_px):.{dec}f} [{core_pnl_eur:+.2f} €]")
                    OMBRA_ENGINES.pop(oid, None)
                    continue

        # FASE 2: Chiusura candela del Timeframe configurato (allineata 1:1 al motore Reale/Demo)
        c_key = (nome, tf)
        closed_c = candele_appena_chiuse.get(c_key) if candele_appena_chiuse else None
        if closed_c and not in_rollover and not in_weekend:
            c_time = str(closed_c.get("snapshotTime", ""))
            if c_time and c_time != camp.get("last_candle_time", ""):
                try:
                    c_loc_cur = carica_candele_locali(nome, tf)
                    if c_loc_cur and len(c_loc_cur) > 1:
                        storic_c = _raw_candele_to_objs(c_loc_cur[:-1][-100:])
                        if storic_c:
                            engine.seed_history(storic_c)

                    o_p = (float(closed_c["openPrice"]["bid"]) + float(closed_c["openPrice"]["ask"])) / 2.0
                    h_p = (float(closed_c["highPrice"]["bid"]) + float(closed_c["highPrice"]["ask"])) / 2.0
                    l_p = (float(closed_c["lowPrice"]["bid"]) + float(closed_c["lowPrice"]["ask"])) / 2.0
                    cl_p = (float(closed_c["closePrice"]["bid"]) + float(closed_c["closePrice"]["ask"])) / 2.0
                    c_obj = Candle(o_p, h_p, l_p, cl_p)
                    camp["last_candle_time"] = c_time
                    ev_close = engine.on_candle_close(c_obj, next_open_price=cl_p)
                    closed_core, close_px, rev_reason, core_pnl_eur = processa_eventi_ombra(oid, camp, engine, ev_close, prezzi_live, dec, tf)
                    changed = True
                    if closed_core:
                        rev_ev_om = next((e for e in (ev_close or []) if e.get("type") == "reversal"), {})
                        par_om, buf_om = calcola_parametri_stop_tf(tf, engine.config.get("atr21_pips"))
                        if rev_ev_om.get("paracadute_pips") is not None:
                            par_om = rev_ev_om.get("paracadute_pips")
                        motivo = _formatta_motivo_chiusura_ombra(rev_reason, buf_p=buf_om, paracadute_p=par_om)
                        chiudi_ombra_su_storico(
                            NOME_CONTO, oid, close_px, motivo, prezzi_live,
                            CONFIG_STRUMENTI, get_eur_rate,
                            pnl_core_override=core_pnl_eur, updated_campagna=camp
                        )
                        print_log(nome, f"[OMBRA {format_tf_label(tf)}] 🛑 Chiusa Core ({motivo}) @ {float(close_px):.{dec}f} [{core_pnl_eur:+.2f} €]")
                        OMBRA_ENGINES.pop(oid, None)
                        continue
                except Exception as e_om:
                    print_log(nome, f"⚠️ Errore ciclo candela Ombra {oid}: {e_om}")

        if changed:
            fresh_data = carica_ombra(NOME_CONTO)
            if oid in fresh_data.get("attive", {}):
                fresh_data["attive"][oid] = camp
                salva_ombra(NOME_CONTO, fresh_data)
            else:
                OMBRA_ENGINES.pop(oid, None)


LAST_FETCH_BOUNDARY = {}
_LAST_TREND_POS_CACHE = {"ts": 0.0, "data": [], "valid": False}
_POS_MISSING_TRACKER = {}

def esegui_ciclo_trend():
    # Lettura prezzi live locali e posizioni aperte reali (a 0 chiamate API a IG)
    prezzi_live = {}
    prezzi_bid_ask = {}
    posizioni_live_ig = []
    has_pos_live_data = False
    pos_snapshot_ts = 0.0
    stato_sys_mtime = 0.0
    if os.path.exists(STATO_SISTEMA):
        try:
            stato_sys_mtime = os.path.getmtime(STATO_SISTEMA)
            if (time.time() - stato_sys_mtime) > 30:
                try:
                    os.utime(STATO_SISTEMA, None)
                except Exception:
                    pass
            with open(STATO_SISTEMA, "r", encoding="utf-8") as f_st:
                d_st = json.load(f_st)
                prezzi_live = d_st.get("prezzi_live", {})
                prezzi_bid_ask = d_st.get("prezzi_bid_ask", {})
                pos_ts_raw = float(d_st.get("posizioni_ts", 0) or 0)
                if "posizioni" in d_st and (pos_ts_raw == 0 or (time.time() - pos_ts_raw) <= 90.0):
                    posizioni_live_ig = d_st.get("posizioni", [])
                    has_pos_live_data = True
                    pos_snapshot_ts = pos_ts_raw if pos_ts_raw > 0 else stato_sys_mtime
        except Exception:
            pass

    parametri = carica_memoria_trend_motore()

    # Sincronizzazione di sicurezza tra i ticket registrati in memoria e il registro trend_active_deals
    try:
        for s_n, s_d in parametri.items():
            if s_d.get("tipo_strategia", "TREND") == "TREND":
                s_ep = CONFIG_STRUMENTI.get(s_n, {}).get("epic")
                if s_ep:
                    for p_c in s_d.get("posizioni_core", []):
                        t_c = p_c.get("ticket")
                        if t_c: registra_deal_trend(None, s_ep, t_c, label=f"Sync Mem {s_n}")
                    for p_i in s_d.get("posizioni_incr", []):
                        t_i = p_i.get("ticket")
                        if t_i: registra_deal_trend(None, s_ep, t_i, label=f"Sync Mem Incr {s_n}")
    except Exception:
        pass
        
    # Verifica e salvaguardia consolidamento venerdì sera se siamo a mercati chiusi
    try:
        garantisce_candele_venerdi_chiuse(prezzi_live)
    except Exception:
        pass

    # Aggiornamento continuo Radar Trend (calcolo distanze KJ55 su tutti i 4 TF a 0 API)
    # Eseguito SEMPRE anche a mercati chiusi per consentire il monitoraggio Dashboard
    try:
        aggiorna_radar_trend(prezzi_live, parametri)
    except Exception as e_rad:
        pass

    # Controllo e invio notifiche di sistema unificate per la Macchinetta (transizioni orarie e rollover)
    try:
        verifica_notifiche_sistema_transizioni()
    except Exception:
        pass

    if is_weekend_active():
        return

    # Costruzione continua e chiusura candele OHLC per TUTTI gli strumenti a ZERO chiamate API
    candele_appena_chiuse = {}
    try:
        candele_appena_chiuse = aggiorna_candele_live_globale(prezzi_live, prezzi_bid_ask)
    except Exception as e_cg:
        pass

    # Gestione campagne Trend Ombra (solo conti DEMO, zero chiamate IG)
    try:
        esegui_ciclo_ombra(prezzi_live, candele_appena_chiuse)
    except Exception as e_om_ciclo:
        print_log("SISTEMA", f"⚠️ Errore esegui_ciclo_ombra: {e_om_ciclo}")

    headers = ottieni_headers_ig()
    if not headers:
        print_log("SISTEMA", "Manca token IG, impossibile proseguire.")
        return
        
    if not has_pos_live_data:
        now_pos_ts = time.time()
        if (now_pos_ts - _LAST_TREND_POS_CACHE["ts"]) >= 30.0:
            try:
                r_pos = ig_api_request("GET", f"{BASE_URL}/positions", headers=headers, timeout=8, logger_func=print_log)
                if r_pos is not None and r_pos.status_code == 200:
                    posizioni_live_ig = r_pos.json().get('positions', [])
                    has_pos_live_data = True
                    pos_snapshot_ts = now_pos_ts
                    _LAST_TREND_POS_CACHE["ts"] = now_pos_ts
                    _LAST_TREND_POS_CACHE["data"] = posizioni_live_ig
                    _LAST_TREND_POS_CACHE["valid"] = True
            except Exception:
                pass
        elif _LAST_TREND_POS_CACHE["valid"]:
            posizioni_live_ig = _LAST_TREND_POS_CACHE["data"]
            has_pos_live_data = True
            pos_snapshot_ts = _LAST_TREND_POS_CACHE["ts"]

    if has_pos_live_data and posizioni_live_ig:
        live_deal_ids = {str(p.get('position', {}).get('dealId')).strip() for p in posizioni_live_ig if p.get('position', {}).get('dealId')}
        # Proteggi i ticket ancora attivi in memoria fino a conferma multipla di chiusura (CASO B)
        for s_d in parametri.values():
            if s_d.get("tipo_strategia", "TREND") == "TREND" and s_d.get("stato") in ("LONG", "SHORT"):
                for p_m in (s_d.get("posizioni_core", []) + s_d.get("posizioni_incr", [])):
                    if p_m.get("ticket"):
                        live_deal_ids.add(str(p_m.get("ticket")).strip())
        sincronizza_deal_trend_con_ig(None, live_deal_ids)

    for nome, dati in parametri.items():
        if dati.get("tipo_strategia", "TREND") != "TREND":
            continue

            
        epic = CONFIG_STRUMENTI.get(nome, {}).get("epic")
        if not epic: continue
        
        # Recupera parametri con default specifici (Core 4, Max 10, Scala 2)
        def_size = 4
        def_size_max = 10
        def_scala = 2

        tf = dati.get("timeframe", "HOUR")
        size_i = dati.get("size", def_size)
        size_max = dati.get("size_max", def_size_max)
        scala = int(dati.get("scala", def_scala) or def_scala)
        min_body = dati.get("min_body", 10)
        auto_restart = dati.get("auto_restart", True)
        incrementi_attivi = bool(dati.get("incrementi_attivi", True))
        direzione = dati.get("direzione", "LONG")
        stato_corrente = dati.get("stato", "FLAT") # "FLAT", "LONG", "SHORT"
        valuta = CONFIG_STRUMENTI[nome]["valuta"]
        dec = CONFIG_STRUMENTI[nome]["decimali"]

        is_attivo = dati.get("attivo", False)
        trigger_attivo = dati.get("trigger_start_attivo", False)
        candele_locali = carica_candele_locali(nome, tf)
        atr21_val = dati.get("current_atr21")
        if candele_locali:
            atr_raw = calcola_atr_da_candele(candele_locali, periods=21)
            if atr_raw is not None and CONFIG_STRUMENTI[nome]["moltiplicatore"]:
                atr21_val = round(atr_raw / CONFIG_STRUMENTI[nome]["moltiplicatore"], 1)

        if not is_attivo and not trigger_attivo:
            # Salvaguardia: se ci sono posizioni reali aperte su IG per questo strumento e non è richiesta la chiusura,
            # consentiamo alla sezione di riconciliazione (CASO A) di riagganciare la posizione
            pos_ig_epic = filtra_posizioni_trend(posizioni_live_ig, epic) if has_pos_live_data else []
            da_chiudere = dati.get("da_chiudere_a_riapertura", False) or (stato_corrente == "IN_ATTESA_CHIUSURA")
            if pos_ig_epic and not da_chiudere:
                pass
            else:
                # Se la macchina è spenta MA risultano ancora posizioni registrate in memoria o da chiudere per Trend, ripuliscile
                pos_core = dati.get("posizioni_core", [])
                pos_incr = dati.get("posizioni_incr", [])
            
            # REGOLE FERREE:
            # Trend deve considerare SOLO ED ESCLUSIVAMENTE ticket appartenenti a Trend per questo epic!
            # NON deve MAI toccare o chiudere posizioni generiche su IG che appartengono al motore RANGE!
            trend_tickets_epic = set(carica_deal_trend(None).get(epic, []))
            for p in (pos_core + pos_incr):
                t_id = p.get("ticket")
                if t_id:
                    trend_tickets_epic.add(str(t_id).strip())
            
            # Se non ci sono posizioni per questo epic né in memoria né da chiudere, salta immediatamente!
            if not trend_tickets_epic and not da_chiudere and not pos_core and not pos_incr:
                if nome in stato_motore.motori:
                    eng_idle = stato_motore.motori[nome]
                    prev_tf_idle = str(eng_idle.config.get("timeframe", tf)).upper()
                    if prev_tf_idle != str(tf).upper():
                        eng_idle.config["timeframe"] = tf
                        eng_idle.config["atr21_pips"] = atr21_val
                        eng_idle.reset()
                        tk_i, kj_i = _riallinea_engine_da_candele(eng_idle, candele_locali, is_candle_just_closed=((nome, tf) in candele_appena_chiuse))
                        aggiorna_memoria(nome, {
                            "current_tk": tk_i,
                            "current_kj": kj_i,
                            "current_atr21": atr21_val,
                            "core_ref_line": "KJ",
                            "core_ref_value": None,
                            "signal_candle_active": False,
                            "signal_stop_price": None,
                            "signal_candle_tk_active": False,
                            "signal_stop_price_tk": None,
                            **_af_state_dict(eng_idle),
                        })
                continue

            pos_ig_strum = [
                p for p in posizioni_live_ig
                if p.get('market', {}).get('epic') == epic
                and p.get('position', {}).get('dealId') in trend_tickets_epic
            ] if has_pos_live_data else []
            
            m_status = "TRADEABLE"
            if pos_ig_strum:
                m_status = pos_ig_strum[0].get('market', {}).get('marketStatus', 'TRADEABLE')
            
            if m_status != "TRADEABLE":
                t_now = time.time()
                if t_now - ULTIMO_LOG_ATTESA.get(nome, 0) > 60:
                    ULTIMO_LOG_ATTESA[nome] = t_now
                    print_log(nome, f"⏳ Posizione in attesa liquidazione: mercato IG non negoziabile ({m_status}).")
                
                up_pend = {
                    "attivo": False,
                    "stato": "IN_ATTESA_CHIUSURA",
                    "da_chiudere_a_riapertura": True,
                    "msg_manuale": f"⚠️ Mercato {m_status} su IG. La posizione verrà chiusa automaticamente appena il mercato torna TRADEABLE."
                }
                aggiorna_memoria(nome, up_pend)
                continue

            # Costruisci l'elenco delle posizioni Trend reali da chiudere
            tickets_da_chiudere = []
            for p in (pos_core + pos_incr):
                t_id = p.get("ticket")
                if t_id:
                    dir_c = "SELL" if p.get("direction") == "LONG" else "BUY"
                    sz = p.get("size", size_i)
                    tipo_pos = p.get("tipo", "core")
                    tickets_da_chiudere.append((t_id, dir_c, sz, f"[{tipo_pos.upper()}]"))
            
            # Aggiungi eventuali residui registrati a Trend su IG per questo epic
            tickets_gia_inclusi = {t[0] for t in tickets_da_chiudere}
            for p_ig in pos_ig_strum:
                d_id = p_ig.get('position', {}).get('dealId')
                if d_id and d_id not in tickets_gia_inclusi:
                    d_ig = "SELL" if p_ig.get('position', {}).get('direction') == "BUY" else "BUY"
                    sz_ig = float(p_ig.get('position', {}).get('dealSize') or p_ig.get('position', {}).get('size', size_i))
                    tickets_da_chiudere.append((d_id, d_ig, sz_ig, "[RESIDUA_TREND]"))
            
            if tickets_da_chiudere:
                print_log(nome, f"Motore Trend spento o in attesa chiusura. Liquidazione {len(tickets_da_chiudere)} posizioni Trend su IG...")
                tutti_chiusi = True
                for t_id, dir_c, sz, tag in tickets_da_chiudere:
                    ok = chiudi_parziale(nome, t_id, dir_c, sz, headers, etichetta=tag)
                    if not ok:
                        tutti_chiusi = False
                    time.sleep(0.3)
                
                storico = dati.get("storico_wip_trend", [])
                ora_str = now_it().strftime("%d/%m %H:%M:%S")
                
                if tutti_chiusi:
                    print_log(nome, f"✅ Motore spento e tutte le posizioni su IG chiuse con successo.")
                    invia_notifica(f"⏹️ MOTORE SPENTO: {nome}", f"[{nome}] Chiusura forzata completata su IG.", "stop_button")
                    storico.append(f"[{ora_str}] 🛑 STOP: Posizioni chiuse su IG e motore FLAT.")
                    aggiorna_memoria(nome, {
                        "attivo": False,
                        "posizioni_core": [], 
                        "posizioni_incr": [], 
                        "trailing_sl_core": None, 
                        "trailing_sl_incr": None, 
                        "signal_candle_active": False,
                        "signal_stop_price": None,
                        "signal_candle_tk_active": False,
                        "signal_stop_price_tk": None,
                        "core_ref_line": "KJ",
                        "core_ref_value": None,
                        "stato": "FLAT",
                        "direzione": "",
                        "da_chiudere_a_riapertura": False,
                        "msg_manuale": "",
                        "storico_wip_trend": storico[-30:]
                    })
                    if nome in stato_motore.motori:
                        stato_motore.motori[nome].reset()
                else:
                    # Mercato chiuso o rifiutato (es. EDITS_ONLY): preserva la posizione in memoria
                    print_log(nome, f"⚠️ Impossibile chiudere posizioni su IG per {nome} (mercato chiuso o non negoziabile). In attesa di riapertura.")
                    up_pend = {
                        "attivo": False,
                        "stato": "IN_ATTESA_CHIUSURA",
                        "da_chiudere_a_riapertura": True,
                        "msg_manuale": f"⚠️ Impossibile chiudere su IG. Riprovo appena il mercato torna negoziabile."
                    }
                    aggiorna_memoria(nome, up_pend)
                continue
            else:
                # Nessuna posizione da chiudere: pulisci stato se rimasto sporco ma SENZA inviare notifiche!
                if pos_core or pos_incr or da_chiudere or stato_corrente != "FLAT":
                    aggiorna_memoria(nome, {
                        "attivo": False,
                        "posizioni_core": [], 
                        "posizioni_incr": [], 
                        "trailing_sl_core": None, 
                        "trailing_sl_incr": None, 
                        "signal_candle_active": False,
                        "signal_stop_price": None,
                        "signal_candle_tk_active": False,
                        "signal_stop_price_tk": None,
                        "core_ref_line": "KJ",
                        "core_ref_value": None,
                        "stato": "FLAT",
                        "direzione": "",
                        "da_chiudere_a_riapertura": False,
                        "msg_manuale": ""
                    })
                continue
        
        # Inizializza/Recupera Engine
        if nome not in stato_motore.motori:
            cfg = {
                "nome": nome,
                "size_i": size_i,
                "size_max": size_max,
                "scala": scala,
                "timeframe": tf,
                "tk_periods": 21,
                "kj_periods": 55,
                "min_body": min_body,
                "pip_value": CONFIG_STRUMENTI[nome]["moltiplicatore"],
                "max_kj_distance": None,
                "max_entry_delay": 5,
                "auto_restart": auto_restart,
                "incrementi_attivi": incrementi_attivi,
                "atr21_pips": atr21_val,
                "tp_kj_distance_h1": CONFIG_STRUMENTI[nome].get("tp_kj_distance_h1", 100)
            }
            stato_motore.motori[nome] = CoreEngine(cfg)
            is_just_closed_init = (nome, tf) in candele_appena_chiuse
            if is_attivo and (dati.get("posizioni_core") or dati.get("posizioni_incr") or (stato_corrente in ("LONG", "SHORT")) or (auto_restart and not trigger_attivo)):
                stato_motore.motori[nome].is_running = True
                stato_motore.motori[nome].current_direction = stato_corrente if stato_corrente in ("LONG", "SHORT") else "FLAT"
                _sync_engine_state_from_mem(stato_motore.motori[nome], dati, stato_motore.motori[nome].current_direction)
            else:
                dir_sync_init = stato_corrente if stato_corrente in ("LONG", "SHORT") else "FLAT"
                _sync_af_state_from_mem(stato_motore.motori[nome], dati, dir_sync_init)
            _riallinea_engine_da_candele(stato_motore.motori[nome], candele_locali, is_candle_just_closed=is_just_closed_init)
        else:
            prev_tf_cur = str(stato_motore.motori[nome].config.get("timeframe", tf)).upper()
            new_tf_cur = str(tf).upper()
            tf_changed = (prev_tf_cur != new_tf_cur)
            prev_inc_att = stato_motore.motori[nome].config.get("incrementi_attivi", True)
            stato_motore.motori[nome].config["nome"] = nome
            stato_motore.motori[nome].config["size_i"] = size_i
            stato_motore.motori[nome].config["size_max"] = size_max
            stato_motore.motori[nome].config["scala"] = scala
            stato_motore.motori[nome].config["timeframe"] = tf
            stato_motore.motori[nome].config["min_body"] = min_body
            stato_motore.motori[nome].config["pip_value"] = CONFIG_STRUMENTI[nome]["moltiplicatore"]
            stato_motore.motori[nome].config["max_kj_distance"] = None
            stato_motore.motori[nome].config["auto_restart"] = auto_restart
            stato_motore.motori[nome].config["incrementi_attivi"] = incrementi_attivi
            stato_motore.motori[nome].config["atr21_pips"] = atr21_val
            stato_motore.motori[nome].config["tp_kj_distance_h1"] = CONFIG_STRUMENTI[nome].get("tp_kj_distance_h1", 100)
            if stato_motore.motori[nome].is_running and bool(prev_inc_att) != incrementi_attivi:
                stato_msg_inc = (
                    "▶️ Incrementi ABILITATI da Dashboard: nuovi incrementi riattivati sulle prossime candele idonee."
                    if incrementi_attivi
                    else "⏸️ Incrementi DISABILITATI da Dashboard: eventuali incrementi in corso restano gestiti fino a chiusura, nessun nuovo incremento verrà aperto."
                )
                print_log(nome, stato_msg_inc)
            eng_cur = stato_motore.motori[nome]
            is_just_closed_cur = (nome, tf) in candele_appena_chiuse
            if tf_changed:
                if not eng_cur.pm.get_all_core_positions():
                    eng_cur.reset_anti_frullo()
                    eng_cur.trailing_sl_core = None
                    eng_cur.trailing_sl_incr = None
                    eng_cur.signal_candle_active = False
                    eng_cur.signal_stop_price = None
                    eng_cur.signal_candle_tk_active = False
                    eng_cur.signal_stop_price_tk = None
                tk_new, kj_new = _riallinea_engine_da_candele(eng_cur, candele_locali, is_candle_just_closed=is_just_closed_cur)
                up_tf = {
                    "current_tk": tk_new,
                    "current_kj": kj_new,
                    "current_atr21": atr21_val,
                    "core_ref_line": eng_cur.core_ref_line,
                    "core_ref_value": eng_cur.core_ref_value,
                    "signal_candle_active": eng_cur.signal_candle_active,
                    "signal_stop_price": eng_cur.signal_stop_price,
                    "signal_candle_tk_active": eng_cur.signal_candle_tk_active,
                    "signal_stop_price_tk": eng_cur.signal_stop_price_tk,
                }
                if not eng_cur.pm.get_all_core_positions():
                    up_tf.update(_af_state_dict(eng_cur))
                aggiorna_memoria(nome, up_tf)
                dati.update(up_tf)
                print_log(nome, f"🔄 Timeframe cambiato ({format_tf_label(prev_tf_cur)} -> {format_tf_label(new_tf_cur)}): riallineati TK={tk_new}, KJ={kj_new} in RAM e memoria.")
            elif eng_cur.current_tk is None or eng_cur.current_kj is None:
                _riallinea_engine_da_candele(eng_cur, candele_locali, is_candle_just_closed=is_just_closed_cur)
            elif eng_cur.current_direction == "FLAT" and not eng_cur.pm.get_all_core_positions():
                eng_cur.core_ref_line = "KJ"
                eng_cur.core_ref_value = None
                if dati.get("core_ref_value") is not None or dati.get("core_ref_line", "KJ") != "KJ":
                    aggiorna_memoria(nome, {"core_ref_line": "KJ", "core_ref_value": None})
                    dati["core_ref_line"] = "KJ"
                    dati["core_ref_value"] = None
            if not auto_restart and eng_cur.current_direction == "FLAT":
                if eng_cur.af_level > 0 or eng_cur.af_probe_active or eng_cur.af_entry_stop_price is not None:
                    eng_cur.reset_anti_frullo()
                    aggiorna_memoria(nome, _af_state_dict(eng_cur))
            if is_attivo and not eng_cur.is_running and auto_restart and not trigger_attivo and eng_cur.current_direction == "FLAT":
                eng_cur.is_running = True
                if not eng_cur.candles and candele_locali:
                    _riallinea_engine_da_candele(eng_cur, candele_locali, is_candle_just_closed=is_just_closed_cur)
        
        engine = stato_motore.motori[nome]
        
        # Sincronizza posizioni da memoria se engine è vuoto ma in memoria ci sono posizioni
        if not engine.is_running and stato_corrente in ("LONG", "SHORT"):
            if dati.get("posizioni_core", []):
                engine.is_running = True
                engine.current_direction = stato_corrente
                _sync_engine_state_from_mem(engine, dati, stato_corrente)

        if dati.get("af_entry_stop_price") is not None and engine.af_entry_stop_price is None:
            aggiorna_memoria(nome, {"af_entry_stop_price": None})
            dati["af_entry_stop_price"] = None

        # -------------------------------------------------------------
        # RICONCILIAZIONE AUTOMATICA BIDIREZIONALE CON POSIZIONI REALI SU IG
        # -------------------------------------------------------------
        if has_pos_live_data:
            trend_deals_set = get_tutti_deal_trend_account(None)
            for p_c in dati.get("posizioni_core", []):
                if p_c.get("ticket"): trend_deals_set.add(str(p_c.get("ticket")).strip())
            for p_i in dati.get("posizioni_incr", []):
                if p_i.get("ticket"): trend_deals_set.add(str(p_i.get("ticket")).strip())

            # Filtro chirurgico: riconcilia SOLO ed ESCLUSIVAMENTE posizioni appartenenti a Trend!
            pos_ig_strum = [
                p for p in posizioni_live_ig
                if p.get('market', {}).get('epic') == epic
                and p.get('position', {}).get('dealId') in trend_deals_set
            ]
            
            # Autoguarigione: se il registro marchi non conteneva ancora il deal ma il ticket è noto in memoria Trend
            if not pos_ig_strum and is_attivo and stato_corrente in ("LONG", "SHORT"):
                dir_target = 'BUY' if stato_corrente == 'LONG' else 'SELL'
                ticket_noti_trend = {
                    str(p.get("ticket")).strip() 
                    for p in (dati.get("posizioni_core", []) + dati.get("posizioni_incr", [])) 
                    if p.get("ticket")
                }
                pos_candidati = [
                    p for p in posizioni_live_ig
                    if p.get('market', {}).get('epic') == epic
                    and p.get('position', {}).get('direction') == dir_target
                    and str(p.get('position', {}).get('dealId')).strip() in ticket_noti_trend
                ]
                if pos_candidati:
                    for pc in pos_candidati:
                        d_id = pc.get('position', {}).get('dealId')
                        if d_id:
                            registra_deal_trend(None, epic, d_id, label=f"Self-Healing {nome}")
                            trend_deals_set.add(str(d_id).strip())
                    pos_ig_strum = pos_candidati
            ticket_aperti_epic = {p.get('position', {}).get('dealId') for p in pos_ig_strum}
            storico_aggiornato = False
            storico = dati.get("storico_wip_trend", [])
            ora_str = now_it().strftime("%d/%m %H:%M:%S")
            valore_punto = CONFIG_STRUMENTI[nome].get("valore_punto", 1)
            mult = CONFIG_STRUMENTI[nome]["moltiplicatore"]
            dec = CONFIG_STRUMENTI.get(nome, {}).get("decimali", 5)
            valuta_c = CONFIG_STRUMENTI.get(nome, {}).get("valuta", "USD")
            px_live = prezzi_live.get(nome)
            
            # CASO A: Esistono posizioni aperte reali su IG per questo strumento
            if pos_ig_strum:
                _POS_MISSING_TRACKER.pop(nome, None)
                # Se il motore locale è spento, o FLAT, o ha perso la Core: RIAGGANCIA SUBITO!
                if engine.pm.core_position is None or not engine.is_running or engine.current_direction == "FLAT":
                    pos_ordinate = sorted(pos_ig_strum, key=lambda x: x.get('position', {}).get('createdDate', ''))
                    p_core_ig = pos_ordinate[0].get('position', {})
                    dir_core_str = "LONG" if p_core_ig.get('direction') == "BUY" else "SHORT"
                    raw_lvl_c = p_core_ig.get('openLevel') or p_core_ig.get('level')
                    lvl_core_val = float(raw_lvl_c) if (raw_lvl_c is not None and float(raw_lvl_c) > 0) else float(px_live if (px_live and isinstance(px_live, (int, float))) else 0.0)
                    raw_sz_c = p_core_ig.get('dealSize') or p_core_ig.get('size')
                    sz_core_val = float(raw_sz_c) if raw_sz_c is not None else float(size_i)
                    deal_id_core = p_core_ig.get('dealId')
                    
                    pos_obj = Position(lvl_core_val, sz_core_val, "core", dir_core_str)
                    pos_obj.ticket = deal_id_core
                    engine.pm.core_position = pos_obj
                    engine.is_running = True
                    engine.current_direction = dir_core_str
                    if deal_id_core:
                        registra_deal_trend(None, epic, deal_id_core, label=f"Reconcile Core {nome}")
                    
                    # Riaggancia eventuali incrementi residui
                    engine.pm.increments = []
                    for p_inc_ig in pos_ordinate[1:]:
                        pi = p_inc_ig.get('position', {})
                        dir_i_str = "LONG" if pi.get('direction') == "BUY" else "SHORT"
                        raw_lvl_i = pi.get('openLevel') or pi.get('level')
                        lvl_i_val = float(raw_lvl_i) if (raw_lvl_i is not None and float(raw_lvl_i) > 0) else float(px_live if (px_live and isinstance(px_live, (int, float))) else 0.0)
                        raw_sz_i = pi.get('dealSize') or pi.get('size')
                        sz_i_val = float(raw_sz_i) if raw_sz_i is not None else 1.0
                        deal_id_i = pi.get('dealId')
                        pos_i_obj = Position(lvl_i_val, sz_i_val, "increment", dir_i_str)
                        pos_i_obj.ticket = deal_id_i
                        engine.pm.increments.append(pos_i_obj)
                        if deal_id_i:
                            registra_deal_trend(None, epic, deal_id_i, label=f"Reconcile Incr {nome}")
                    
                    msg_reconcile = f"🛡️ Riconciliazione IG: Riagganciata Core {dir_core_str} ({sz_core_val}) a {lvl_core_val} [ID: {deal_id_core}]"
                    print_log(nome, msg_reconcile)
                    storico.append(f"[{ora_str}] {msg_reconcile}")
                    storico_aggiornato = True
                    
                    dati["attivo"] = True
                    dati["stato"] = dir_core_str
                    dati["direzione"] = dir_core_str
                    dati["tipo_strategia"] = "TREND"
                else:
                    # Il motore ha già una Core: controlla se i ticket Core sono ancora aperti su IG
                    for lg_c in list(engine.pm.get_all_core_positions()):
                        if lg_c.ticket and lg_c.ticket not in ticket_aperti_epic:
                            pnl_txt = ""
                            if px_live and isinstance(px_live, (int, float)):
                                pts = (lg_c.entry_price - px_live)/mult if lg_c.direction == "SHORT" else (px_live - lg_c.entry_price)/mult
                                rate = get_conversion_rate(valuta, prezzi_live)
                                pnl_est = pts * lg_c.size * valore_punto * rate
                                pnl_txt = f" [PnL: {pnl_est:+.0f} €]"
                            msg = f"🛑 Manual IG: Close Core {lg_c.direction} ({lg_c.size}){pnl_txt}"
                            storico.append(f"[{ora_str}] {msg}")
                            print_log(nome, f"ℹ️ Rilevata chiusura manuale Core ({lg_c.ticket}) su IG. Posizione rimossa dal live.")
                            rimuovi_deal_trend(None, epic, lg_c.ticket, label=f"{nome} Manual/SL Close Core")
                            if lg_c is engine.pm.core_position:
                                if engine.pm.core_extra_positions:
                                    engine.pm.core_position = engine.pm.core_extra_positions.pop(0)
                                else:
                                    engine.pm.core_position = None
                                    engine.trailing_sl_core = None
                            elif lg_c in engine.pm.core_extra_positions:
                                engine.pm.core_extra_positions.remove(lg_c)
                            storico_aggiornato = True
                    
                    # Verifica incrementi
                    for inc in list(engine.pm.increments):
                        if inc.ticket and inc.ticket not in ticket_aperti_epic:
                            pnl_txt = ""
                            if px_live and isinstance(px_live, (int, float)):
                                pts = (inc.entry_price - px_live)/mult if inc.direction == "SHORT" else (px_live - inc.entry_price)/mult
                                rate = get_conversion_rate(valuta, prezzi_live)
                                pnl_est = pts * inc.size * valore_punto * rate
                                pnl_txt = f" [PnL: {pnl_est:+.0f} €]"
                            msg = f"🛑 Manual IG: Close Incr ({inc.size}){pnl_txt}"
                            storico.append(f"[{ora_str}] {msg}")
                            print_log(nome, f"ℹ️ Rilevata chiusura manuale Incremento ({inc.ticket}) su IG. Rimosso dal live.")
                            rimuovi_deal_trend(None, epic, inc.ticket, label=f"{nome} Manual/SL Close Incr")
                            engine.pm.increments.remove(inc)
                            storico_aggiornato = True
                    
                    # Riaggancio incrementi presenti su IG ma mancanti nel motore locale
                    ticket_engine_incr = {inc.ticket for inc in engine.pm.increments if inc.ticket}
                    deal_id_core = engine.pm.core_position.ticket if engine.pm.core_position else None
                    for p_ig in pos_ig_strum:
                        t_id = p_ig.get('position', {}).get('dealId')
                        if t_id and t_id != deal_id_core and t_id not in ticket_engine_incr:
                            pi = p_ig.get('position', {})
                            dir_i_str = "LONG" if pi.get('direction') == "BUY" else "SHORT"
                            raw_lvl_i = pi.get('openLevel') or pi.get('level')
                            lvl_i_val = float(raw_lvl_i) if (raw_lvl_i is not None and float(raw_lvl_i) > 0) else float(px_live if (px_live and isinstance(px_live, (int, float))) else 0.0)
                            raw_sz_i = pi.get('dealSize') or pi.get('size')
                            sz_i_val = float(raw_sz_i) if raw_sz_i is not None else 1.0
                            pos_i_obj = Position(lvl_i_val, sz_i_val, "increment", dir_i_str)
                            pos_i_obj.ticket = t_id
                            engine.pm.increments.append(pos_i_obj)
                            print_log(nome, f"🛡️ Riconciliazione IG: Riagganciato incremento {dir_i_str} ({sz_i_val}) a {lvl_i_val} [ID: {t_id}]")
                            storico_aggiornato = True
                    
                    # Salvaguardia size_max: se la size totale eccede size_max, chiudi immediatamente l'incremento più redditizio
                    sz_max_val = float(dati.get("size_max", 10) or 10)
                    dec = CONFIG_STRUMENTI.get(nome, {}).get("decimali", 5)
                    valuta_c = CONFIG_STRUMENTI.get(nome, {}).get("valuta", "USD")
                    while engine.pm.total_active_size() > sz_max_val and len(engine.pm.increments) > 0:
                        px_cur = px_live if (px_live and isinstance(px_live, (int, float))) else engine.pm.increments[0].entry_price
                        best = engine.pm.force_close_best_increment(px_cur)
                        if best and best.ticket:
                            dir_c = "SELL" if best.direction == "LONG" else "BUY"
                            chiudi_parziale(nome, best.ticket, dir_c, best.size, headers, etichetta="[FIFO_SIZE_MAX]")
                            raw_d = best.pnl
                            rate_c = get_eur_rate(valuta_c, prezzi_live)
                            pnl_eur = (raw_d / mult) * valore_punto * rate_c
                            pnl_str = f" [PnL: {pnl_eur:+.0f} €]" if pnl_eur != 0 else ""
                            msg = f"➖ FIFO SizeMax Incr ({best.size}) a {px_cur:.{dec}f}{pnl_str}"
                            storico.append(f"[{ora_str}] {msg}")
                            body_sizemax = f"[{nome}] Chiusura incremento ({best.size}) a {px_cur:.{dec}f}{pnl_str}"
                            invia_notifica(f"➖ FIFO SIZEMAX {nome}", body_sizemax, "heavy_minus_sign")
                            storico_aggiornato = True
                        else:
                            break
            
            # CASO B: Nessuna posizione aperta su IG per questo strumento ma il motore pensa di essere in trade
            elif not pos_ig_strum and engine.is_running:
                core_p = engine.pm.core_position
                # Salvaguardia: se la posizione è stata aperta da meno di 60 secondi,
                # concedi tempo all'endpoint /positions di IG di aggiornare la sua cache interna ed evita falsi reset
                if core_p and (time.time() - getattr(core_p, "opened_at", 0)) < 60:
                    continue
                if engine.pm.core_position or engine.pm.increments:
                    # Salvaguardia anti-falso-reset: richiedi almeno 3 snapshot IG distinti e >= 20s consecutivi di assenza
                    now_chk = time.time()
                    snap_key = round(float(pos_snapshot_ts or now_chk), 3)
                    trk = _POS_MISSING_TRACKER.get(nome)
                    if trk is None:
                        trk = {"first_ts": now_chk, "snaps": {snap_key}, "logged": False}
                        _POS_MISSING_TRACKER[nome] = trk
                    else:
                        trk["snaps"].add(snap_key)
                    elapsed_miss = now_chk - trk["first_ts"]
                    if len(trk["snaps"]) < 3 or elapsed_miss < 20.0:
                        if not trk["logged"]:
                            trk["logged"] = True
                            print_log(nome, f"⏳ Riconciliazione IG: posizione momentaneamente assente su /positions, attendo conferma multipla ({len(trk['snaps'])}/3) prima di resettare.")
                        continue
                    _POS_MISSING_TRACKER.pop(nome, None)
                    has_recent_stop = any("STOP" in r.upper() or "[PNL:" in r.upper() for r in storico[-5:])
                    if not has_recent_stop:
                        core_p = engine.pm.core_position
                        pnl_str = ""
                        px_cur = px_live if (px_live and isinstance(px_live, (int, float))) else (core_p.entry_price if core_p else None)
                        if core_p and px_cur:
                            dir_c = core_p.direction
                            raw_pts = (px_cur - core_p.entry_price)/mult if dir_c == "LONG" else (core_p.entry_price - px_cur)/mult
                            rate_c = get_eur_rate(valuta_c, prezzi_live)
                            pnl_eur = raw_pts * core_p.size * valore_punto * rate_c
                            sign_p = "+" if pnl_eur >= 0 else ""
                            sz_c = int(core_p.size) if core_p.size == int(core_p.size) else core_p.size
                            pnl_str = f" Core ({sz_c}) [PnL: {sign_p}{pnl_eur:.0f} €]"
                        msg = f"ℹ️ Riconciliazione IG: Nessuna posizione su IG per {nome}. Resetto motore a FLAT.{pnl_str}"
                    else:
                        msg = f"ℹ️ Riconciliazione IG: Chiusura {nome} confermata a FLAT."
                    print_log(nome, msg)
                    storico.append(f"[{ora_str}] {msg}")
                    for core_p_rm in engine.pm.get_all_core_positions():
                        if core_p_rm.ticket:
                            rimuovi_deal_trend(None, epic, core_p_rm.ticket, label=f"{nome} Reset to FLAT Core")
                    for inc in engine.pm.increments:
                        if inc.ticket:
                            rimuovi_deal_trend(None, epic, inc.ticket, label=f"{nome} Reset to FLAT Incr")
                    engine.pm.core_position = None
                    engine.pm.core_extra_positions = []
                    engine.pm.increments = []
                    engine.trailing_sl_core = None
                    engine.trailing_sl_incr = None
                    engine.is_running = False
                    engine.current_direction = "FLAT"
                    engine.reset()
                    storico_aggiornato = True
            
            if storico_aggiornato:
                core_dict = [p.to_dict() for p in engine.pm.get_all_core_positions()]
                incr_dict = [p.to_dict() for p in engine.pm.increments]
                up_dict = {
                    "posizioni_core": core_dict,
                    "posizioni_incr": incr_dict,
                    "trailing_sl_core": engine.trailing_sl_core,
                    "trailing_sl_incr": engine.trailing_sl_incr,
                    "signal_candle_active": getattr(engine, "signal_candle_active", False),
                    "signal_stop_price": getattr(engine, "signal_stop_price", None),
                    "signal_candle_tk_active": getattr(engine, "signal_candle_tk_active", False),
                    "signal_stop_price_tk": getattr(engine, "signal_stop_price_tk", None),
                    "core_ref_line": getattr(engine, "core_ref_line", "KJ"),
                    "core_ref_value": getattr(engine, "core_ref_value", None),
                    "storico_wip_trend": storico[-30:],
                    **_af_state_dict(engine)
                }

                if engine.pm.core_position:
                    up_dict["stato"] = engine.pm.core_position.direction
                    up_dict["direzione"] = engine.pm.core_position.direction
                    up_dict["attivo"] = True
                    up_dict["tipo_strategia"] = "TREND"
                elif not engine.pm.core_position and not engine.pm.increments:
                    engine.is_running = False
                    engine.current_direction = "FLAT"
                    engine.reset()
                    up_dict["stato"] = "FLAT"
                    up_dict["direzione"] = ""
                    if not auto_restart:
                        up_dict["attivo"] = False
                aggiorna_memoria(nome, up_dict)

        # -------------------------------------------------------------
        # GESTIONE AUTOMATICA PAUSA ROLLOVER
        # -------------------------------------------------------------
        in_rollover = is_rollover_active()
        is_sosp_rollover = dati.get("sospeso_rollover", False)
        if in_rollover and not is_sosp_rollover:
            msg_ora = "21:58" if now_it().weekday() == 6 else "22:45"
            print_log(nome, f"🌙 INIZIO PAUSA ROLLOVER ({msg_ora}): Stop live congelati e ingressi sospesi per protezione spread.")
            aggiorna_memoria(nome, {"sospeso_rollover": True})
            dati["sospeso_rollover"] = True
        elif not in_rollover and is_sosp_rollover:
            print_log(nome, "☀️ FINE PAUSA ROLLOVER (00:15): Ripristino controlli attivi.")
            aggiorna_memoria(nome, {"sospeso_rollover": False})
            dati["sospeso_rollover"] = False

        # -------------------------------------------------------------
        # FASE 1: CONTROLLO STOP LOSS LIVE INTRACANDELA (0 Chiamate API)
        # -------------------------------------------------------------
        if not in_rollover:
            live_px = prezzi_live.get(nome)
            if live_px and isinstance(live_px, (int, float)) and engine.is_running and engine.current_direction != "FLAT":
                live_events = engine.check_live_stops(live_px)
                if live_events:
                    processa_eventi_engine(nome, engine, live_events, epic, valuta, size_i, headers, dec, auto_restart, dati)
                elif dati.get("af_entry_stop_price") is not None and engine.af_entry_stop_price is None:
                    aggiorna_memoria(nome, {"af_entry_stop_price": None, "af_entry_stop_kind": None})
                    dati["af_entry_stop_price"] = None
                    dati["af_entry_stop_kind"] = None

        # -------------------------------------------------------------
        # FASE 2: TIMING FINE CANDELA (Accumulo candele da tick streaming IG)
        # -------------------------------------------------------------
        trigger_attivo = dati.get("trigger_start_attivo", False)
        has_no_core = (engine.pm.core_position is None) if (engine and hasattr(engine, 'pm')) else True
        needs_start = (dati.get("needs_manual_start", False) or (is_attivo and has_no_core and not dati.get("posizioni_core") and direzione in ("LONG", "SHORT"))) and not trigger_attivo
        
        # Nel weekend (mercati chiusi fino a domenica 21:45), nessuna candela chiude
        if is_weekend_active():
            if dati.get("needs_manual_start", False):
                msg_blocco = "🛑 Avvio Trend ANNULLATO: richiesta pervenuta durante il Weekend (mercati chiusi). Riprova domenica sera dopo le 23:00."
                print_log(nome, msg_blocco)
                invia_notifica("🛑 AVVIO RESPINTO (WEEKEND)", f"[{nome}] {msg_blocco}", "alert")
                engine.reset()
                aggiorna_memoria(nome, {
                    "attivo": False,
                    "stato": "FLAT",
                    "direzione": "",
                    "errore_avvio": True,
                    "needs_manual_start": False,
                    "msg_manuale": msg_blocco
                })
            continue

        live_px = prezzi_live.get(nome)
        if not live_px or not isinstance(live_px, (int, float)):
            continue

        candele_locali = carica_candele_locali(nome, tf)
        if not candele_locali and not needs_start and not trigger_attivo:
            continue

        is_candle_just_closed = (nome, tf) in candele_appena_chiuse
        if not is_candle_just_closed and not needs_start and not trigger_attivo:
            continue

        # Riallinea sempre storico, TK21 e KJ55 in RAM e in memoria prima di ogni avvio/trigger/candle_close
        tk_val, kj_val = _riallinea_engine_da_candele(engine, candele_locali, is_candle_just_closed=is_candle_just_closed)
        
        # Salva SEMPRE tk, kj e il timestamp della candela
        snapshot_time = candele_locali[-1].get("snapshotTime", "") if candele_locali else ""
        aggiorna_memoria(nome, {
            "current_tk": tk_val, 
            "current_kj": kj_val,
            "core_ref_line": getattr(engine, "core_ref_line", "KJ"),
            "core_ref_value": getattr(engine, "core_ref_value", None),
            "signal_candle_active": getattr(engine, "signal_candle_active", False),
            "signal_stop_price": getattr(engine, "signal_stop_price", None),
            "last_candle_time": snapshot_time
        })

        
        # -------------------------------------------------------------
        # PROTEZIONE SPREAD ROLLOVER: Candele e KJ calcolate regolarmente,
        # ma aperture trade ed esecuzioni a mercato congelate fino alle 00:15
        # -------------------------------------------------------------
        if in_rollover:
            if dati.get("needs_manual_start", False):
                finestra_ro = "21:58 - 00:15" if now_it().weekday() == 6 else "22:45 - 00:15"
                msg_blocco = f"🛑 Avvio Trend ANNULLATO: richiesta pervenuta durante la Pausa Rollover ({finestra_ro}). Operatività a mercato congelata per tutela spread IG. Riprova alle 00:15."
                print_log(nome, msg_blocco)
                invia_notifica("🛑 AVVIO RESPINTO (ROLLOVER)", f"[{nome}] {msg_blocco}", "alert")
                engine.reset()
                aggiorna_memoria(nome, {
                    "attivo": False,
                    "stato": "FLAT",
                    "direzione": "",
                    "errore_avvio": True,
                    "needs_manual_start": False,
                    "msg_manuale": msg_blocco
                })
            continue

        pos_core = dati.get("posizioni_core", [])
        pos_incr = dati.get("posizioni_incr", [])
        
        if not engine.is_running and (pos_core or pos_incr or (stato_corrente in ("LONG", "SHORT")) or (auto_restart and not trigger_attivo)):
            engine.is_running = True
            engine.current_direction = stato_corrente if stato_corrente in ("LONG", "SHORT") else ("FLAT" if auto_restart else direzione)
            _sync_engine_state_from_mem(engine, dati, engine.current_direction)

        valuta = CONFIG_STRUMENTI[nome]["valuta"]
        dec = CONFIG_STRUMENTI[nome]["decimali"]
        
        # -------------------------------------------------------------
        # FASE 2-B: CONTROLLO ED ESECUZIONE TRIGGER CONDIZIONALE LIVE INTRACANDELA (STOP / LIMIT VIRTUALE)
        # -------------------------------------------------------------
        if trigger_attivo:
            trig_px = float(dati.get("trigger_start_prezzo", 0.0) or 0.0)
            trig_dir = (dati.get("trigger_start_direzione") or direzione or "LONG").upper()
            trig_tipo = str(dati.get("trigger_start_tipo") or "STOP").upper()
            if trig_tipo not in ("STOP", "LIMIT"):
                trig_tipo = "STOP"
            check_px = live_px if (live_px and isinstance(live_px, (int, float))) else 0.0

            cond_soddisfatta, trig_reason = valuta_trigger_trend(
                direction=trig_dir,
                trigger_tipo=trig_tipo,
                trigger_price=trig_px,
                live_price=check_px,
                kj_val=kj_val,
            )
            if trig_reason == "invalidated_kj":
                side_ntfy = "BUY" if trig_dir == "LONG" else "SELL"
                tf_lbl = format_tf_label(tf)
                ora_str = now_it().strftime("%d/%m %H:%M:%S")
                kj_txt = f"{kj_val:.{dec}f}" if kj_val is not None else "-"
                verso_kj = "scesa sotto" if trig_dir == "SHORT" else "salita sopra"
                msg_canc = f"⛔ {side_ntfy} {trig_tipo} @ {trig_px:.{dec}f} annullato ({tf_lbl}): KJ55 ({kj_txt}) {verso_kj} livello."
                storico = dati.get("storico_wip_trend", [])
                storico.append(f"[{ora_str}] {msg_canc}")
                engine.reset()
                aggiorna_memoria(nome, {
                    "attivo": False,
                    "stato": "FLAT",
                    "direzione": "",
                    "trigger_start_attivo": False,
                    "trigger_start_prezzo": None,
                    "trigger_start_direzione": None,
                    "trigger_start_tipo": None,
                    "trigger_start_tf": None,
                    "needs_manual_start": False,
                    "comando_reset": False,
                    "errore_avvio": False,
                    "msg_manuale": msg_canc,
                    "storico_wip_trend": storico[-30:],
                })
                print_log(nome, msg_canc)
                invia_notifica(
                    f"⛔ {side_ntfy} {trig_tipo} ANNULLATO {tf_lbl}",
                    f"[{nome}] Livello {trig_px:.{dec}f} invalidato: KJ55 {verso_kj} ({kj_txt}).",
                    "warning",
                )
                continue

            if not cond_soddisfatta and check_px > 0 and trig_px > 0:
                mult = CONFIG_STRUMENTI.get(nome, {}).get("moltiplicatore", 0.0001)
                dist_kj_pip = abs(check_px - kj_val) / mult if (kj_val is not None and mult) else 0.0
                ora_cur = time.time()
                if ora_cur - ULTIMO_LOG_ATTESA.get(f"{nome}_trig", 0) > 60:
                    ULTIMO_LOG_ATTESA[f"{nome}_trig"] = ora_cur
                    kj_txt = f"{kj_val:.{dec}f}" if kj_val is not None else "-"
                    nota_kj = " [KJ bloccante]" if trig_reason == "waiting_kj" else ""
                    print_log(
                        nome,
                        f"⏳ Trigger {trig_dir} {trig_tipo} in attesa {format_tf_label(tf)}: "
                        f"Prezzo live {check_px:.{dec}f} (Livello: {trig_px:.{dec}f}, KJ: {kj_txt}, Dist: {dist_kj_pip:.1f}p){nota_kj}.",
                    )

            if cond_soddisfatta:
                print_log(nome, f"🎯 TRIGGER {trig_dir} {trig_tipo} COLPITO LIVE A {check_px:.{dec}f}! Avvio ordine Core a mercato...")
                engine.reset_anti_frullo()
                pos = engine.start(check_px, trig_dir)
                ok, real_lvl, deal_id = invia_ordine_mercato(nome, epic, valuta, trig_dir, size_i, headers, dec, etichetta="[CORE-TRIG]")
                if ok:
                    pos.entry_price = real_lvl if real_lvl else check_px
                    pos.ticket = deal_id
                    pos.opened_at = time.time()
                    init_sl_t, init_kind_t = engine.compute_initial_entry_stop(pos.entry_price, trig_dir, is_af=False)
                    engine.af_entry_stop_price = init_sl_t
                    engine.af_entry_stop_kind = init_kind_t
                    ora_str = now_it().strftime("%d/%m %H:%M:%S")
                    mult = CONFIG_STRUMENTI.get(nome, {}).get("moltiplicatore", 0.0001)
                    dist_kj_pip = abs(pos.entry_price - kj_val) / mult if (kj_val is not None and mult) else 0.0
                    dist_str = f" (Distanza KJ: {dist_kj_pip:.1f} pip)" if kj_val is not None else ""
                    cap_str = f" [SL Cap 15p: {init_sl_t:.{dec}f}]" if (init_sl_t is not None and init_kind_t == "gold_cap") else ""
                    side_ntfy = "BUY" if trig_dir == "LONG" else "SELL"
                    msg = f"🎯 {side_ntfy} {trig_tipo} @ {pos.entry_price:.{dec}f}{dist_str}{cap_str} [Trigger: {trig_px:.{dec}f}]"
                    storico = dati.get("storico_wip_trend", [])
                    storico.append(f"[{ora_str}] {msg}")
                    aggiorna_memoria(nome, {
                        "attivo": True,
                        "stato": trig_dir,
                        "direzione": trig_dir,
                        "posizioni_core": [pos.to_dict()],
                        "posizioni_incr": [],
                        "core_candles_elapsed": 0,
                        "current_tk": engine.current_tk,
                        "current_kj": engine.current_kj,
                        "core_ref_line": getattr(engine, "core_ref_line", "KJ"),
                        "core_ref_value": getattr(engine, "core_ref_value", None),
                        "signal_candle_active": False,
                        "signal_stop_price": None,
                        "signal_candle_tk_active": False,
                        "signal_stop_price_tk": None,
                        "trigger_start_attivo": False,
                        "trigger_start_prezzo": None,
                        "trigger_start_direzione": None,
                        "trigger_start_tipo": None,
                        "trigger_start_tf": None,
                        "needs_manual_start": False,
                        "comando_reset": False,
                        "msg_manuale": "",
                        "storico_wip_trend": storico[-30:],
                        **_af_state_dict(engine),
                    })
                    print_log(nome, f"🎯 {side_ntfy} {trig_tipo} eseguito a {pos.entry_price:.{dec}f}{dist_str}.")
                    body_ntfy = f"[{nome}] a {pos.entry_price:.{dec}f}{dist_str} (Trigger: {trig_px:.{dec}f})"
                    invia_notifica(f"🎯 {side_ntfy} {trig_tipo} {format_tf_label(tf)}", body_ntfy, "dart")
                else:
                    engine.reset()
                    aggiorna_memoria(nome, {
                        "attivo": False,
                        "stato": "FLAT",
                        "errore_avvio": True,
                        "trigger_start_attivo": False,
                        "trigger_start_tipo": None,
                        "needs_manual_start": False,
                        "msg_manuale": f"🛑 Errore invio ordine IG per Trigger {trig_dir} {trig_tipo}"
                    })
                    print_log(nome, f"🛑 Errore invio ordine IG per Trigger {trig_dir} {trig_tipo}")
                continue
            else:
                continue

        # Se l'utente ha premuto AVVIA LONG/SHORT (needs_start), avviamo l'engine e l'ordine SUBITO a mercato
        if needs_start:
            px_live = prezzi_live.get(nome)
            closed_close = 0.0
            if candele_locali:
                try:
                    c_last = candele_locali[-1]
                    closed_close = (c_last['closePrice']['bid'] + c_last['closePrice']['ask']) / 2
                except Exception:
                    pass
            px_start = px_live if (px_live and isinstance(px_live, (int, float))) else closed_close
            
            # Controllo di sicurezza vincolante Kijun:
            # SHORT consentito SOLO se px_start <= kj_val
            # LONG consentito SOLO se px_start >= kj_val
            if kj_val is not None and px_start:
                if direzione == "SHORT" and px_start > kj_val:
                    msg_blocco = f"🛑 Avvio SHORT BLOCCATO: Prezzo ({px_start:.{dec}f}) > Kijun ({kj_val:.{dec}f}). Operazione non consentita."
                    print_log(nome, msg_blocco)
                    invia_notifica(f"🛑 AVVIO BLOCCATO {format_tf_label(tf)}", f"[{nome}] {msg_blocco}", "alert")
                    engine.reset()
                    aggiorna_memoria(nome, {
                        "attivo": False, 
                        "stato": "FLAT", 
                        "errore_avvio": True, 
                        "needs_manual_start": False, 
                        "msg_manuale": msg_blocco
                    })
                    continue
                elif direzione == "LONG" and px_start < kj_val:
                    msg_blocco = f"🛑 Avvio LONG BLOCCATO: Prezzo ({px_start:.{dec}f}) < Kijun ({kj_val:.{dec}f}). Operazione non consentita."
                    print_log(nome, msg_blocco)
                    invia_notifica(f"🛑 AVVIO BLOCCATO {format_tf_label(tf)}", f"[{nome}] {msg_blocco}", "alert")
                    engine.reset()
                    aggiorna_memoria(nome, {
                        "attivo": False, 
                        "stato": "FLAT", 
                        "errore_avvio": True, 
                        "needs_manual_start": False, 
                        "msg_manuale": msg_blocco
                    })
                    continue

            engine.reset_anti_frullo()
            pos = engine.start(px_start, direzione)
            ok, real_lvl, deal_id = invia_ordine_mercato(nome, epic, valuta, direzione, size_i, headers, dec, etichetta="[CORE]")
            if ok:
                pos.entry_price = real_lvl if real_lvl else px_start
                pos.ticket = deal_id
                pos.opened_at = time.time()
                init_sl_m, init_kind_m = engine.compute_initial_entry_stop(pos.entry_price, direzione, is_af=False)
                engine.af_entry_stop_price = init_sl_m
                engine.af_entry_stop_kind = init_kind_m
                ora_str = now_it().strftime("%d/%m %H:%M:%S")
                
                # Calcola distanza da KJ in pip per arricchire il log e differenziare la notifica
                mult = CONFIG_STRUMENTI.get(nome, {}).get("moltiplicatore", 0.0001)
                dist_kj_pip = abs(pos.entry_price - kj_val) / mult if (kj_val is not None and mult) else 0.0
                dist_str = f" (Distanza KJ: {dist_kj_pip:.1f} pip)" if kj_val is not None else ""
                cap_str_m = f" [SL Cap 15p: {init_sl_m:.{dec}f}]" if (init_sl_m is not None and init_kind_m == "gold_cap") else ""
                
                msg = f"🚀 Open Core {direzione} a {pos.entry_price:.{dec}f}{dist_str}{cap_str_m}"
                aggiorna_memoria(nome, {
                    "attivo": True,
                    "stato": direzione, 
                    "direzione": direzione, 
                    "posizioni_core": [pos.to_dict()], 
                    "posizioni_incr": [], 
                    "core_candles_elapsed": 0,
                    "current_tk": engine.current_tk,
                    "current_kj": engine.current_kj,
                    "core_ref_line": getattr(engine, "core_ref_line", "KJ"),
                    "core_ref_value": getattr(engine, "core_ref_value", None),
                    "signal_candle_active": False,
                    "signal_stop_price": None,
                    "signal_candle_tk_active": False,
                    "signal_stop_price_tk": None,
                    "needs_manual_start": False,
                    "comando_reset": False,
                    "msg_manuale": "",
                    "storico_wip_trend": [f"[{ora_str}] {msg}"],
                    **_af_state_dict(engine),
                })
                print_log(nome, f"🚀 Open Core {direzione} a {pos.entry_price:.{dec}f}{dist_str}.")
                body_core_ntfy = f"[{nome}] {direzione} a {pos.entry_price:.{dec}f}{dist_str}"
                invia_notifica(f"🚀 OPEN CORE {format_tf_label(tf)}", body_core_ntfy, "rocket")
            else:
                engine.reset()
                aggiorna_memoria(nome, {"attivo": False, "stato": "FLAT", "errore_avvio": True, "needs_manual_start": False})
            continue

        # Se eravamo FLAT e non c'è needs_start e non c'è auto_restart, abbiamo solo aggiornato le linee, possiamo saltare il calcolo trading
        if not engine.is_running and not auto_restart:
            continue

        # Estrai candela chiusa (l'ultima nel buffer locale)
        if not candele_locali:
            continue
        last = candele_locali[-1]
        try:
            bid_o, ask_o = last['openPrice']['bid'], last['openPrice']['ask']
            bid_h, ask_h = last['highPrice']['bid'], last['highPrice']['ask']
            bid_l, ask_l = last['lowPrice']['bid'], last['lowPrice']['ask']
            bid_c, ask_c = last['closePrice']['bid'], last['closePrice']['ask']
            closed_candle = Candle((bid_o+ask_o)/2, (bid_h+ask_h)/2, (bid_l+ask_l)/2, (bid_c+ask_c)/2)
        except Exception:
            continue
            
        # Alimenta la candela all'Engine
        events = engine.on_candle_close(closed_candle, next_open_price=closed_candle.close)
        processa_eventi_engine(nome, engine, events, epic, valuta, size_i, headers, dec, auto_restart, dati)

if __name__ == "__main__":
    try:
        lock_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        porta_unica = 15000 + int(hashlib.md5(f"{NOME_CONTO}_TREND".encode()).hexdigest(), 16) % 40000
        lock_socket.bind(("127.0.0.1", porta_unica))
    except socket.error:
        print(f"\n🚨 ERRORE CRITICO: Il Motore Trend per il conto '{NOME_CONTO}' è già in esecuzione!")
        sys.exit()

    print(f"🚀 Avvio Motore Trend Multi-Timeframe per il conto {NOME_CONTO}...")
    carica_live_tracker()
    
    # Eseguiamo un ciclo immediato all'avvio per forzare le inizializzazioni
    try:
        esegui_ciclo_trend()
    except Exception as e:
        print(f"Errore primo ciclo Trend: {e}")
        traceback.print_exc()

    while True:
        try:
            esegui_ciclo_trend()
        except Exception as e:
            print(f"Errore ciclo Trend: {e}")
            traceback.print_exc()

        try:
            from Sistema.sync_settimanale import controlla_schedulazione_settimanale
            controlla_schedulazione_settimanale(NOME_CONTO)
        except Exception:
            pass

        time.sleep(2.0)
