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
CONFIG_GOLDRUSH_FILE = os.path.join(CONTO_DIR, "config_goldrush.json")
STATO_GOLDRUSH_FILE = os.path.join(CONTO_DIR, "stato_goldrush.json")
LOG_FILE = os.path.join(CONTO_DIR, "goldrush.log")

EPIC_GOLD = "CS.D.CFEGOLD.CBE.IP"
VALUTA_GOLD = "EUR"
BASE_URL = "https://api.ig.com/gateway/deal"

def print_log(messaggio):
    ora = now_it().strftime("%d/%m %H:%M:%S")
    riga = f"[{ora}] [GOLDRUSH] {messaggio}"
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

def invia_notifica(titolo, messaggio, tags="zap", cooldown_identico_sec=60, max_notifiche_minuto=20):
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
                prefisso_conto="GOLDRUSH",
                cooldown_dedup_sec=cooldown_identico_sec
            )
            if not ok and "Sospensione attiva" in dett:
                print_log(f"🛡️ [CIRCUIT BREAKER GR] {dett}")
            return
        except Exception:
            pass

        ora = now_it().strftime("%H:%M:%S")
        body = f"[{ora}] {messaggio}"
        headers = {"Title": f"[GOLDRUSH] {titolo}".encode('utf-8'), "Tags": tags, "Priority": "high"}
        requests.post(f"https://ntfy.sh/{topic}", data=body.encode('utf-8'), headers=headers, timeout=5)
    except Exception:
        pass


def normalizza_posizioni_gold(raw_list):
    out = []
    for p in (raw_list or []):
        if isinstance(p, dict) and "position" in p and "market" in p:
            pos = p.get("position") or {}
            mkt = p.get("market") or {}
            out.append({
                "dealId": pos.get("dealId"),
                "instrument": mkt.get("instrumentName", ""),
                "epic": mkt.get("epic", ""),
                "direction": pos.get("direction", ""),
                "size": pos.get("size") or pos.get("dealSize") or 0,
                "openLevel": pos.get("level") or pos.get("openLevel") or 0,
                "bid": mkt.get("bid"),
                "offer": mkt.get("offer"),
            })
        elif isinstance(p, dict):
            out.append(p)
    return out


