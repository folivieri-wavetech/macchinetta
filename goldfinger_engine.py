import os
import sys
import time
import json
import uuid
import requests
import datetime
from dotenv import dotenv_values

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

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
CONTO_DIR = os.path.join(ROOT_DIR, "DANY_REALE")
if not os.path.exists(CONTO_DIR):
    CONTO_DIR = "/data/DANY_REALE"

ENV_FILE = os.path.join(CONTO_DIR, ".env")
TOKEN_FILE = os.path.join(CONTO_DIR, "token_ig.json")
STATO_FILE = os.path.join(CONTO_DIR, "stato_sistema.json")
POSIZIONI_FILE = os.path.join(CONTO_DIR, "posizioni_aperte.json")
CONFIG_GOLDFINGER_FILE = os.path.join(CONTO_DIR, "config_goldfinger.json")
STATO_GOLDFINGER_FILE = os.path.join(CONTO_DIR, "stato_goldfinger.json")
LOG_FILE = os.path.join(CONTO_DIR, "goldfinger.log")

EPIC_GOLD = "CS.D.CFEGOLD.CBE.IP"
VALUTA_GOLD = "EUR"
BASE_URL = "https://api.ig.com/gateway/deal"

def print_log(messaggio):
    ora = now_it().strftime("%d/%m %H:%M:%S")
    riga = f"[{ora}] [GOLDFINGER] {messaggio}"
    print(riga)
    try:
        righe = []
        if os.path.exists(LOG_FILE):
            with open(LOG_FILE, "r", encoding="utf-8") as f:
                righe = f.readlines()
        righe.append(riga + "\n")
        if len(righe) > 2000:
            righe = righe[-2000:]
        with open(LOG_FILE, "w", encoding="utf-8") as f:
            f.writelines(righe)
    except Exception:
        pass

# --- ANTI-FLOOD & CIRCUIT BREAKER ENGINE PER NOTIFICHE PUSH GOLDFINGER ---
def invia_notifica(titolo, messaggio, tags="trophy", cooldown_identico_sec=60, max_notifiche_minuto=20):
    try:
        cfg = dotenv_values(ENV_FILE)
        topic = cfg.get("NTFY_TOPIC")
        if not topic:
            return

        try:
            from Sistema.notifiche_manager import invia_notifica as invia_notifica_centralizzata
            ok, dett = invia_notifica_centralizzata(
                topic=topic,
                titolo=titolo,
                messaggio=messaggio,
                tags=tags,
                prioritario=True,
                prefisso_conto="GOLDFINGER",
                cooldown_dedup_sec=cooldown_identico_sec
            )
            if not ok and "Sospensione attiva" in dett:
                scrivi_log(f"🛡️ [CIRCUIT BREAKER GF] {dett}")
            return
        except Exception:
            pass

        # Fallback
        ora = now_it().strftime("%H:%M:%S")
        body = f"[{ora}] {messaggio}"
        headers = {"Title": f"[GOLDFINGER] {titolo}".encode('utf-8'), "Tags": tags, "Priority": "high"}
        requests.post(f"https://ntfy.sh/{topic}", data=body.encode('utf-8'), headers=headers, timeout=5)
    except Exception:
        pass