class GoldrushEngine:
    def __init__(self, conto="DANY_REALE"):
        self.conto = conto
        if conto == "DANY_REALE":
            self.conto_dir = CONTO_DIR
            self.env_file = ENV_FILE
            self.token_file = TOKEN_FILE
            self.stato_file = STATO_FILE
            self.posizioni_file = POSIZIONI_FILE
            self.config_file = CONFIG_GOLDRUSH_FILE
            self.stato_gr_file = STATO_GOLDRUSH_FILE
            self.log_file = LOG_FILE
        else:
            c_dir = os.path.join(ROOT_DIR, conto)
            if not os.path.exists(c_dir):
                c_dir = os.path.join("/data", conto)
            self.conto_dir = c_dir
            self.env_file = os.path.join(c_dir, ".env")
            self.token_file = os.path.join(c_dir, "token_ig.json")
            self.stato_file = os.path.join(c_dir, "stato_sistema.json")
            self.posizioni_file = os.path.join(c_dir, "posizioni_aperte.json")
            self.config_file = os.path.join(c_dir, "config_goldrush.json")
            self.stato_gr_file = os.path.join(c_dir, "stato_goldrush.json")
            self.log_file = os.path.join(c_dir, "goldrush.log")

        self.base_url = "https://api.ig.com/gateway/deal" if "_REALE" in conto.upper() else "https://demo-api.ig.com/gateway/deal"
        self.cfg = dotenv_values(self.env_file)
        self.api_key = self.cfg.get("IG_API_KEY")
        self.target_account_id = self.cfg.get("IG_ACCOUNT_ID", "DUACG").strip()
        self.ultimo_tentativo_ordine = 0
        self.ultimo_fallback_markets = 0
        self.cache_prezzo_live = (None, None)
        self.carica_stato()

    def _log(self, msg):
        ora = now_it().strftime("%d/%m %H:%M:%S")
        riga = f"[{ora}] [GOLDRUSH:{self.conto}] {msg}"
        print(riga)
        try:
            righe = []
            if os.path.exists(self.log_file):
                with open(self.log_file, "r", encoding="utf-8") as f:
                    righe = f.readlines()
            righe.append(riga + "\n")
            if len(righe) > 2000:
                righe = righe[-2000:]
            with open(self.log_file, "w", encoding="utf-8") as f:
                f.writelines(righe)
        except Exception:
            pass

    def _notifica(self, titolo, messaggio, tags="zap", cooldown_identico_sec=60):
        if self.conto == "FIORDOK_DEMO":
            return
        try:
            cfg = dotenv_values(self.env_file)
            topic = cfg.get("NTFY_TOPIC")
            if not topic:
                return
            try:
                from Sistema.notifiche_manager import invia_notifica as invia_notifica_centralizzata
                invia_notifica_centralizzata(
                    topic=topic,
                    titolo=titolo,
                    messaggio=messaggio,
                    tags=tags,
                    prioritario=True,
                    prefisso_conto=f"GOLDRUSH-{self.conto}",
                    cooldown_dedup_sec=cooldown_identico_sec
                )
                return
            except Exception:
                pass
            ora = now_it().strftime("%H:%M:%S")
            body = f"[{ora}] {messaggio}"
            headers = {"Title": f"[GOLDRUSH-{self.conto}] {titolo}".encode('utf-8'), "Tags": tags, "Priority": "high"}
            requests.post(f"https://ntfy.sh/{topic}", data=body.encode('utf-8'), headers=headers, timeout=5)
        except Exception:
            pass

    def carica_token(self):
        if not os.path.exists(self.token_file):
            return None, None
        try:
            with open(self.token_file, "r", encoding="utf-8") as f:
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
        if not os.path.exists(self.config_file):
            return {}
        try:
            with open(self.config_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def salva_config(self, cfg_data):
        try:
            tmp = f"{self.config_file}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg_data, f, indent=4)
            os.replace(tmp, self.config_file)
        except Exception as e:
            self._log(f"⚠️ Errore salvataggio config_goldrush: {e}")

    def carica_stato(self):
        if os.path.exists(self.stato_gr_file):
            try:
                with open(self.stato_gr_file, "r", encoding="utf-8") as f:
                    self.stato = json.load(f)
                    return
            except Exception:
                pass
        self.stato = {
            "attivo": False,
            "stato_operativo": "IDLE",
            "livello_1_prezzo": None,
            "passo_pip": 6.0,
            "size_scaglione": 5,
            "delta_totale": 0,
            "soglia_inversione_short": 20.0,
            "tp_long_h1": 15.0,
            "sl_long_pips": 5.0,
            "scaglioni": [],
            "long_attivo": None,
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
            tmp = f"{self.stato_gr_file}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.stato, f, indent=4)
            os.replace(tmp, self.stato_gr_file)
        except Exception as e:
            self._log(f"⚠️ Errore salvataggio stato_goldrush: {e}")

    def leggi_posizioni_normalizzate(self):
        if os.path.exists(self.posizioni_file):
            try:
                mtime = os.path.getmtime(self.posizioni_file)
                with open(self.posizioni_file, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    if isinstance(d, list):
                        return normalizza_posizioni_gold(d), mtime
            except Exception:
                pass
        if os.path.exists(self.stato_file):
            try:
                mtime = os.path.getmtime(self.stato_file)
                with open(self.stato_file, "r", encoding="utf-8") as f:
                    st_d = json.load(f)
                    pos = st_d.get("posizioni", [])
                    if isinstance(pos, list):
                        return normalizza_posizioni_gold(pos), mtime
            except Exception:
                pass
        return [], 0.0

    def is_in_rollover(self):
        t = now_it().time()
        if t >= datetime.time(22, 55) or t < datetime.time(0, 15):
            return True
        return False

    def calcola_scaglioni_interi(self, pz_start, passo, size_unit, delta_tot):
        if delta_tot <= 0 or pz_start is None or pz_start <= 0:
            return []

        return [{
            "numero": 1,
            "prezzo_target": round(float(pz_start), 2),
            "size": int(delta_tot),
            "stato": "IN_ATTESA",
            "deal_id": None,
            "open_price": None,
            "sl_price": None,
            "tp_price": None,
            "opened_at": None
        }]

    def ottieni_prezzo_live_gold(self):
        if os.path.exists(self.stato_file):
            try:
                if (time.time() - os.path.getmtime(self.stato_file)) < 20:
                    with open(self.stato_file, "r", encoding="utf-8") as f:
                        d_st = json.load(f)
                        p_ba = d_st.get("prezzi_bid_ask", {}).get("Spot Gold")
                        if p_ba and "bid" in p_ba and "ask" in p_ba:
                            self.cache_prezzo_live = (float(p_ba["bid"]), float(p_ba["ask"]))
                            return self.cache_prezzo_live
            except Exception:
                pass

        pos_arr, pos_mtime = self.leggi_posizioni_normalizzate()
        if pos_arr and (time.time() - pos_mtime) < 20:
            for p in pos_arr:
                if "GOLD" in str(p.get("instrument", "")).upper() or "CFDGOLD" in str(p.get("epic", "")).upper():
                    b_val, o_val = p.get("bid"), p.get("offer")
                    if b_val and o_val:
                        self.cache_prezzo_live = (float(b_val), float(o_val))
                        return self.cache_prezzo_live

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

        now_t = time.time()
        if (now_t - self.ultimo_fallback_markets) < 5.0:
            return self.cache_prezzo_live

        self.ultimo_fallback_markets = now_t
        headers = self.get_auth_headers("3")
        try:
            r = requests.get(f"{self.base_url}/markets/{EPIC_GOLD}", headers=headers, timeout=5)
            if r.status_code == 200:
                snap = r.json().get("snapshot", {})
                bid = snap.get("bid")
                offer = snap.get("offer")
                if bid and offer:
                    self.cache_prezzo_live = (float(bid), float(offer))
                    return self.cache_prezzo_live
            elif r.status_code == 401:
                self._log("🔄 Token non valido su /markets: ricarico credenziali...")
                self.carica_token()
        except Exception:
            pass

        return self.cache_prezzo_live

    def _apri_ordine_mercato(self, direction, size, etichetta=""):
        now_t = time.time()
        if (now_t - self.ultimo_tentativo_ordine) < 1.0:
            return False, None, None
        self.ultimo_tentativo_ordine = now_t

        headers = self.get_auth_headers("2")
        payload = {
            "epic": EPIC_GOLD,
            "expiry": "-",
            "direction": direction,
            "size": str(int(size)),
            "orderType": "MARKET",
            "guaranteedStop": "false",
            "forceOpen": "true",
            "currencyCode": VALUTA_GOLD
        }
        dir_lbl = "SHORT" if direction == "SELL" else "LONG"
        lbl_sc = f" [{etichetta}]" if etichetta else ""
        try:
            r = requests.post(f"{self.base_url}/positions/otc", headers=headers, json=payload, timeout=5)
            if r.status_code == 200:
                deal_ref = r.json().get("dealReference")
                self._log(f"📤 Ordine {dir_lbl} inviato a IG{lbl_sc} [dealRef: {deal_ref}]. Verifica rapida...")

                for _ in range(3):
                    time.sleep(1.0)
                    try:
                        r_conf = requests.get(f"{self.base_url}/confirms/{deal_ref}", headers=self.get_auth_headers("1"), timeout=4)
                        if r_conf.status_code == 200:
                            c_data = r_conf.json()
                            deal_status = c_data.get("dealStatus")
                            if deal_status == "ACCEPTED":
                                deal_id = c_data.get("dealId")
                                lvl = float(c_data.get("level", 0.0))
                                self._log(f"✅ Confermato {dir_lbl}{lbl_sc}: {size} mini @ {lvl:.2f} [ID: {deal_id}]")
                                return True, deal_id, lvl
                            elif deal_status == "REJECTED":
                                self._log(f"❌ Ordine {dir_lbl} rifiutato da IG{lbl_sc}: {c_data.get('reason')}")
                                return False, None, None
                    except Exception:
                        pass
                self._log(f"⚠️ Verifica timeout {dir_lbl}{lbl_sc} su IG dopo 3s.")
            else:
                self._log(f"⚠️ Errore apertura {dir_lbl}{lbl_sc}: HTTP {r.status_code} - {r.text}")
        except Exception as e:
            self._log(f"⚠️ Eccezione apertura {dir_lbl}{lbl_sc}: {e}")
        return False, None, None

    def apri_short_mercato(self, size, numero_scaglione=None):
        lbl = f"Difesa {numero_scaglione}" if numero_scaglione else ""
        return self._apri_ordine_mercato("SELL", size, lbl)

    def apri_long_mercato(self, size, etichetta="Inversione H1"):
        return self._apri_ordine_mercato("BUY", size, etichetta)

    def _chiudi_posizione_mercato(self, deal_id, size, close_direction):
        headers = self.get_auth_headers("1")
        headers["X-HTTP-Method-Override"] = "DELETE"
        payload = {
            "dealId": deal_id,
            "epic": None,
            "expiry": None,
            "direction": close_direction,
            "size": str(int(size)),
            "orderType": "MARKET"
        }
        pos_lbl = "SHORT" if close_direction == "BUY" else "LONG"
        try:
            r = requests.post(f"{self.base_url}/positions/otc", headers=headers, json=payload, timeout=8)
            if r.status_code == 200:
                deal_ref = r.json().get("dealReference")
                for _ in range(4):
                    time.sleep(1.2)
                    r_conf = requests.get(f"{self.base_url}/confirms/{deal_ref}", headers=self.get_auth_headers("1"), timeout=8)
                    if r_conf.status_code == 200:
                        c_data = r_conf.json()
                        st = c_data.get("dealStatus")
                        if st == "ACCEPTED":
                            lvl = float(c_data.get("level", 0.0))
                            pnl = float(c_data.get("profit", 0.0) or 0.0)
                            self._log(f"✅ Chiuso {pos_lbl} ({deal_id}): {size} contratti @ {lvl:.2f} [PnL: {pnl:+.2f} €]")
                            return True, lvl, pnl
                        elif st == "REJECTED":
                            self._log(f"❌ Rifiuto chiusura {pos_lbl} {deal_id}: {c_data.get('reason')}")
                            break
            else:
                err_text = r.text.upper()
                if any(k in err_text for k in ("POSITION_NOT_FOUND", "ALREADY_CLOSED", "ORDER_NOT_FOUND")):
                    self._log(f"ℹ️ Posizione {pos_lbl} {deal_id} già chiusa su IG.")
                    return True, 0.0, 0.0
                self._log(f"⚠️ Errore chiusura {pos_lbl} {deal_id}: HTTP {r.status_code} - {r.text}")
        except Exception as e:
            self._log(f"⚠️ Eccezione chiusura {pos_lbl} {deal_id}: {e}")
        return False, None, None

    def chiudi_short_mercato(self, deal_id, size):
        return self._chiudi_posizione_mercato(deal_id, size, "BUY")

    def chiudi_long_mercato(self, deal_id, size):
        return self._chiudi_posizione_mercato(deal_id, size, "SELL")

    def _riarma_scaletta_da_livello(self, soglia_riarmo, desc_riarmo, passo, sz, delta):
        nuovi_scaglioni = self.calcola_scaglioni_interi(soglia_riarmo, passo, sz, delta)
        self.stato["attivo"] = True
        self.stato["stato_operativo"] = "RUNNING"
        self.stato["livello_1_prezzo"] = soglia_riarmo
        self.stato["passo_pip"] = passo
        self.stato["size_scaglione"] = sz
        self.stato["delta_totale"] = delta
        self.stato["scaglioni"] = nuovi_scaglioni
        self.stato["minimo_discesa"] = None
        self.stato["ts_manuale"] = None
        self.stato["tp_manuale"] = None
        self.salva_stato()

        cfg_sync = self.carica_config()
        cfg_sync["attivo"] = True
        cfg_sync["livello_1_prezzo"] = soglia_riarmo
        cfg_sync["delta_totale"] = delta
        cfg_sync["ts_manuale"] = None
        cfg_sync["tp_manuale"] = None
        cfg_sync["aggiornato_il"] = now_it().strftime("%Y-%m-%d %H:%M:%S")
        self.salva_config(cfg_sync)
        self._log(f"🛡️ GOLDRUSH RIARMATO @ {soglia_riarmo:.2f} [{desc_riarmo}] ({len(nuovi_scaglioni)} difese, Delta {delta}).")

    def ciclo_operativo(self):
        config_ui = self.carica_config()
        is_attivo_ui = config_ui.get("attivo", False)

        # 1. GESTIONE STOP
        if not is_attivo_ui:
            if self.stato.get("attivo"):
                self._log("🛑 Rilevato comando STOP da Dashboard. Goldrush si arresta e passa il controllo a manuale.")
                self.stato["attivo"] = False
                self.stato["stato_operativo"] = "IDLE"
                self.stato["scaglioni"] = []
                self.stato["long_attivo"] = None
                self.stato["minimo_discesa"] = None
                self.stato["ts_manuale"] = None
                self.stato["tp_manuale"] = None
                self.salva_stato()
            return

        # 2. GESTIONE AVVIO
        if not self.stato.get("attivo") and is_attivo_ui:
            # Mutua esclusione con Goldfinger
            cfg_gf_path = os.path.join(self.conto_dir, "config_goldfinger.json")
            if os.path.exists(cfg_gf_path):
                try:
                    with open(cfg_gf_path, "r", encoding="utf-8") as f_gf:
                        if json.load(f_gf).get("attivo", False):
                            self._log("🛑 Blocco mutua esclusione: Goldfinger è già attivo! Avvio Goldrush annullato.")
                            config_ui["attivo"] = False
                            self.salva_config(config_ui)
                            return
                except Exception:
                    pass

            pz_start = config_ui.get("livello_1_prezzo")
            delta = int(config_ui.get("delta_totale", 5))
            passo = 6.0
            sz = delta
            soglia_inv = float(config_ui.get("soglia_inversione_short", 20.0))
            tp_long = float(config_ui.get("tp_long_h1", 15.0))
            sl_long = float(config_ui.get("sl_long_pips", 5.0))

            if pz_start is None or pz_start <= 0:
                if config_ui.get("tp_manuale"):
                    self.stato["attivo"] = True
                    self.stato["stato_operativo"] = "RUNNING"
                    self.stato["tp_manuale"] = float(config_ui.get("tp_manuale"))
                    self.stato["passo_pip"] = passo
                    self.stato["size_scaglione"] = sz
                    self.stato["delta_totale"] = delta
                    self.stato["soglia_inversione_short"] = soglia_inv
                    self.stato["tp_long_h1"] = tp_long
                    self.stato["sl_long_pips"] = sl_long
                    self.stato["scaglioni"] = []
                    self.stato["long_attivo"] = None
                    self.salva_stato()
                    self._log(f"⚡ Goldrush armato in sentinella TP Manuale @ {self.stato['tp_manuale']:.2f}.")
                    return
                self._log("🛑 Errore: Livello 1 non impostato o non valido. Avvio annullato.")
                config_ui["attivo"] = False
                self.salva_config(config_ui)
                return

            bid_curr, _ = self.ottieni_prezzo_live_gold()
            if bid_curr and pz_start >= bid_curr:
                self._log(f"🛑 Blocco Sicurezza Goldrush: Livello 1 ({pz_start:.2f}) >= Prezzo Live Bid ({bid_curr:.2f}). Avvio annullato.")
                config_ui["attivo"] = False
                self.salva_config(config_ui)
                return

            self.stato["attivo"] = True
            self.stato["stato_operativo"] = "RUNNING"
            self.stato["livello_1_prezzo"] = pz_start
            self.stato["passo_pip"] = passo
            self.stato["size_scaglione"] = sz
            self.stato["delta_totale"] = delta
            self.stato["soglia_inversione_short"] = soglia_inv
            self.stato["tp_long_h1"] = tp_long
            self.stato["sl_long_pips"] = sl_long
            self.stato["scaglioni"] = self.calcola_scaglioni_interi(pz_start, passo, sz, delta)
            self.stato["long_attivo"] = None
            self.stato["minimo_discesa"] = None
            self.stato["minimo_precedente"] = None
            cfg_tp_init = config_ui.get("tp_manuale")
            self.stato["tp_manuale"] = float(cfg_tp_init) if (cfg_tp_init is not None and str(cfg_tp_init).strip() != "" and float(cfg_tp_init) > 0) else None
            self.salva_stato()
            self._log(f"⚡ GOLDRUSH AVVIATO: Difesa Unica @ {pz_start:.2f}, Size {delta} mini, Inv H1 {soglia_inv}p, TP Long H1 {tp_long}p, SL Long {sl_long}p.")
            self._notifica("AVVIO GOLDRUSH", f"Guardia avviata: Difesa Unica @ {pz_start:.2f} (-{delta} mini), Inv -{soglia_inv}p / TP Long +{tp_long}p.", "zap")

        # 2a. AGGIORNAMENTO PARAMETRI GOLDRUSH (soglia_inversione_short, tp_long_h1, sl_long_pips) SEMPRE CONSENTITO
        if self.stato.get("attivo") and is_attivo_ui:
            changed_gr_params = False
            for k_gr, def_v in (("soglia_inversione_short", 20.0), ("tp_long_h1", 15.0), ("sl_long_pips", 5.0)):
                if k_gr in config_ui and config_ui[k_gr] is not None:
                    v_new = float(config_ui[k_gr])
                    if abs(v_new - float(self.stato.get(k_gr, def_v))) > 0.01:
                        self.stato[k_gr] = v_new
                        changed_gr_params = True
            if changed_gr_params:
                if self.stato.get("long_attivo"):
                    la = self.stato["long_attivo"]
                    la["tp_h1_target"] = round(float(la["open_price"]) + float(self.stato.get("tp_long_h1", 15.0)), 2)
                self.salva_stato()
                self._log(f"🔄 Parametri Goldrush aggiornati: Inv H1 = {self.stato.get('soglia_inversione_short')}p, TP Long H1 = {self.stato.get('tp_long_h1')}p, SL Long = {self.stato.get('sl_long_pips')}p")

        # 2b. GESTIONE AGGIORNAMENTO LIVELLO, PASSO, SIZE O DELTA A CALDO (se non ci sono posizioni aperte)
        if self.stato.get("attivo") and is_attivo_ui and not self.stato.get("long_attivo"):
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
                    sz_c = int(cfg_sz) if cfg_sz is not None else int(stato_sz or 5)

                    self.stato["livello_1_prezzo"] = target_pz1
                    self.stato["passo_pip"] = passo_c
                    self.stato["size_scaglione"] = sz_c
                    self.stato["delta_totale"] = target_delta
                    self.stato["scaglioni"] = self.calcola_scaglioni_interi(target_pz1, passo_c, sz_c, target_delta)
                    self.stato["minimo_discesa"] = None
                    self.stato["minimo_precedente"] = None
                    self.salva_stato()
                    self._log(f"🔄 Aggiornamento a caldo Goldrush: L1 = {target_pz1:.2f}, Passo = {passo_c}p, Size = {sz_c}, Delta = {target_delta}")

        # 2c. GESTIONE TS MANUALE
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

        if cfg_ts_man is not None and (stato_ts_man is None or abs(cfg_ts_man - stato_ts_man) > 0.01):
            self.stato["ts_manuale"] = cfg_ts_man
            aperti_man = [s for s in self.stato.get("scaglioni", []) if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
            for s in aperti_man:
                s["sl_price"] = cfg_ts_man
            self.salva_stato()
            self._log(f"🎯 TS Manuale impostato a {cfg_ts_man:.2f} per {len(aperti_man)} difese.")
        elif stato_ts_man is not None and cfg_ts_man is None:
            max_prec = self.stato.get("massimo_ora_chiusa") or self.stato.get("massimo_ora_in_corso")
            if max_prec is None:
                bid_tmp, _ = self.ottieni_prezzo_live_gold()
                max_prec = bid_tmp or 0.0
            ts_virtuale = round(float(max_prec) + 3.0, 2)
            self.stato["ts_manuale"] = None
            aperti_man = [s for s in self.stato.get("scaglioni", []) if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
            for s in aperti_man:
                s["sl_price"] = ts_virtuale
            self.salva_stato()
            self._log(f"🔄 TS Manuale disattivato. Ricalcolato TS virtuale a {ts_virtuale:.2f}.")

        # 2d. GESTIONE TP MANUALE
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

        if cfg_tp_man is not None and (stato_tp_man is None or abs(cfg_tp_man - stato_tp_man) > 0.01):
            self.stato["tp_manuale"] = cfg_tp_man
            aperti_tp = [s for s in self.stato.get("scaglioni", []) if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
            for s in aperti_tp:
                s["tp_price"] = cfg_tp_man
            self.salva_stato()
            self._log(f"🎯 TP Manuale impostato a {cfg_tp_man:.2f} per {len(aperti_tp)} difese.")
        elif stato_tp_man is not None and cfg_tp_man is None:
            self.stato["tp_manuale"] = None
            aperti_tp = [s for s in self.stato.get("scaglioni", []) if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
            for s in aperti_tp:
                s["tp_price"] = None
            self.salva_stato()
            self._log("🔄 TP Manuale disattivato.")

        # 3. VERIFICA FINESTRA ROLLOVER
        if self.is_in_rollover():
            if self.stato.get("stato_operativo") != "ARMED_ROLLOVER":
                self.stato["stato_operativo"] = "ARMED_ROLLOVER"
                self.salva_stato()
                self._log("🌙 Pausa Rollover serale attiva (22:55 - 00:15). Monitoraggio silente.")
            return
        else:
            if self.stato.get("stato_operativo") == "ARMED_ROLLOVER":
                self.stato["stato_operativo"] = "FASE_LONG" if self.stato.get("long_attivo") else "RUNNING"
                self.salva_stato()
                self._log("🟢 Fine Pausa Rollover. Goldrush operativo a mercato.")

        # 4. LETTURA PREZZO LIVE
        bid, ask = self.ottieni_prezzo_live_gold()
        if not bid or not ask:
            return

        self.stato["ultimo_prezzo_bid"] = bid
        self.stato["ultimo_prezzo_ask"] = ask

        scaglioni = self.stato.get("scaglioni", [])

        # RICONCILIAZIONE BIDIREZIONALE CON IG
        pos_data, file_mtime = self.leggi_posizioni_normalizzate()
        if pos_data and (time.time() - file_mtime) < 45.0:
            try:
                if isinstance(pos_data, list):
                        live_deals = {str(p.get("dealId")) for p in pos_data if p.get("dealId")}
                        reconciled = False
                        now_ts = time.time()
                        for s in scaglioni:
                            deal_id_str = str(s.get("deal_id", "") or "")
                            if not deal_id_str:
                                continue
                            if s.get("stato") in ("CHIUSO", "RECUPERATO_CHIUSO") and deal_id_str in live_deals:
                                s["stato"] = "APERTO"
                                s["missed_count"] = 0
                                reconciled = True
                            elif s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO"):
                                opened_at = float(s.get("opened_at", 0) or 0)
                                if (now_ts - opened_at) < 60.0 or file_mtime <= opened_at:
                                    continue
                                if deal_id_str not in live_deals:
                                    s["missed_count"] = s.get("missed_count", 0) + 1
                                    if s["missed_count"] >= 3:
                                        self._log(f"🔄 Riconciliazione IG: Difesa {s.get('numero')} [dealId: {deal_id_str}] chiusa esternamente.")
                                        s["stato"] = "CHIUSO"
                                        s["missed_count"] = 0
                                        reconciled = True
                                else:
                                    s["missed_count"] = 0

                        la = self.stato.get("long_attivo")
                        if la and la.get("deal_id"):
                            la_id = str(la["deal_id"])
                            la_opened = float(la.get("opened_at", 0) or 0)
                            if (now_ts - la_opened) >= 60.0 and file_mtime > la_opened:
                                if la_id not in live_deals:
                                    la["missed_count"] = la.get("missed_count", 0) + 1
                                    if la["missed_count"] >= 3:
                                        self._log(f"🔄 Riconciliazione IG: Long Goldrush [dealId: {la_id}] chiuso esternamente. Riarmo su SL {la.get('sl_price'):.2f}.")
                                        sl_rif = float(la.get("sl_price"))
                                        self.stato["long_attivo"] = None
                                        passo_r = float(self.stato.get("passo_pip", 6.0))
                                        sz_r = int(self.stato.get("size_scaglione", 5))
                                        delta_r = int(self.stato.get("delta_totale", sz_r))
                                        if sl_rif >= bid:
                                            sl_rif = round(bid - passo_r, 2)
                                        self._riarma_scaletta_da_livello(sl_rif, "Chiusura esterna Long", passo_r, sz_r, delta_r)
                                        return
                                else:
                                    la["missed_count"] = 0

                        if reconciled:
                            self.salva_stato()
            except Exception:
                pass

        # =========================================================================
        # 5. CHIUSURA CANDELA H1 -> VALUTAZIONI ESCLUSIVE GOLDRUSH + ALLINEAMENTO TS
        # =========================================================================
        ora_attuale = now_it().hour
        ora_memorizzata = self.stato.get("ora_corrente_h1")
        if ora_memorizzata != ora_attuale:
            if self.stato.get("massimo_ora_in_corso") is not None:
                max_chiuso = self.stato["massimo_ora_in_corso"]
                self.stato["massimo_ora_chiusa"] = max_chiuso

                # CASO A: SIAMO IN FASE LONG -> Valuta TP (+15 pip default) SOLO a fine H1!
                if self.stato.get("long_attivo"):
                    la = self.stato["long_attivo"]
                    long_entry = float(la["open_price"])
                    tp_long_pips = float(self.stato.get("tp_long_h1", 15.0))
                    target_tp_long = round(long_entry + tp_long_pips, 2)
                    sl_long_lvl = float(la["sl_price"])

                    if bid >= target_tp_long:
                        self._log(f"🏆 [CHIUSURA H1] TP LONG RAGGIUNTO: Close {bid:.2f} >= {target_tp_long:.2f} (+{tp_long_pips:.1f}p da entry {long_entry:.2f}). Chiudo i {la['size']} LONG!")
                        ok_cl, lvl_cl, pnl_cl = self.chiudi_long_mercato(la["deal_id"], la["size"])
                        if ok_cl:
                            self.stato["pnl_sessione"] += pnl_cl
                            self.stato["totale_incassato"] += pnl_cl
                            self.stato["storico_operazioni"].append({
                                "data": now_it().strftime("%d/%m %H:%M:%S"),
                                "scaglione": "LONG_INV",
                                "size": la["size"],
                                "open": long_entry,
                                "close": lvl_cl,
                                "pnl": pnl_cl,
                                "motivo": "TP_LONG_H1"
                            })
                            self.stato["long_attivo"] = None
                            passo_r = float(self.stato.get("passo_pip", 6.0))
                            sz_r = int(self.stato.get("size_scaglione", 5))
                            delta_r = int(self.stato.get("delta_totale", la["size"]))
                            self._riarma_scaletta_da_livello(sl_long_lvl, f"TP Long H1 -> Goldrush pronto @ {sl_long_lvl:.2f}", passo_r, sz_r, delta_r)
                            self._notifica("TP LONG H1 INCASSATO", f"Chiusi {la['size']} LONG @ {lvl_cl:.2f} (PnL: {pnl_cl:+.2f} €). Goldrush armato @ {sl_long_lvl:.2f}.", "trophy")
                            self.stato["massimo_ora_in_corso"] = bid
                            self.stato["ora_corrente_h1"] = ora_attuale
                            self.salva_stato()
                            return
                        else:
                            self._log("⚠️ Chiusura TP LONG H1 non confermata da IG, ritento al prossimo ciclo.")
                            return
                    else:
                        self._log(f"⏰ [CHIUSURA H1 - FASE LONG] Close {bid:.2f} < Target +{tp_long_pips:.1f}p ({target_tp_long:.2f}). Mantengo LONG con SL @ {sl_long_lvl:.2f}.")

                # CASO B: ABBIAMO SHORT APERTI -> Valuta Inversione Short->Long a fine H1 (< prezzo_short - 20 pip)
                else:
                    aperti_ora = [s for s in scaglioni if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO")]
                    if aperti_ora:
                        tot_sz_sh = sum(int(s.get("size", 0)) for s in aperti_ora if s.get("open_price"))
                        avg_entry_sh = (
                            sum(float(s["open_price"]) * int(s["size"]) for s in aperti_ora if s.get("open_price")) / tot_sz_sh
                            if tot_sz_sh > 0 else float(aperti_ora[0].get("prezzo_target", bid))
                        )
                        soglia_inv = float(self.stato.get("soglia_inversione_short", 20.0))
                        soglia_prezzo_inv = round(avg_entry_sh - soglia_inv, 2)

                        if bid <= soglia_prezzo_inv:
                            self._log(f"⚡ [CHIUSURA H1 - INVERSIONE GOLDRUSH] Close {bid:.2f} <= {soglia_prezzo_inv:.2f} (Short medio {avg_entry_sh:.2f} - {soglia_inv:.1f}p). Monetizzo {tot_sz_sh} SHORT e giro LONG!")
                            pnl_tot_inv = 0.0
                            tutti_chiusi = True
                            for sc in aperti_ora:
                                ok_cs, lvl_cs, pnl_cs = self.chiudi_short_mercato(sc["deal_id"], sc["size"])
                                if ok_cs:
                                    sc["stato"] = "RECUPERATO_CHIUSO" if sc.get("stato") == "RECUPERATO" else "CHIUSO"
                                    pnl_tot_inv += pnl_cs
                                    self.stato["storico_operazioni"].append({
                                        "data": now_it().strftime("%d/%m %H:%M:%S"),
                                        "scaglione": sc["numero"],
                                        "size": sc["size"],
                                        "open": sc["open_price"],
                                        "close": lvl_cs,
                                        "pnl": pnl_cs,
                                        "motivo": "INVERSIONE_H1_SHORT"
                                    })
                                else:
                                    tutti_chiusi = False
                                    self._log(f"🚨 Chiusura SHORT {sc['numero']} non confermata durante inversione H1!")

                            if not tutti_chiusi:
                                self.salva_stato()
                                return

                            self.stato["pnl_sessione"] += pnl_tot_inv
                            self.stato["totale_incassato"] += pnl_tot_inv

                            # Apri LONG della stessa size
                            ok_lg, deal_lg, lvl_lg = self.apri_long_mercato(tot_sz_sh, etichetta=f"Inversione H1 ({tot_sz_sh} mini)")
                            if ok_lg:
                                sl_long_pips = float(self.stato.get("sl_long_pips", 5.0))
                                tp_long_pips = float(self.stato.get("tp_long_h1", 15.0))
                                sl_long_px = round(lvl_lg - sl_long_pips, 2)
                                tp_long_px = round(lvl_lg + tp_long_pips, 2)
                                self.stato["long_attivo"] = {
                                    "deal_id": deal_lg,
                                    "size": int(tot_sz_sh),
                                    "open_price": lvl_lg,
                                    "sl_price": sl_long_px,
                                    "tp_h1_target": tp_long_px,
                                    "opened_at": time.time(),
                                    "missed_count": 0
                                }
                                self.stato["stato_operativo"] = "FASE_LONG"
                                self.stato["minimo_discesa"] = None
                                self.stato["massimo_ora_in_corso"] = bid
                                self.stato["ora_corrente_h1"] = ora_attuale
                                self.salva_stato()
                                self._log(f"🟢 LONG INVERSIONE APERTO: +{tot_sz_sh} mini @ {lvl_lg:.2f} | SL tick-by-tick: {sl_long_px:.2f} (-{sl_long_pips:.1f}p) | Target TP H1: {tp_long_px:.2f} (+{tp_long_pips:.1f}p).")
                                self._notifica(
                                    "INVERSIONE H1 -> LONG",
                                    f"Monetizzati {tot_sz_sh} SHORT ({pnl_tot_inv:+.2f} €). Aperti +{tot_sz_sh} LONG @ {lvl_lg:.2f} [SL tick: {sl_long_px:.2f} | TP H1: {tp_long_px:.2f}].",
                                    "arrows_counterclockwise"
                                )
                                return
                            else:
                                self._log("❌ ERRORE APERTURA LONG POST-INVERSIONE! Short monetizzati ma ordine LONG fallito.")
                                self.salva_stato()
                                return

                        # Altrimenti non ha raggiunto -20p: allinea TS come Goldfinger
                        if self.stato.get("ts_manuale") is not None:
                            self._log(f"⏰ CANDELA H1 CHIUSA: Max={max_chiuso:.2f}. TS Manuale attivo ({float(self.stato['ts_manuale']):.2f}).")
                        else:
                            ts_candela_chiusa = round(max_chiuso + 3.0, 2)
                            self._log(f"⏰ CANDELA H1 CHIUSA: Max={max_chiuso:.2f}. Nuovo TS per {len(aperti_ora)} difese = {ts_candela_chiusa:.2f}")
                            for s in aperti_ora:
                                s["sl_price"] = ts_candela_chiusa
                                s["stato"] = "PROTETTO_BE"
                            self.salva_stato()

            self.stato["massimo_ora_in_corso"] = bid
            self.stato["ora_corrente_h1"] = ora_attuale
        else:
            max_in_corso = self.stato.get("massimo_ora_in_corso")
            if max_in_corso is None or bid > max_in_corso:
                self.stato["massimo_ora_in_corso"] = bid

        # =========================================================================
        # 6. MONITORAGGIO TICK-BY-TICK FASE LONG (SL -5 PIP INTRACANDELA)
        # =========================================================================
        if self.stato.get("long_attivo"):
            la = self.stato["long_attivo"]
            sl_long_px = float(la["sl_price"])
            if bid <= sl_long_px:
                self._log(f"💥 SL LONG TOCCATO TICK-BY-TICK: Bid {bid:.2f} <= SL {sl_long_px:.2f}. Chiudo i {la['size']} LONG e attivo SHORT Goldrush @ {sl_long_px:.2f}!")
                ok_cl, lvl_cl, pnl_cl = self.chiudi_long_mercato(la["deal_id"], la["size"])
                if not ok_cl:
                    self._log("⚠️ Chiusura SL LONG non ancora confermata da IG. Ritento al prossimo tick.")
                    return

                self.stato["pnl_sessione"] += pnl_cl
                self.stato["totale_incassato"] += pnl_cl
                self.stato["storico_operazioni"].append({
                    "data": now_it().strftime("%d/%m %H:%M:%S"),
                    "scaglione": "LONG_INV",
                    "size": la["size"],
                    "open": la["open_price"],
                    "close": lvl_cl,
                    "pnl": pnl_cl,
                    "motivo": "SL_LONG_TICK"
                })
                self.stato["long_attivo"] = None

                passo_r = float(self.stato.get("passo_pip", 6.0))
                sz_r = int(self.stato.get("size_scaglione", 5))
                delta_r = int(self.stato.get("delta_totale", la["size"]))
                self._riarma_scaletta_da_livello(sl_long_px, f"SL Long toccato @ {sl_long_px:.2f}", passo_r, sz_r, delta_r)
                self._notifica("SL LONG -> SHORT ATTIVATO", f"Chiusi {la['size']} LONG @ {lvl_cl:.2f} ({pnl_cl:+.2f} €). Attivazione SHORT Goldrush @ {sl_long_px:.2f}!", "rotating_light")

                # Ricarica scaglioni appena armati per consentire l'apertura immediata nel tick corrente!
                scaglioni = self.stato.get("scaglioni", [])
            else:
                return  # In FASE_LONG non apriamo nuovi short finché il LONG è attivo

        # =========================================================================
        # 7. GESTIONE FASE SHORT (IDENTICA A GOLDFINGER)
        # =========================================================================
        aperti = [s for s in scaglioni if s["stato"] in ("APERTO", "PROTETTO_BE", "RECUPERATO")]

        if aperti:
            if self.stato.get("minimo_discesa") is None or bid < self.stato["minimo_discesa"]:
                self.stato["minimo_discesa"] = bid
                self.salva_stato()

        passo = float(self.stato.get("passo_pip", 6.0))
        delta_totale = int(self.stato.get("delta_totale", 15))

        for sc in scaglioni:
            if sc["stato"] == "IN_ATTESA":
                if bid <= sc["prezzo_target"]:
                    contratti_in_essere = sum(
                        int(s.get("size", 0)) for s in scaglioni
                        if s.get("stato") in ("APERTO", "PROTETTO_BE", "RECUPERATO", "IN_VOLO")
                    )
                    size_da_aprire = int(sc.get("size", 5))
                    if (contratti_in_essere + size_da_aprire) > delta_totale:
                        self._log(f"🛑 BLOCCO DELTA: attivi ({contratti_in_essere}) + size ({size_da_aprire}) > Delta ({delta_totale}).")
                        sc["stato"] = "NON_ESEGUITO"
                        self.salva_stato()
                        break

                    sc["stato"] = "IN_VOLO"
                    self.salva_stato()

                    ok, deal_id, lvl = self.apri_short_mercato(size_da_aprire, numero_scaglione=sc.get("numero"))
                    if ok:
                        sc["stato"] = "APERTO"
                        sc["deal_id"] = deal_id
                        sc["open_price"] = lvl
                        sc["opened_at"] = time.time()
                        if self.stato.get("tp_manuale") is not None:
                            sc["tp_price"] = float(self.stato["tp_manuale"])

                        if self.stato.get("ts_manuale") is not None:
                            sc["sl_price"] = float(self.stato["ts_manuale"])
                        else:
                            max_prec = self.stato.get("massimo_ora_chiusa")
                            if max_prec is None:
                                max_prec = self.stato.get("massimo_ora_in_corso", lvl)
                            target_ts = round(max_prec + 3.0, 2)
                            distanza_prec = round(target_ts - lvl, 2)
                            if distanza_prec > 20.0:
                                sc["sl_price"] = round(lvl + 20.0, 2)
                            elif distanza_prec < passo:
                                sc["sl_price"] = round(lvl + passo, 2)
                            else:
                                sc["sl_price"] = target_ts
                            if ask and sc["sl_price"] <= ask:
                                sc["sl_price"] = round(ask + passo, 2)

                        self._log(f"⚡ Difesa {sc['numero']} SHORT aperta @ {lvl:.2f} [TS: {sc['sl_price']:.2f}].")
                        self._notifica("GOLDRUSH SHORT ESEGUITO", f"Difesa {sc['numero']} (-{sc['size']} mini) @ {lvl:.2f} [TS: {sc['sl_price']:.2f}]", "heavy_minus_sign")
                        self.salva_stato()
                    else:
                        sc["stato"] = "NON_ESEGUITO"
                        self.salva_stato()
                    break

        aperti = [s for s in scaglioni if s["stato"] in ("APERTO", "PROTETTO_BE", "RECUPERATO")]

        # 7a. CHIUSURA TOTALE SHORT SU TP MANUALE
        if self.stato.get("tp_manuale") is not None and aperti:
            tp_attivo = float(self.stato["tp_manuale"])
            if ask <= tp_attivo:
                pnl_tot_tp = 0.0
                tutti_chiusi = True
                for sc in aperti:
                    ok, lvl_c, pnl = self.chiudi_short_mercato(sc["deal_id"], sc["size"])
                    if ok:
                        sc["stato"] = "RECUPERATO_CHIUSO" if sc.get("stato") == "RECUPERATO" else "CHIUSO"
                        pnl_tot_tp += pnl
                        self.stato["storico_operazioni"].append({
                            "data": now_it().strftime("%d/%m %H:%M:%S"),
                            "scaglione": sc["numero"],
                            "size": sc["size"],
                            "open": sc["open_price"],
                            "close": lvl_c,
                            "pnl": pnl,
                            "motivo": "TP_MANUALE"
                        })
                    else:
                        tutti_chiusi = False

                if not tutti_chiusi:
                    self.salva_stato()
                    return

                self.stato["pnl_sessione"] += pnl_tot_tp
                self.stato["totale_incassato"] += pnl_tot_tp
                soglia_riarmo = round(tp_attivo - 5.0, 2)
                if bid and soglia_riarmo >= bid:
                    soglia_riarmo = round(bid - passo, 2)
                sz = int(self.stato.get("size_scaglione", 5))
                self._riarma_scaletta_da_livello(soglia_riarmo, f"TP Manuale ({tp_attivo:.2f}) - 5p", passo, sz, delta_totale)
                self._notifica("TP GOLDRUSH RAGGIUNTO", f"Incassati {pnl_tot_tp:+.2f} €. Riarmato @ {soglia_riarmo:.2f}.", "trophy")
                return

        # 7b. CHIUSURA TOTALE SHORT SU TRAILING STOP (RATCHET)
        if aperti:
            sl_list = [float(s["sl_price"]) for s in aperti if s.get("sl_price") is not None]
            if sl_list:
                ts_attivo = min(sl_list)
                if ask >= ts_attivo:
                    self._log(f"💥 RIMBALZO (TS): Ask {ask:.2f} >= TS {ts_attivo:.2f}. Chiudo tutti gli SHORT!")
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

                    if not tutti_chiusi:
                        self.salva_stato()
                        return

                    self.stato["pnl_sessione"] += pnl_tot_rimbalzo
                    self.stato["totale_incassato"] += pnl_tot_rimbalzo
                    min_curr = self.stato.get("minimo_discesa")
                    self.stato["minimo_precedente"] = min_curr
                    self.stato["minimo_discesa"] = None

                    prima_non_entrata = next((s for s in scaglioni if s["stato"] == "IN_ATTESA"), None)
                    sz = int(self.stato.get("size_scaglione", 5))
                    if prima_non_entrata and prima_non_entrata.get("prezzo_target"):
                        soglia_riarmo = round(float(prima_non_entrata["prezzo_target"]) - 3.0, 2)
                    elif min_curr is not None:
                        soglia_riarmo = round(min_curr - 5.0, 2)
                    else:
                        soglia_riarmo = round(float(self.stato.get("livello_1_prezzo", 4128.0)) - 6.0, 2)

                    if bid and soglia_riarmo >= bid:
                        soglia_riarmo = round(bid - passo, 2)

                    self._riarma_scaletta_da_livello(soglia_riarmo, "TS Ratchet Seconda Ondata", passo, sz, delta_totale)
                    self._notifica("SECONDA ONDATA GOLDRUSH", f"Incassati {pnl_tot_rimbalzo:+.2f} €. Scala riarmata @ {soglia_riarmo:.2f}.", "shield")
                    return

    def avvia_loop(self):
        self._log(f"🚀 Modulo Goldrush Engine avviato in ascolto permanente per {self.target_account_id}...")
        consecutive_errors = 0
        while True:
            try:
                self.ciclo_operativo()
                consecutive_errors = 0
                has_waiting = any(s.get("stato") == "IN_ATTESA" for s in self.stato.get("scaglioni", []))
                has_long = bool(self.stato.get("long_attivo"))
                time.sleep(0.5 if (self.stato.get("attivo") and (has_waiting or has_long)) else 1.5)
            except KeyboardInterrupt:
                self._log("🛑 Goldrush Engine interrotto.")
                break
            except Exception as e:
                consecutive_errors += 1
                backoff = min(30, 5 * consecutive_errors)
                self._log(f"⚠️ Errore nel ciclo Goldrush ({consecutive_errors}°): {e}. Attesa {backoff}s...")
                time.sleep(backoff)


if __name__ == "__main__":
    engine = GoldrushEngine()
    engine.avvia_loop()