class GoldfingerEngine:
    def __init__(self):
        self.cfg = dotenv_values(ENV_FILE)
        self.api_key = self.cfg.get("IG_API_KEY")
        self.target_account_id = self.cfg.get("IG_ACCOUNT_ID", "DUACG").strip()
        self.ultimo_tentativo_ordine = 0
        self.ultimo_fallback_markets = 0
        self.cache_prezzo_live = (None, None)
        self.carica_stato()

    def carica_token(self):
        if not os.path.exists(TOKEN_FILE):
            return None, None
        try:
            with open(TOKEN_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
                return d.get("CST"), d.get("X-SECURITY-TOKEN")
        except Exception:
            return None, None

    def get_auth_headers(self, version="1"):
        cst, xst = self.carica_token()
        return {
            "X-IG-API-KEY": self.api_key,
            "CST": cst,
            "X-SECURITY-TOKEN": xst,
            "Version": str(version),
            "Content-Type": "application/json",
            "Accept": "application/json"
        }

    def carica_config(self):
        if not os.path.exists(CONFIG_GOLDFINGER_FILE):
            return {}
        try:
            with open(CONFIG_GOLDFINGER_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def salva_config(self, cfg_data):
        try:
            tmp = f"{CONFIG_GOLDFINGER_FILE}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg_data, f, indent=4)
            os.replace(tmp, CONFIG_GOLDFINGER_FILE)
        except Exception as e:
            print_log(f"⚠️ Errore salvataggio config_goldfinger: {e}")

    def carica_stato(self):
        if os.path.exists(STATO_GOLDFINGER_FILE):
            try:
                with open(STATO_GOLDFINGER_FILE, "r", encoding="utf-8") as f:
                    self.stato = json.load(f)
                    return
            except Exception:
                pass
        self.stato = {
            "attivo": False,
            "stato_operativo": "IDLE", # IDLE, ARMED_ROLLOVER, RUNNING
            "livello_1_prezzo": None,
            "passo_pip": 6.0,
            "size_scaglione": 3,
            "delta_totale": 0,
            "scaglioni": [],
            "ts_manuale": None,
            "tp_manuale": None,
            "minimo_discesa": None,
            "minimo_precedente": None,
            "pnl_sessione": 0.0,
            "totale_incassato": 0.0,
            "storico_operazioni": [],
            "ultimo_prezzo_bid": None,
            "ultimo_prezzo_ask": None,
            "massimo_ora_in_corso": None,
            "massimo_ora_chiusa": None,
            "ora_corrente_h1": None,
            "ultimo_aggiornamento": now_it().strftime("%Y-%m-%d %H:%M:%S")
        }

    def salva_stato(self):
        self.stato["ultimo_aggiornamento"] = now_it().strftime("%Y-%m-%d %H:%M:%S")
        try:
            tmp = f"{STATO_GOLDFINGER_FILE}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.stato, f, indent=4)
            os.replace(tmp, STATO_GOLDFINGER_FILE)
        except Exception as e:
            print_log(f"⚠️ Errore salvataggio stato_goldfinger: {e}")

    def is_in_rollover(self):
        t = now_it().time()
        # Finestra di salvaguardia spread serale: 22:55 - 00:15
        if t >= datetime.time(22, 55) or t < datetime.time(0, 15):
            return True
        return False

    def calcola_scaglioni_interi(self, pz_start, passo, size_unit, delta_tot):
        if delta_tot <= 0 or pz_start is None or pz_start <= 0:
            return []
        
        num_scaglioni = max(1, delta_tot // size_unit)
        sizes = [int(size_unit)] * num_scaglioni
        residuo = delta_tot - sum(sizes)
        if residuo > 0:
            sizes[-1] += int(residuo)
            
        scaglioni = []
        for i, sz in enumerate(sizes):
            pz_lvl = round(pz_start - (i * passo), 2)
            scaglioni.append({
                "numero": i + 1,
                "prezzo_target": pz_lvl,
                "size": int(sz),
                "stato": "IN_ATTESA", # IN_ATTESA, APERTO, PROTETTO_BE, CHIUSO
                "deal_id": None,
                "open_price": None,
                "sl_price": None,
                "tp_price": None,
                "opened_at": None
            })
        return scaglioni

    def ottieni_prezzo_live_gold(self):
        # 1. Prova da stato_sistema.json di DANY_REALE se recente (< 15s)
        if os.path.exists(STATO_FILE):
            try:
                if (time.time() - os.path.getmtime(STATO_FILE)) < 20:
                    with open(STATO_FILE, "r", encoding="utf-8") as f:
                        d_st = json.load(f)
                        p_ba = d_st.get("prezzi_bid_ask", {}).get("Spot Gold")
                        if p_ba and "bid" in p_ba and "ask" in p_ba:
                            self.cache_prezzo_live = (float(p_ba["bid"]), float(p_ba["ask"]))
                            return self.cache_prezzo_live
            except Exception:
                pass

        # 2. Prova da posizioni_aperte.json di DANY_REALE se presente Spot Gold
        if os.path.exists(POSIZIONI_FILE):
            try:
                if (time.time() - os.path.getmtime(POSIZIONI_FILE)) < 20:
                    with open(POSIZIONI_FILE, "r", encoding="utf-8") as f:
                        pos_arr = json.load(f)
                        for p in pos_arr:
                            if "GOLD" in str(p.get("instrument", "")).upper() or "CFDGOLD" in str(p.get("epic", "")).upper():
                                b_val, o_val = p.get("bid"), p.get("offer")
                                if b_val and o_val:
                                    self.cache_prezzo_live = (float(b_val), float(o_val))
                                    return self.cache_prezzo_live
            except Exception:
                pass

        # 3. Prova dai feed streaming Lightstreamer degli altri conti condivisi (zero API IG)
        for c_demo in ["FIORDOK_DEMO", "BONGIOLO_DEMO", "DANY_DEMO"]:
            cand_paths = [
                os.path.join(ROOT_DIR, c_demo, "stato_sistema.json"),
                os.path.join("/data", c_demo, "stato_sistema.json"),
            ]
            for cp in cand_paths:
                if os.path.exists(cp):
                    try:
                        if (time.time() - os.path.getmtime(cp)) < 20:
                            with open(cp, "r", encoding="utf-8") as f_demo:
                                d_demo = json.load(f_demo)
                                p_ba = d_demo.get("prezzi_bid_ask", {}).get("Spot Gold")
                                if p_ba and "bid" in p_ba and "ask" in p_ba:
                                    self.cache_prezzo_live = (float(p_ba["bid"]), float(p_ba["ask"]))
                                    return self.cache_prezzo_live
                    except Exception:
                        pass

        # 4. Fallback a chiamata diretta /markets (MASSIMA PROTEZIONE ANTI-FLOOD: max 1 volta ogni 5 secondi!)
        now_t = time.time()
        if (now_t - self.ultimo_fallback_markets) < 5.0:
            return self.cache_prezzo_live
            
        self.ultimo_fallback_markets = now_t
        headers = self.get_auth_headers("3")
        try:
            r = requests.get(f"{BASE_URL}/markets/{EPIC_GOLD}", headers=headers, timeout=5)
            if r.status_code == 200:
                snap = r.json().get("snapshot", {})
                bid = snap.get("bid")
                offer = snap.get("offer")
                if bid and offer:
                    self.cache_prezzo_live = (float(bid), float(offer))
                    return self.cache_prezzo_live
            elif r.status_code == 401:
                print_log("🔄 Token non valido su /markets: ricarico credenziali...")
                self.carica_token()
        except Exception:
            pass
            
        return self.cache_prezzo_live

    def apri_short_mercato(self, size, numero_scaglione=None):
        now_t = time.time()
        if (now_t - self.ultimo_tentativo_ordine) < 1.0:
            # Salvaguardia anti-flood: rispetta almeno 1.0s tra ordini consecutivi
            return False, None, None
        self.ultimo_tentativo_ordine = now_t

        headers = self.get_auth_headers("2")
        payload = {
            "epic": EPIC_GOLD,
            "expiry": "-",
            "direction": "SELL",
            "size": str(int(size)),
            "orderType": "MARKET",
            "guaranteedStop": "false",
            "forceOpen": "true",
            "currencyCode": VALUTA_GOLD
        }
        lbl_sc = f" [Difesa {numero_scaglione}]" if numero_scaglione else ""
        try:
            r = requests.post(f"{BASE_URL}/positions/otc", headers=headers, json=payload, timeout=5)
            if r.status_code == 200:
                deal_ref = r.json().get("dealReference")
                print_log(f"📤 Ordine SHORT inviato a IG{lbl_sc} [dealRef: {deal_ref}]. Avvio verifica rapida (max 3 tentativi da 1s)...")

                # Verifica rapida e reattiva: 3 tentativi a intervalli di 1.0 secondo (max 3s totali invece di 25s!)
                for tentativo in range(1, 4):
                    time.sleep(1.0)
                    try:
                        r_conf = requests.get(f"{BASE_URL}/confirms/{deal_ref}", headers=self.get_auth_headers("1"), timeout=4)
                        if r_conf.status_code == 200:
                            c_data = r_conf.json()
                            deal_status = c_data.get("dealStatus")
                            if deal_status == "ACCEPTED":
                                deal_id = c_data.get("dealId")
                                level = float(c_data.get("level", 0.0))
                                print_log(f"✅ Eseguito SHORT a mercato{lbl_sc} (confermato al tentativo {tentativo}/3): {size} contratti @ {level:.2f} [ID: {deal_id}]")
                                return True, deal_id, level
                            elif deal_status == "REJECTED":
                                reason = c_data.get("reason", "UNKNOWN_REASON")
                                print_log(f"🛑 [TENTATIVO {tentativo}/3] Ordine SHORT respinto da IG{lbl_sc}: {reason}")
                                break
                            else:
                                print_log(f"⏳ [TENTATIVO {tentativo}/3] Deal {deal_ref} in elaborazione IG (stato: {deal_status}). Attesa 1s...")
                        elif r_conf.status_code == 401:
                            print_log("🔄 Token IG non valido durante verifica conferma: ricarico credenziali...")
                            self.carica_token()
                        else:
                            print_log(f"⚠️ [TENTATIVO {tentativo}/3] Risposta HTTP {r_conf.status_code} da IG su /confirms/{deal_ref}")
                    except Exception as e_conf:
                        print_log(f"⚠️ [TENTATIVO {tentativo}/3] Errore verifica conferma{lbl_sc}: {e_conf}")

                print_log(f"🛑 [ORDINE NON ESEGUITO] Difesa{lbl_sc} NON confermata dopo 3 tentativi rapidi su IG [dealRef: {deal_ref}].")
            else:
                print_log(f"⚠️ Errore invio ordine SHORT IG{lbl_sc}: HTTP {r.status_code} - {r.text}")
        except Exception as e:
            print_log(f"⚠️ Eccezione invio ordine SHORT{lbl_sc}: {e}")
        return False, None, None

    def chiudi_short_mercato(self, deal_id, size):
        headers = self.get_auth_headers("1")
        headers["_method"] = "DELETE"
        payload = {
            "dealId": str(deal_id),
            "direction": "BUY", # Per chiudere uno SHORT si compra
            "size": str(int(size)),
            "orderType": "MARKET"
        }
        try:
            r = requests.post(f"{BASE_URL}/positions/otc", headers=headers, json=payload, timeout=8)
            if r.status_code == 200:
                deal_ref = r.json().get("dealReference")
                for tent_conf in range(1, 5):
                    time.sleep(1.2)
                    r_conf = requests.get(f"{BASE_URL}/confirms/{deal_ref}", headers=self.get_auth_headers("1"), timeout=8)
                    if r_conf.status_code == 200:
                        c_data = r_conf.json()
                        st = c_data.get("dealStatus")
                        if st == "ACCEPTED":
                            lvl = float(c_data.get("level", 0.0))
                            pnl = float(c_data.get("profit", 0.0) or 0.0)
                            print_log(f"✅ Chiuso SHORT ({deal_id}): {size} contratti @ {lvl:.2f} [PnL: {pnl:+.2f} €]")
                            return True, lvl, pnl
                        elif st == "REJECTED":
                            print_log(f"❌ Rifiuto chiusura SHORT {deal_id}: {c_data.get('reason')}")
                            break
            else:
                err_text = r.text.upper()
                if any(k in err_text for k in ("POSITION_NOT_FOUND", "ALREADY_CLOSED", "ORDER_NOT_FOUND")):
                    print_log(f"ℹ️ Posizione SHORT {deal_id} già chiusa su IG.")
                    return True, 0.0, 0.0
                print_log(f"⚠️ Errore chiusura SHORT {deal_id}: HTTP {r.status_code} - {r.text}")
        except Exception as e:
            print_log(f"⚠️ Eccezione chiusura SHORT {deal_id}: {e}")
        return False, None, None

    def ciclo_operativo(self):
        config_ui = self.carica_config()
        is_attivo_ui = config_ui.get("attivo", False)
        
        # 1. GESTIONE STOP
        if not is_attivo_ui:
            if self.stato.get("attivo"):
                print_log("🛑 Rilevato comando STOP da Dashboard. Goldfinger si arresta e passa il controllo a manuale.")
                self.stato["attivo"] = False
                self.stato["stato_operativo"] = "IDLE"
                self.stato["scaglioni"] = []
                self.stato["minimo_discesa"] = None
                self.stato["ts_manuale"] = None
                self.stato["tp_manuale"] = None
                self.salva_stato()
            return

        # 2. GESTIONE AVVIO
        if not self.stato.get("attivo") and is_attivo_ui:
            # Mutua esclusione con Goldrush
            cfg_gr_path = os.path.join(CONTO_DIR, "config_goldrush.json")
            if os.path.exists(cfg_gr_path):
                try:
                    with open(cfg_gr_path, "r", encoding="utf-8") as f_gr:
                        if json.load(f_gr).get("attivo", False):
                            print_log("🛑 Blocco mutua esclusione: Goldrush è già attivo! Avvio Goldfinger annullato.")
                            config_ui["attivo"] = False
                            self.salva_config(config_ui)
                            return
                except Exception:
                    pass

            pz_start = config_ui.get("livello_1_prezzo")
            passo = float(config_ui.get("passo_pip", 6.0))
            sz = int(config_ui.get("size_scaglione", 3))
            delta = int(config_ui.get("delta_totale", 15))

            if pz_start is None or pz_start <= 0:
                if config_ui.get("tp_manuale"):
                    # Avvio in modalità sentinella TP su posizioni Short aperte
                    self.stato["attivo"] = True
                    self.stato["stato_operativo"] = "RUNNING"
                    self.stato["tp_manuale"] = float(config_ui.get("tp_manuale"))
                    self.stato["passo_pip"] = passo
                    self.stato["size_scaglione"] = sz
                    self.stato["delta_totale"] = delta
                    self.stato["scaglioni"] = []
                    self.salva_stato()
                    print_log(f"🚀 Goldfinger armato in sentinella TP Manuale @ {self.stato['tp_manuale']:.2f} su posizioni Short aperte.")
                    return
                print_log("🛑 Errore: Livello 1 non impostato o non valido. Avvio annullato.")
                config_ui["attivo"] = False
                with open(CONFIG_GOLDFINGER_FILE, "w", encoding="utf-8") as f:
                    json.dump(config_ui, f, indent=4)
                return

            bid_curr, _ = self.ottieni_prezzo_live_gold()
            if bid_curr and pz_start >= bid_curr:
                print_log(f"🛑 Blocco Sicurezza Goldfinger: Livello 1 ({pz_start:.2f}) >= Prezzo Live Bid ({bid_curr:.2f}). Avvio annullato: per uno Short a scendere il livello deve essere SOTTO il mercato.")
                config_ui["attivo"] = False
                with open(CONFIG_GOLDFINGER_FILE, "w", encoding="utf-8") as f:
                    json.dump(config_ui, f, indent=4)
                return

            self.stato["attivo"] = True
            self.stato["livello_1_prezzo"] = pz_start
            self.stato["passo_pip"] = passo
            self.stato["size_scaglione"] = sz
            self.stato["delta_totale"] = delta
            self.stato["scaglioni"] = self.calcola_scaglioni_interi(pz_start, passo, sz, delta)
            self.stato["minimo_discesa"] = None
            self.stato["minimo_precedente"] = None
            cfg_tp_init = config_ui.get("tp_manuale")
            self.stato["tp_manuale"] = float(cfg_tp_init) if (cfg_tp_init is not None and str(cfg_tp_init).strip() != "" and float(cfg_tp_init) > 0) else None
            self.salva_stato()
            print_log(f"🚀 GOLDFINGER AVVIATO: Livello 1 @ {pz_start:.2f}, Passo {passo} pip, Delta {delta} contratti ({len(self.stato['scaglioni'])} difese).")
            invia_notifica("AVVIO GOLDFINGER", f"Guardia avviata: Livello 1 a {pz_start:.2f}, Delta {delta} contratti.", "rocket")

        # 2b. GESTIONE AGGIORNAMENTO LIVELLO, PASSO, SIZE O DELTA A CALDO (se non ci sono posizioni aperte)
        if self.stato.get("attivo") and is_attivo_ui:
            cfg_pz1 = config_ui.get("livello_1_prezzo")
            stato_pz1 = self.stato.get("livello_1_prezzo")
            cfg_delta = config_ui.get("delta_totale")
            stato_delta = self.stato.get("delta_totale")
            cfg_passo = config_ui.get("passo_pip")
            stato_passo = self.stato.get("passo_pip")
            cfg_sz = config_ui.get("size_scaglione")
            stato_sz = self.stato.get("size_scaglione")

            diff_pz1 = (cfg_pz1 is not None and stato_pz1 is not None and abs(float(cfg_pz1) - float(stato_pz1)) > 0.01)
            diff_delta = (cfg_delta is not None and stato_delta is not None and int(cfg_delta) != int(stato_delta))
            diff_passo = (cfg_passo is not None and stato_passo is not None and abs(float(cfg_passo) - float(stato_passo)) > 0.01)
            diff_sz = (cfg_sz is not None and stato_sz is not None and int(cfg_sz) != int(stato_sz))

            if diff_pz1 or diff_delta or diff_passo or diff_sz:
                scaglioni_curr = self.stato.get("scaglioni", [])
                aperti_curr = [s for s in scaglioni_curr if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
                if not aperti_curr:
                    target_pz1 = float(cfg_pz1) if cfg_pz1 is not None else float(stato_pz1)
                    target_delta = int(cfg_delta) if cfg_delta is not None else int(stato_delta)
                    passo_c = float(cfg_passo) if cfg_passo is not None else float(stato_passo or 6.0)
                    sz_c = int(cfg_sz) if cfg_sz is not None else int(stato_sz or 3)

                    self.stato["livello_1_prezzo"] = target_pz1
                    self.stato["passo_pip"] = passo_c
                    self.stato["size_scaglione"] = sz_c
                    self.stato["delta_totale"] = target_delta
                    self.stato["scaglioni"] = self.calcola_scaglioni_interi(target_pz1, passo_c, sz_c, target_delta)
                    self.stato["minimo_discesa"] = None
                    self.stato["minimo_precedente"] = None
                    self.salva_stato()
                    print_log(f"🔄 Aggiornamento a caldo Goldfinger: Livello 1 = {target_pz1:.2f}, Passo = {passo_c} pip, Size = {sz_c}, Delta = {target_delta} contratti ({len(self.stato['scaglioni'])} difese)")
                    invia_notifica("AGGIORNAMENTO GOLDFINGER", f"Guardia ricalcolata a caldo: Livello 1 @ {target_pz1:.2f}, Passo {passo_c} pip, Size {sz_c}, Delta {target_delta} ({len(self.stato['scaglioni'])} difese).", "arrows_counterclockwise")

        # 2c. GESTIONE TS MANUALE (Override del Trailing Stop virtuale)
        cfg_ts_man = config_ui.get("ts_manuale")
        if cfg_ts_man is not None and str(cfg_ts_man).strip() != "":
            try:
                cfg_ts_man = round(float(cfg_ts_man), 2)
                if cfg_ts_man <= 0:
                    cfg_ts_man = None
            except (ValueError, TypeError):
                cfg_ts_man = None
        else:
            cfg_ts_man = None

        stato_ts_man = self.stato.get("ts_manuale")
        if stato_ts_man is not None:
            try:
                stato_ts_man = round(float(stato_ts_man), 2)
            except (ValueError, TypeError):
                stato_ts_man = None

        # CASO 1: TS MANUALE INSERITO O MODIFICATO DA CONFIG
        if cfg_ts_man is not None and (stato_ts_man is None or abs(cfg_ts_man - stato_ts_man) > 0.01):
            self.stato["ts_manuale"] = cfg_ts_man
            aperti_man = [s for s in self.stato.get("scaglioni", []) if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
            for s in aperti_man:
                s["sl_price"] = cfg_ts_man
            self.salva_stato()
            print_log(f"🎯 TS Manuale impostato a {cfg_ts_man:.2f}. Calcolo TS virtuale automatico DISABILITATO. Assegnato a {len(aperti_man)} difese in posizione.")
            invia_notifica("TS MANUALE ATTIVATO", f"TS Manuale impostato a {cfg_ts_man:.2f} per {len(aperti_man)} difese. Calcolo automatico disabilitato.", "dart")

        # CASO 2: ERA PIENO E TORNA VUOTO -> RICALCOLO DA CANDELA PRECEDENTE
        elif stato_ts_man is not None and cfg_ts_man is None:
            max_prec = self.stato.get("massimo_ora_chiusa")
            if max_prec is None:
                max_prec = self.stato.get("massimo_ora_in_corso")
            if max_prec is None:
                bid_tmp, _ = self.ottieni_prezzo_live_gold()
                max_prec = bid_tmp or 0.0

            ts_virtuale = round(float(max_prec) + 3.0, 2)
            self.stato["ts_manuale"] = None
            aperti_man = [s for s in self.stato.get("scaglioni", []) if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
            for s in aperti_man:
                s["sl_price"] = ts_virtuale
            self.salva_stato()
            print_log(f"🔄 TS Manuale disattivato (tornato vuoto). Ricalcolato TS virtuale da candela precedente (Max {float(max_prec):.2f} + 3p = {ts_virtuale:.2f}) per {len(aperti_man)} difese in posizione. Calcolo automatico RIABILITATO.")
            invia_notifica("TS AUTOMATICO RIPRISTINATO", f"TS Manuale rimosso. Ricalcolato TS virtuale da candela precedente a {ts_virtuale:.2f} per {len(aperti_man)} difese.", "arrows_counterclockwise")

        # 2d. GESTIONE TP MANUALE (Take Profit Virtuale su posizioni SHORT)
        cfg_tp_man = config_ui.get("tp_manuale")
        if cfg_tp_man is not None and str(cfg_tp_man).strip() != "":
            try:
                cfg_tp_man = round(float(cfg_tp_man), 2)
                if cfg_tp_man <= 0:
                    cfg_tp_man = None
            except (ValueError, TypeError):
                cfg_tp_man = None
        else:
            cfg_tp_man = None

        stato_tp_man = self.stato.get("tp_manuale")
        if stato_tp_man is not None:
            try:
                stato_tp_man = round(float(stato_tp_man), 2)
            except (ValueError, TypeError):
                stato_tp_man = None

        # CASO 1: TP MANUALE INSERITO O MODIFICATO DA CONFIG
        if cfg_tp_man is not None and (stato_tp_man is None or abs(cfg_tp_man - stato_tp_man) > 0.01):
            self.stato["tp_manuale"] = cfg_tp_man
            aperti_tp = [s for s in self.stato.get("scaglioni", []) if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
            for s in aperti_tp:
                s["tp_price"] = cfg_tp_man
            self.salva_stato()
            print_log(f"🎯 TP Manuale impostato a {cfg_tp_man:.2f} per {len(aperti_tp)} difese. Chiusura a mercato al raggiungimento del target.")
            invia_notifica("TP MANUALE ATTIVATO", f"TP Manuale impostato a {cfg_tp_man:.2f} per {len(aperti_tp)} difese.", "dart")

        # CASO 2: ERA PIENO E TORNA VUOTO -> DISATTIVAZIONE TP
        elif stato_tp_man is not None and cfg_tp_man is None:
            self.stato["tp_manuale"] = None
            aperti_tp = [s for s in self.stato.get("scaglioni", []) if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
            for s in aperti_tp:
                s["tp_price"] = None
            self.salva_stato()
            print_log("🔄 TP Manuale disattivato (tornato vuoto). Difese lasciate libere di correre verso il Trailing Stop.")
            invia_notifica("TP DISATTIVATO", "TP Manuale rimosso.", "arrows_counterclockwise")

        # 3. VERIFICA FINESTRA ROLLOVER
        if self.is_in_rollover():
            if self.stato.get("stato_operativo") != "ARMED_ROLLOVER":
                self.stato["stato_operativo"] = "ARMED_ROLLOVER"
                self.salva_stato()
                print_log("🌙 Pausa Rollover serale attiva (22:55 - 00:15). Monitoraggio silente senza nuovi ordini a mercato.")
            return
        else:
            if self.stato.get("stato_operativo") == "ARMED_ROLLOVER":
                self.stato["stato_operativo"] = "RUNNING"
                self.salva_stato()
                print_log("🟢 Fine Pausa Rollover. Guardia attiva e operativa a mercato.")

        # 4. LETTURA PREZZO LIVE
        bid, ask = self.ottieni_prezzo_live_gold()
        if not bid or not ask:
            return
        
        self.stato["ultimo_prezzo_bid"] = bid
        self.stato["ultimo_prezzo_ask"] = ask

        # Tracciamento del massimo della candela oraria in corso dai tick live (zero chiamate storiche API)
        ora_attuale = now_it().hour
        ora_memorizzata = self.stato.get("ora_corrente_h1")
        if ora_memorizzata != ora_attuale:
            # CAMBIO ORA: LA CANDELA H1 PRECEDENTE SI È CHIUSA!
            if self.stato.get("massimo_ora_in_corso") is not None:
                max_chiuso = self.stato["massimo_ora_in_corso"]
                self.stato["massimo_ora_chiusa"] = max_chiuso
                
                # ALLINEAMENTO TS DI TUTTE LE DIFESE APERTE SOLO E SOLTANTO A FINE CANDELA CHIUSA (SE NON DISABILITATO DA TS MANUALE)
                if self.stato.get("ts_manuale") is not None:
                    print_log(f"⏰ CANDELA CHIUSA (H1): Massimo definitivo = {max_chiuso:.2f}. TS Manuale ATTIVO ({float(self.stato['ts_manuale']):.2f}): calcolo automatico TS DISABILITATO, difese invariate.")
                else:
                    aperti_ora = [s for s in self.stato.get("scaglioni", []) if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
                    if aperti_ora:
                        ts_candela_chiusa = round(max_chiuso + 3.0, 2)
                        print_log(f"⏰ CANDELA ORARIA CHIUSA (H1): Massimo definitivo = {max_chiuso:.2f}. Nuovo TS equiparato per tutte le difese = {ts_candela_chiusa:.2f}")
                        for s in aperti_ora:
                            s["sl_price"] = ts_candela_chiusa
                            s["stato"] = "PROTETTO_BE"
                        self.salva_stato()
                        invia_notifica("CHIUSURA CANDELA H1", f"Candela chiusa (Max: {max_chiuso:.2f}). TS equiparato per {len(aperti_ora)} difese a {ts_candela_chiusa:.2f}", "bell")

            self.stato["massimo_ora_in_corso"] = bid
            self.stato["ora_corrente_h1"] = ora_attuale
        else:
            max_in_corso = self.stato.get("massimo_ora_in_corso")
            if max_in_corso is None or bid > max_in_corso:
                self.stato["massimo_ora_in_corso"] = bid

        scaglioni = self.stato.get("scaglioni", [])
        
        # RICONCILIAZIONE BIDIREZIONALE CON IG:
        # 1. Non riconcilia deal appena aperti (grace period di 60s o snapshot precedente all'apertura)
        # 2. Richiede almeno 3 cicli consecutivi di assenza prima di allineare a CHIUSO
        # 3. Ripristina ad APERTO deal marcati CHIUSO per errore che risultano invece ancora attivi su IG
        if os.path.exists(POSIZIONI_FILE):
            try:
                file_mtime = os.path.getmtime(POSIZIONI_FILE)
                if (time.time() - file_mtime) < 45.0:
                    with open(POSIZIONI_FILE, "r", encoding="utf-8") as f_pos:
                        pos_data = json.load(f_pos)
                    if isinstance(pos_data, list):
                        live_deals = {str(p.get("dealId")) for p in pos_data if p.get("dealId")}
                        reconciled = False
                        now_ts = time.time()
                        for s in scaglioni:
                            deal_id_str = str(s.get("deal_id", "") or "")
                            if not deal_id_str:
                                continue

                            # Ripristino: se marcato CHIUSO ma presente live su IG
                            if s.get("stato") in ("CHIUSO", "RECUPERATO_CHIUSO") and deal_id_str in live_deals:
                                print_log(f"🔄 Riconciliazione IG: Difesa {s.get('numero')} [dealId: {deal_id_str}] rilevata ancora attiva su IG! Ripristino stato APERTO.")
                                s["stato"] = "APERTO"
                                s["missed_count"] = 0
                                reconciled = True

                            # Chiusura verificata su IG
                            elif s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO"):
                                opened_at = float(s.get("opened_at", 0) or 0)
                                if (now_ts - opened_at) < 60.0 or file_mtime <= opened_at:
                                    continue

                                if deal_id_str not in live_deals:
                                    s["missed_count"] = s.get("missed_count", 0) + 1
                                    if s["missed_count"] >= 3:
                                        print_log(f"🔄 Riconciliazione IG: Difesa {s.get('numero')} [dealId: {deal_id_str}] confermata chiusa a mercato. Allineo stato interno a CHIUSO.")
                                        s["stato"] = "CHIUSO"
                                        s["missed_count"] = 0
                                        reconciled = True
                                else:
                                    s["missed_count"] = 0

                        if reconciled:
                            self.salva_stato()
            except Exception as e_rec:
                pass

        aperti = [s for s in scaglioni if s["stato"] in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
        
        # 5. TRACCIAMENTO DEL MINIMO DISCESA
        if aperti:
            if self.stato.get("minimo_discesa") is None:
                self.stato["minimo_discesa"] = bid
            else:
                if bid < self.stato["minimo_discesa"]:
                    self.stato["minimo_discesa"] = bid
            self.salva_stato()

        # 6. VERIFICA ENTRATE A SCAGLIONI IN DISCESA (RATCHET A GRADINI)
        passo = float(self.stato.get("passo_pip", 6.0))
        delta_totale = int(self.stato.get("delta_totale", 15))

        for idx, sc in enumerate(scaglioni):
            if sc["stato"] == "IN_ATTESA":
                if bid <= sc["prezzo_target"]:
                    # BLINDATURA 1: TETTO ASSOLUTO SIZE SUL DELTA TOTALE
                    contratti_in_essere = sum(
                        int(s.get("size", 0)) for s in scaglioni
                        if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO", "IN_VOLO")
                    )
                    size_da_aprire = int(sc.get("size", 3))
                    if (contratti_in_essere + size_da_aprire) > delta_totale:
                        print_log(f"🛑 BLOCCO DI SICUREZZA DELTA: contratti attivi ({contratti_in_essere}) + size ({size_da_aprire}) superano il Delta Max ({delta_totale}). Ordine Difesa {sc['numero']} bloccato.")
                        sc["stato"] = "NON_ESEGUITO"
                        self.salva_stato()
                        break

                    # BLINDATURA 2: LOCK IMMEDIATO STATO "IN_VOLO" (Zero duplicazioni ordini)
                    sc["stato"] = "IN_VOLO"
                    self.salva_stato()

                    # Invia ordine SHORT a mercato con verifica rapida
                    ok, deal_id, lvl = self.apri_short_mercato(size_da_aprire, numero_scaglione=sc.get("numero"))
                    if ok:
                        sc["stato"] = "APERTO"
                        sc["deal_id"] = deal_id
                        sc["open_price"] = lvl
                        sc["opened_at"] = time.time()
                        if self.stato.get("tp_manuale") is not None:
                            sc["tp_price"] = float(self.stato["tp_manuale"])
                        
                        # STOP LOSS DELLA DIFESA:
                        if self.stato.get("ts_manuale") is not None:
                            sc["sl_price"] = float(self.stato["ts_manuale"])
                            desc_ts = f"TS Manuale attivo ({sc['sl_price']:.2f})"
                        else:
                            # STOP LOSS DELLA DIFESA ANCORATO AL MASSIMO DELLA CANDELA H1 PRECEDENTE:
                            # Riferimento: Massimo candela precedente chiusa (+3 pip). Cap massimo di respiro: 20 pip da livello entry.
                            max_prec = self.stato.get("massimo_ora_chiusa")
                            if max_prec is None:
                                max_prec = self.stato.get("massimo_ora_in_corso", lvl)

                            target_ts = round(max_prec + 3.0, 2)
                            distanza_prec = round(target_ts - lvl, 2)

                            if distanza_prec > 20.0:
                                sc["sl_price"] = round(lvl + 20.0, 2)
                                desc_ts = f"Cap 20 pip da entry ({lvl:.2f} + 20p = {sc['sl_price']:.2f}, Max prec + 3p distava {distanza_prec:.1f}p)"
                            elif distanza_prec < passo:
                                sc["sl_price"] = round(lvl + passo, 2)
                                desc_ts = f"Passo minimo ({passo}p da entry = {sc['sl_price']:.2f})"
                            else:
                                sc["sl_price"] = target_ts
                                desc_ts = f"Max prec + 3p ({max_prec:.2f} + 3p = {sc['sl_price']:.2f}, dist: {distanza_prec:.1f}p)"

                            if ask and sc["sl_price"] <= ask:
                                sc["sl_price"] = round(ask + passo, 2)

                        # REGOLE SCENARIO B: I TS DELLE DIFESE NON SI TOCCANO IN CORSO D'ORA!
                        # Rimangono invariati per tutta l'ora e si allineano solo al cambio ora (:00:00).
                        print_log(f"🛡️ Difesa {sc['numero']} aperta @ {lvl:.2f}. TS assegnato: {sc['sl_price']:.2f} [{desc_ts}]. Difese precedenti INVARIATE fino a fine candela H1.")

                        invia_notifica("DIFESA SHORT ESEGUITA", f"Agganciata Difesa {sc['numero']} ({sc['size']} mini) @ {lvl:.2f} [TS: {sc['sl_price']:.2f}]", "heavy_minus_sign")
                        self.salva_stato()

                        # CONTROLLO RECUPERO DIFESE ROSSE PRECEDENTI
                        scaglioni_rossi = [s for s in scaglioni if s.get("numero") < sc.get("numero") and s.get("stato") == "NON_ESEGUITO"]
                        for sc_r in scaglioni_rossi:
                            # Verifica tetto Delta prima di qualsiasi recupero
                            contratti_curr = sum(
                                int(s.get("size", 0)) for s in scaglioni
                                if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO", "IN_VOLO")
                            )
                            sz_rec = int(sc_r.get("size", 3))
                            if (contratti_curr + sz_rec) > delta_totale:
                                print_log(f"🛑 BLOCCO RECUPERO: contratti attivi ({contratti_curr}) + recupero ({sz_rec}) superano il Delta Max ({delta_totale}). Recupero annullato.")
                                break

                            print_log(f"🔍 Rilevata Difesa {sc_r['numero']} NON ESEGUITA in precedenza (rosso). Tento il recupero a mercato al prezzo attuale ({bid:.2f})...")
                            sc_r["stato"] = "IN_VOLO"
                            self.salva_stato()

                            ok_rec, deal_id_rec, lvl_rec = self.apri_short_mercato(sz_rec, numero_scaglione=f"{sc_r['numero']} (RECUPERO)")
                            if ok_rec:
                                sc_r["stato"] = "RECUPERATO"
                                sc_r["deal_id"] = deal_id_rec
                                sc_r["open_price"] = lvl_rec
                                sc_r["sl_price"] = sc["sl_price"]
                                if self.stato.get("tp_manuale") is not None:
                                    sc_r["tp_price"] = float(self.stato["tp_manuale"])
                                sc_r["opened_at"] = time.time()
                                print_log(f"🟡 [RECUPERO COMPLETATO] Difesa {sc_r['numero']} recuperata a {lvl_rec:.2f} [ID: {deal_id_rec}]! Segnato GIALLO.")
                                invia_notifica("RECUPERO DIFESA", f"Difesa {sc_r['numero']} recuperata a mercato @ {lvl_rec:.2f}", "arrows_counterclockwise")
                                self.salva_stato()
                            else:
                                sc_r["stato"] = "NON_ESEGUITO"
                                print_log(f"⚠️ Recupero Difesa {sc_r['numero']} fallito anche al prezzo attuale. Rimane NON ESEGUITA (rosso).")
                                self.salva_stato()
                    else:
                        # Non eseguito: segna NON_ESEGUITO (pallino rosso) e sblocca lo stato per sicurezza
                        sc["stato"] = "NON_ESEGUITO"
                        print_log(f"🔴 Difesa {sc['numero']} marchiata NON_ESEGUITO. Il motore si ferma per questo livello per evitare duplicazioni.")
                        invia_notifica("DIFESA NON ESEGUITA", f"Difesa {sc['numero']} non eseguita su IG dopo 5 tentativi (25s).", "stop_sign")
                        self.salva_stato()
                    break # Gestisci un livello per tick

        # Ricalcola le posizioni aperte post-ingresso nel tick corrente
        aperti = [s for s in scaglioni if s["stato"] in ("APERTO", "PROTETTO_BE", "RECUPERATO")]

        # 7a. CHIUSURA TOTALE SHORT SU TAKE PROFIT MANUALE E RIARMO A TP - 5 PIP (OPZIONE 2)
        if self.stato.get("tp_manuale") is not None:
            tp_attivo = float(self.stato["tp_manuale"])

            # Raccoglie TUTTE le posizioni SHORT aperte su Spot Gold (sia manuali che Goldfinger)
            pos_short_da_chiudere = []
            seen_deals = set()
            tot_long_gold = 0

            if os.path.exists(POSIZIONI_FILE):
                try:
                    with open(POSIZIONI_FILE, "r", encoding="utf-8") as f_pos:
                        pos_arr = json.load(f_pos)
                        if isinstance(pos_arr, list):
                            for p in pos_arr:
                                inst = str(p.get("instrument", "")).upper()
                                epic = str(p.get("epic", "")).upper()
                                if "GOLD" in inst or "CFEGOLD" in epic:
                                    sz = int(float(p.get("size", 1)))
                                    d = str(p.get("direction", "")).upper()
                                    if d in ("BUY", "LONG"):
                                        tot_long_gold += sz
                                    elif d in ("SELL", "SHORT"):
                                        d_id = str(p.get("dealId", "")).strip()
                                        if d_id and d_id not in seen_deals:
                                            seen_deals.add(d_id)
                                            pos_short_da_chiudere.append({
                                                "deal_id": d_id,
                                                "size": sz,
                                                "open_price": float(p.get("openLevel", 0.0) or 0.0),
                                                "scaglione_num": None
                                            })
                except Exception:
                    pass

            for sc in aperti:
                d_id = str(sc.get("deal_id", "") or "").strip()
                if d_id and d_id not in seen_deals:
                    seen_deals.add(d_id)
                    pos_short_da_chiudere.append({
                        "deal_id": d_id,
                        "size": int(float(sc.get("size", 1))),
                        "open_price": float(sc.get("open_price", 0.0) or 0.0),
                        "scaglione_num": sc.get("numero")
                    })
                elif d_id:
                    for item in pos_short_da_chiudere:
                        if item["deal_id"] == d_id and item["scaglione_num"] is None:
                            item["scaglione_num"] = sc.get("numero")

            if pos_short_da_chiudere and ask <= tp_attivo:
                tot_size_chiusa = sum(p["size"] for p in pos_short_da_chiudere)
                print_log(f"🏆 TAKE PROFIT RAGGIUNTO: Prezzo Ask {ask:.2f} <= TP {tp_attivo:.2f}. Chiudo TUTTE le {len(pos_short_da_chiudere)} posizioni SHORT ({tot_size_chiusa} contratti) all'istante!")
                pnl_tot_tp = 0.0
                tutti_chiusi = True
                for p_sh in pos_short_da_chiudere:
                    ok, lvl_c, pnl = self.chiudi_short_mercato(p_sh["deal_id"], p_sh["size"])
                    if ok:
                        pnl_tot_tp += pnl
                        lbl_num = p_sh["scaglione_num"] if p_sh["scaglione_num"] is not None else "Manuale"
                        self.stato["storico_operazioni"].append({
                            "data": now_it().strftime("%d/%m %H:%M:%S"),
                            "scaglione": lbl_num,
                            "size": p_sh["size"],
                            "open": p_sh["open_price"],
                            "close": lvl_c,
                            "pnl": pnl,
                            "motivo": "TP_MANUALE"
                        })
                    else:
                        tutti_chiusi = False
                        print_log(f"🚨 ATTENZIONE: Chiusura IG non confermata per deal {p_sh['deal_id']} su TP. Ritento!")

                # Allinea gli scaglioni interni a CHIUSO
                for sc in aperti:
                    sc["stato"] = "RECUPERATO_CHIUSO" if sc.get("stato") == "RECUPERATO" else "CHIUSO"

                if not tutti_chiusi:
                    print_log("⚠️ Chiusura TP sospesa: alcune posizioni non sono ancora confermate chiuse su IG. Ritento al prossimo ciclo.")
                    self.salva_stato()
                    return

                self.stato["pnl_sessione"] += pnl_tot_tp
                self.stato["totale_incassato"] += pnl_tot_tp

                # RIARMO DELLA DIFESA A TP - 5 PIP (OPZIONE 2: RICALCOLO DELTA DAL PORTAFOGLIO LONG)
                passo = float(self.stato.get("passo_pip") or config_ui.get("passo_pip", 6.0))
                sz = int(self.stato.get("size_scaglione") or config_ui.get("size_scaglione", 3))

                # Opzione 2: Il delta scoperto corrisponde ai contratti Long residui in portafoglio
                if tot_long_gold > 0:
                    delta = int(tot_long_gold)
                else:
                    delta = int(self.stato.get("delta_totale") or config_ui.get("delta_totale", 15) or tot_size_chiusa)
                delta = max(delta, sz)

                soglia_riarmo = round(tp_attivo - 5.0, 2)
                desc_riarmo = f"TP ({tp_attivo:.2f}) - 5 pip"

                # Salvaguardia anti-trigger immediato: la nuova scala deve essere sempre sotto il bid attuale
                if bid and soglia_riarmo >= bid:
                    soglia_riarmo = round(bid - passo, 2)
                    desc_riarmo += f" (adeguato a {soglia_riarmo:.2f} sotto Bid live {bid:.2f})"

                nuovi_scaglioni = self.calcola_scaglioni_interi(soglia_riarmo, passo, sz, delta)

                self.stato["attivo"] = True
                self.stato["stato_operativo"] = "RUNNING"
                self.stato["livello_1_prezzo"] = soglia_riarmo
                self.stato["passo_pip"] = passo
                self.stato["size_scaglione"] = sz
                self.stato["delta_totale"] = delta
                self.stato["scaglioni"] = nuovi_scaglioni
                self.stato["minimo_discesa"] = None
                self.stato["minimo_precedente"] = tp_attivo
                self.stato["tp_manuale"] = None
                self.stato["ts_manuale"] = None
                self.salva_stato()

                # Sincronizza config_goldfinger.json per mantenere allineata la Dashboard in RUNNING
                cfg_sync = self.carica_config()
                cfg_sync["attivo"] = True
                cfg_sync["livello_1_prezzo"] = soglia_riarmo
                cfg_sync["delta_totale"] = delta
                cfg_sync["tp_manuale"] = None
                cfg_sync["ts_manuale"] = None
                cfg_sync["ultimo_tp_eseguito"] = tp_attivo
                cfg_sync["aggiornato_il"] = now_it().strftime("%Y-%m-%d %H:%M:%S")
                self.salva_config(cfg_sync)

                print_log(f"💰 Take Profit completato con successo: chiusi {tot_size_chiusa} contratti SHORT! Incassati netti: {pnl_tot_tp:+.2f} €.")
                print_log(f"🛡️ GUARDIA RIARMATA A TP - 5 PIP: Generata nuova scaletta da {soglia_riarmo:.2f} [{desc_riarmo}] in giù con Passo {passo}p, Size {sz}, Delta {delta} contratti da Long scoperti ({len(nuovi_scaglioni)} difese).")
                invia_notifica("TP RAGGIUNTO & DIFESA RIARMATA", f"Target {tp_attivo:.2f} raggiunto (Chiusi {tot_size_chiusa} SHORT, Gain: {pnl_tot_tp:+.2f} €). Guardia riarmata da {soglia_riarmo:.2f} (Delta {delta} contratti).", "shield")
                return

        # 7b. CHIUSURA TOTALE SHORT SU TRAILING STOP (RATCHET)
        if aperti:
            sl_list = [float(s["sl_price"]) for s in aperti if s.get("sl_price") is not None]
            if sl_list:
                ts_attivo = min(sl_list)
                if ask >= ts_attivo:
                    print_log(f"💥 RIMBALZO RILEVATO (TRAILING STOP): Prezzo Ask {ask:.2f} >= TS Attivo {ts_attivo:.2f}. Chiudo TUTTI gli SHORT all'istante!")
                    pnl_tot_rimbalzo = 0.0
                    tutti_chiusi = True
                    for sc in aperti:
                        ok, lvl_c, pnl = self.chiudi_short_mercato(sc["deal_id"], sc["size"])
                        if ok:
                            sc["stato"] = "RECUPERATO_CHIUSO" if sc.get("stato") == "RECUPERATO" else "CHIUSO"
                            pnl_tot_rimbalzo += pnl
                            self.stato["storico_operazioni"].append({
                                "data": now_it().strftime("%d/%m %H:%M:%S"),
                                "scaglione": sc["numero"],
                                "size": sc["size"],
                                "open": sc["open_price"],
                                "close": lvl_c,
                                "pnl": pnl,
                                "motivo": "TS_RATCHET"
                            })
                        else:
                            tutti_chiusi = False
                            print_log(f"🚨 ATTENZIONE: Chiusura IG non confermata per difesa {sc['numero']} (Deal {sc.get('deal_id')}). Ritento!")

                    if not tutti_chiusi:
                        print_log("⚠️ Riarmo sospeso: alcune posizioni non sono ancora confermate chiuse su IG. Ritento al prossimo ciclo.")
                        self.salva_stato()
                        return

                    self.stato["pnl_sessione"] += pnl_tot_rimbalzo
                    self.stato["totale_incassato"] += pnl_tot_rimbalzo
                    min_curr = self.stato.get("minimo_discesa")
                    self.stato["minimo_precedente"] = min_curr
                    self.stato["minimo_discesa"] = None

                    # RIARMO DELLA SECONDA ONDATA (Prima difesa non entrata - 3 pip)
                    prima_non_entrata = next((s for s in scaglioni if s["stato"] == "IN_ATTESA"), None)
                    passo = float(self.stato.get("passo_pip", 6.0))
                    sz = int(self.stato.get("size_scaglione", 3))
                    delta = int(self.stato.get("delta_totale", 18))

                    if prima_non_entrata and prima_non_entrata.get("prezzo_target"):
                        pz_rif = float(prima_non_entrata["prezzo_target"])
                        soglia_riarmo = round(pz_rif - 3.0, 2)
                        desc_riarmo = f"Prima difesa non entrata ({pz_rif:.2f}) - 3 pip"
                    elif min_curr is not None:
                        soglia_riarmo = round(min_curr - 5.0, 2)
                        desc_riarmo = f"Minimo assoluto discesa ({min_curr:.2f}) - 5 pip"
                    else:
                        soglia_riarmo = round(float(self.stato.get("livello_1_prezzo", 4128.0)) - 6.0, 2)
                        desc_riarmo = "Livello precedente - 6 pip"

                    # Salvaguardia anti-trigger immediato: la nuova scala deve essere sempre sotto il bid attuale
                    if bid and soglia_riarmo >= bid:
                        soglia_riarmo = round(bid - passo, 2)
                        desc_riarmo += f" (adeguato a {soglia_riarmo:.2f} sotto Bid live {bid:.2f})"

                    self.stato["scaglioni"] = self.calcola_scaglioni_interi(soglia_riarmo, passo, sz, delta)
                    self.stato["livello_1_prezzo"] = soglia_riarmo
                    self.stato["ts_manuale"] = None
                    self.stato["tp_manuale"] = None
                    print_log(f"💰 Chiusura TS completata. Incassati netti: {pnl_tot_rimbalzo:+.2f} €.")
                    print_log(f"🛡️ SECONDA ONDATA ARMATA: Generate {len(self.stato['scaglioni'])} difese ({delta} mini) da {soglia_riarmo:.2f} [{desc_riarmo}] in giù. TS e TP manuali azzerati.")
                    invia_notifica("SECONDA ONDATA ARMATA", f"Rigenerata scala completa: {len(self.stato['scaglioni'])} difese ({delta} contratti) da {soglia_riarmo:.2f} in giù. TS e TP manuali azzerati.", "shield")
                    self.salva_stato()

                    # Sincronizza config_goldfinger.json per mantenere allineata la UI e non sovrascrivere il riarmo
                    cfg_sync = self.carica_config()
                    cfg_sync["livello_1_prezzo"] = soglia_riarmo
                    cfg_sync["ts_manuale"] = None
                    cfg_sync["tp_manuale"] = None
                    cfg_sync["aggiornato_il"] = now_it().strftime("%Y-%m-%d %H:%M:%S")
                    self.salva_config(cfg_sync)
                    return

    def avvia_loop(self):
        print_log(f"🚀 Modulo Goldfinger Engine avviato in ascolto permanente per {self.target_account_id}...")
        consecutive_errors = 0
        while True:
            try:
                self.ciclo_operativo()
                consecutive_errors = 0
                # Se ci sono difese in attesa, reattività rapida a 0.5s per intercettare il tick
                has_waiting = any(s.get("stato") == "IN_ATTESA" for s in self.stato.get("scaglioni", []))
                time.sleep(0.5 if (self.stato.get("attivo") and has_waiting) else 1.5)
            except KeyboardInterrupt:
                print_log("🛑 Goldfinger Engine interrotto.")
                break
            except Exception as e:
                consecutive_errors += 1
                backoff = min(30, 5 * consecutive_errors)
                print_log(f"⚠️ Errore imprevisto nel ciclo Goldfinger ({consecutive_errors}° anomalia): {e}. Ripristino automatico e pausa di sicurezza di {backoff}s prima di riprendere...")
                time.sleep(backoff)

if __name__ == "__main__":
    engine = GoldfingerEngine()
    engine.avvia_loop()
