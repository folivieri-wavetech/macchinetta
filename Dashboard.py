import sys
sys.path.append("/data/libs")
import streamlit as st
import streamlit.components.v1 as components
import html
import json
import os
import uuid
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
import time
import threading
import pandas as pd
import requests
import re
from datetime import datetime, timedelta, timezone, time as dt_time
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
            TZ_ITALIA = timezone(timedelta(hours=1))
        def now_it():
            return datetime.now(TZ_ITALIA)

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
    if wd == 6 and (dt_time(21, 58) <= t <= dt_time(23, 59, 59)):
        return True
    if wd in (0, 1, 2, 3) and (dt_time(22, 45) <= t <= dt_time(23, 59, 59)):
        return True
    if wd in (0, 1, 2, 3, 4) and (dt_time(0, 0) <= t <= dt_time(0, 14, 59)):
        return True
    if wd == 4 and (dt_time(22, 45) <= t <= dt_time(23, 0, 59)):
        return True
    return False

def is_weekend_active():
    """
    Ritorna True se siamo nel weekend a mercati chiusi:
    - Venerdì sera dalle 23:01 in poi (weekday 4, t >= 23:01)
    - Sabato tutto il giorno (weekday 5)
    - Domenica fino alle 21:57:59 (weekday 6, t < 21:58)
    """
    ora = now_it()
    t = ora.time()
    wd = ora.weekday()
    if wd == 4 and t >= dt_time(23, 1):
        return True
    if wd == 5:
        return True
    if wd == 6 and t < dt_time(21, 58):
        return True
    return False

from dotenv import dotenv_values
import plotly.graph_objects as go
import numpy as np
from macchinetta_trend.core_engine import calcola_parametri_stop_tf, valida_armamento_trigger_trend

# --- CONFIGURAZIONI CENTRALI ---
FILE_MEMORIA = "memoria_parametri.json"
FILE_MEMORIA_TREND = "memoria_trend.json"
FILE_TOKEN = "token_ig.json"
FILE_STORICO = "storico_operazioni.csv"
CONSOLE_LOG_FILE = "console_live.log"
STATO_SISTEMA = "stato_sistema.json"
TIMEOUT_STATO_SISTEMA_SEC = 180
import Sistema.auth_manager as auth_manager

# --- VOCABOLARIO ---
CONFIG_STRUMENTI = {
    "AUD/NZD": {"epic": "CS.D.AUDNZD.MINI.IP", "moltiplicatore": 0.0001, "decimali": 5, "valuta": "NZD", "valore_punto": 1, "margine_unitario": 310, "tp_kj_distance_h1": 100},
    "CAD/JPY": {"epic": "CS.D.CADJPY.MINI.IP", "moltiplicatore": 0.01, "decimali": 3, "valuta": "JPY", "valore_punto": 100, "margine_unitario": 210, "tp_kj_distance_h1": 100},
    "CHF/JPY": {"epic": "CS.D.CHFJPY.MINI.IP", "moltiplicatore": 0.01, "decimali": 3, "valuta": "JPY", "valore_punto": 100, "margine_unitario": 290, "tp_kj_distance_h1": 100},
    "EUR/JPY": {"epic": "CS.D.EURJPY.MINI.IP", "moltiplicatore": 0.01, "decimali": 3, "valuta": "JPY", "valore_punto": 100, "margine_unitario": 350, "tp_kj_distance_h1": 100},
    "GBP/JPY": {"epic": "CS.D.GBPJPY.MINI.IP", "moltiplicatore": 0.01, "decimali": 3, "valuta": "JPY", "valore_punto": 100, "margine_unitario": 350, "tp_kj_distance_h1": 100},
    "GBP/USD": {"epic": "CS.D.GBPUSD.MINI.IP", "moltiplicatore": 0.0001, "decimali": 5, "valuta": "USD", "valore_punto": 1, "margine_unitario": 400, "tp_kj_distance_h1": 100},
    "USD/CAD": {"epic": "CS.D.USDCAD.MINI.IP", "moltiplicatore": 0.0001, "decimali": 5, "valuta": "CAD", "valore_punto": 1, "margine_unitario": 300, "tp_kj_distance_h1": 100},
    "USD/CHF": {"epic": "CS.D.USDCHF.MINI.IP", "moltiplicatore": 0.0001, "decimali": 5, "valuta": "CHF", "valore_punto": 1, "margine_unitario": 290, "tp_kj_distance_h1": 100},
    "USD/JPY": {"epic": "CS.D.USDJPY.MINI.IP", "moltiplicatore": 0.01, "decimali": 3, "valuta": "JPY", "valore_punto": 100, "margine_unitario": 290, "tp_kj_distance_h1": 100},
    "Spot Gold": {"epic": "CS.D.CFEGOLD.CBE.IP", "moltiplicatore": 1.0, "decimali": 2, "valuta": "EUR", "valore_punto": 1, "margine_unitario": 220, "tp_kj_distance_h1": 200},
    "US 500 Cash": {"epic": "IX.D.SPTRD.IBE.IP", "moltiplicatore": 1.0, "decimali": 2, "valuta": "EUR", "valore_punto": 1, "margine_unitario": 400, "tp_kj_distance_h1": 100}
}


config = dotenv_values(".env")
DEV_MODE = config.get("DEV_MODE", "False").lower() == "true"

st.set_page_config(page_title="Macchinetta IG", layout="wide", initial_sidebar_state="expanded")
if DEV_MODE:
    st.error("⚠️ **MODALITÀ SVILUPPO (DEV_MODE) ATTIVA** - I motori stanno scrivendo messaggi fittizi. Le connessioni API a IG sono sospese.")

# --- FUNZIONI HELPER MULTI-CONTO ---
CONTI_SOLO_MANAGER = {"FIORDOK_REALE"}

def get_accounts():
    """Scansiona la root e trova tutte le cartelle conto valide filtrando per ruolo."""
    tutti = [d for d in os.listdir() if os.path.isdir(d) and (d.endswith("_DEMO") or d.endswith("_REALE"))]
    if hasattr(st, "session_state") and getattr(st.session_state, "logged_in", False):
        ruolo = st.session_state.get("ruolo", "VIEWER")
        owner_accounts = auth_manager.get_owner_accounts()
        if ruolo in ["OWNER", "GUEST"]:
            # OWNER vede solo ed esclusivamente i propri conti autorizzati
            autorizzati = st.session_state.get("conti_autorizzati", [])
            tutti = [c for c in tutti if c in autorizzati and c.upper() not in CONTI_SOLO_MANAGER]
        elif ruolo in ["MANAGER", "REGISTA"]:
            # Il MANAGER vede tutti i conti ordinari/istituzionali, escludendo quelli degli Owner
            tutti = [c for c in tutti if c not in owner_accounts]
            cur_user = st.session_state.get("user")
            hide_fr = st.session_state.get("nascondi_fiordok_reale")
            if hide_fr is None and cur_user:
                hide_fr = auth_manager.get_tutti_utenti().get(cur_user, {}).get("nascondi_fiordok_reale", False)
            if hide_fr:
                tutti = [c for c in tutti if c.upper() != "FIORDOK_REALE"]
        else:
            # VIEWER vede solo i suoi conti autorizzati (e mai i conti Owner o conti riservati al Manager)
            autorizzati = st.session_state.get("conti_autorizzati", [])
            tutti = [c for c in tutti if c in autorizzati and c not in owner_accounts and c.upper() not in CONTI_SOLO_MANAGER]
    ordine_conti = {
        "DANY_DEMO": 0, "BONGIOLO_DEMO": 1, "FIORDOK_DEMO": 2,
        "DANY_REALE": 3, "BONGIOLO_REALE": 4, "FIORDOK_REALE": 5,
    }
    tutti.sort(key=lambda c: (ordine_conti.get(c.upper(), 99), c.upper()))
    return tutti

def formatta_numero(valore, dec):
    if valore is None:
        return None
    r = round(float(valore), dec)
    return f"{r:.{dec}f}"

def formatta_ultimo_evento_sintesi(msg, dati=None, nome=None):
    if not msg or not isinstance(msg, str):
        return "Nessun evento registrato in questo ciclo."
    
    # 1) Ping-Pong / TICKET1 target
    # Es: [25/08 02:37:01] ✅ [EVENTO]: TICKET1 a target a 1.19993! Ping-Pong: Rigirato in SHORT. [Parziale: +31 €]
    # Diventa: [25/08 02:37:01] Profit TICKET1 a 1.19993. Ora [SHORT] a 1.19993
    m_pp = re.search(r'(?:\[(\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})\]\s*)?(?:✅\s*)?(?:\[EVENTO\]:\s*)?(?:\[?TICKET1?\]?)\s+a\s+target\s+a\s+([\d\.]+).*?Ping-Pong:\s*Rigirato\s*(?:in\s*)?([A-Za-z]+)(?:\s+a\s+([\d\.]+))?', msg, re.IGNORECASE)
    if m_pp:
        ts = m_pp.group(1)
        ts_prefix = f"[{ts}] " if ts else ""
        target_price = m_pp.group(2)
        raw_dir = m_pp.group(3).upper()
        dir_clean = "LONG" if raw_dir in ["BUY", "LONG"] else ("SHORT" if raw_dir in ["SELL", "SHORT"] else raw_dir)
        explicit_price = m_pp.group(4)
        if explicit_price:
            prezzo_nuovo = explicit_price
        elif dati and (dati.get("ticket1_entry") is not None or dati.get("ticket1_base") is not None):
            dec = CONFIG_STRUMENTI.get(nome, {}).get("decimali", 5) if nome else 5
            val = dati.get("ticket1_entry") if dati.get("ticket1_entry") is not None else dati.get("ticket1_base")
            prezzo_nuovo = formatta_numero(val, dec)
        else:
            prezzo_nuovo = target_price
        return f"{ts_prefix}Profit TICKET1 a {target_price}. Ora [{dir_clean}] a {prezzo_nuovo}"

    # 2) ASSICURAZIONE chiusa -> Entrata in Fase 2
    # Es: [25/08 00:02:20] ✅ [EVENTO]: ASSICURAZIONE chiusa [Parziale: +4 €]. ➡️ Entrata in Fase 2 - [TICKET1] LONG eseguito a 1.19717.
    # Diventa: [25/08 00:02:20] Fase 2 - [Ticket1] LONG a 1.19717
    m_ass = re.search(r'(?:\[(\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})\]\s*)?(?:✅\s*)?(?:\[EVENTO\]:\s*)?(?:\[?ASSICURAZIONE\]?)\s+chiusa.*?Entrata\s+in\s+Fase\s+2\s*-\s*\[?TICKET1?\]?\s*([A-Za-z]+)\s+eseguito\s+a\s+([\d\.]+)', msg, re.IGNORECASE)
    if m_ass:
        ts = m_ass.group(1)
        ts_prefix = f"[{ts}] " if ts else ""
        raw_dir = m_ass.group(2).upper()
        dir_clean = "LONG" if raw_dir in ["BUY", "LONG"] else ("SHORT" if raw_dir in ["SELL", "SHORT"] else raw_dir)
        entry_price = m_ass.group(3).rstrip('.')
        return f"{ts_prefix}Fase 2 - [Ticket1] {dir_clean} a {entry_price}"

    return msg

def formatta_mercato_con_bandiere(nome, color="#FFD700", sub_label_html=""):
    nome_clean = nome.replace("/", "") if (len(nome) == 7 and nome[3] == '/') else nome
    return (
        f"<div style='display: flex; flex-direction: column; align-items: center; line-height: 1.1; margin-left: 10px;'>"
        f"<u style='color: {color}; font-size: 1.15em; font-weight: bold;'>{nome_clean}</u>"
        f"{sub_label_html}</div>"
    )

def formatta_titolo_con_bandiere_orizzontale(nome, badge, extra_bandiere=""):
    flags = {
        "AUD": "au",
        "CAD": "ca",
        "CHF": "ch",
        "EUR": "eu",
        "GBP": "gb",
        "JPY": "jp",
        "NZD": "nz",
        "USD": "us"
    }
    
    titolo = f"<span style='color: #FFD700;'>{nome}</span>"
    extra_span = f"<span style='margin-left: 10px; font-size: 0.82rem; color: #FFA500; font-weight: bold;'>{extra_bandiere}</span>" if extra_bandiere else ""
    
    if len(nome) == 7 and nome[3] == '/':
        c1, c2 = nome[:3], nome[4:]
        if c1 in flags and c2 in flags:
            nome_spaziato = nome.replace("/", " / ")
            img1 = f"<img src='https://flagcdn.com/w80/{flags[c1]}.png' width='54' style='border-radius:3px; box-shadow: 0 0 4px rgba(0,0,0,0.5); margin-right: 5px;'>"
            img2 = f"<img src='https://flagcdn.com/w80/{flags[c2]}.png' width='54' style='border-radius:3px; box-shadow: 0 0 4px rgba(0,0,0,0.5);'>"
            titolo = f"<div style='margin-bottom: 5px; display: flex; align-items: center;'>{img1}{img2}{extra_span}</div><span style='color: #FFD700;'>{nome_spaziato}</span>"
        else:
            nome_spaziato = nome.replace("/", " / ")
            titolo = f"<div style='margin-bottom: 5px; display: flex; align-items: center;'>{extra_span}</div><span style='color: #FFD700;'>{nome_spaziato}</span>" if extra_span else f"<span style='color: #FFD700;'>{nome_spaziato}</span>"
    else:
        titolo = f"<div style='margin-bottom: 5px; display: flex; align-items: center;'>{extra_span}</div><span style='color: #FFD700;'>{nome}</span>" if extra_span else f"<span style='color: #FFD700;'>{nome}</span>"
        
    return f"<div style='font-size: 1.4rem; font-weight: bold; white-space: nowrap; margin-bottom: -5px;'>{titolo} <span style='font-size: 0.85rem; padding-left: 4px; vertical-align: middle; color: #abb2bf;'>{badge}</span></div>"

def formatta_eur(valore_str):
    try:
        val_float = float(valore_str)
        formattato = f"{val_float:,.2f}"
        return formattato.replace(",", "X").replace(".", ",").replace("X", ".")
    except (ValueError, TypeError):
        return "0,00"

def get_eur_rate(valuta, prezzi):
    if valuta == "EUR": return 1.0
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
    
    if valuta == "USD": return 1.0 / eur_usd
    if valuta == "GBP": return (gbp_usd / eur_usd) if gbp_usd else (1.25 / eur_usd)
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
        usd_cad = prezzi.get("USD/CAD")
        aud_cad = prezzi.get("AUD/CAD")
        aud_nzd = prezzi.get("AUD/NZD")
        if usd_cad and aud_cad and aud_nzd:
            eur_cad = eur_usd * usd_cad
            eur_aud = eur_cad / aud_cad
            eur_nzd = eur_aud * aud_nzd
            return 1.0 / eur_nzd
        return 0.58 / eur_usd
    return 1.0

def is_oltrepassato(tipo, direzione, livello_ideale, prezzo_live):
    if not prezzo_live or not livello_ideale: return False
    if tipo == "STOP":
        if direzione == "BUY": return prezzo_live > livello_ideale
        if direzione == "SELL": return prezzo_live < livello_ideale
    elif tipo == "LIMIT":
        if direzione == "BUY": return prezzo_live < livello_ideale
        if direzione == "SELL": return prezzo_live > livello_ideale
    return False

def piazza_restore(conto, nome, cmd_dict):
    mem = carica_memoria(conto)
    if nome in mem:
        mem[nome]["comando_restore"] = cmd_dict
        mem[nome]["alert_falso_allarme"] = ""
        salva_memoria(conto, mem)
        st.toast(f"Comando di RECOVERY inviato per {nome}! In attesa di esecuzione...", icon="✅")
        st.rerun()

@st.dialog("Diario di Bordo (WIP)")
def mostra_diario_wip(nome_strumento, storico, conto=None):
    st.markdown(f"### 📈 Cronologia: {nome_strumento}")
    st.markdown("---")
    if storico:
        totale = 0.0
        for riga in storico:
            match = re.search(r"\[Parziale:\s*([+-]?\d+(?:\.\d+)?)\s*€\]", riga)
            if match:
                totale += float(match.group(1))
        
        righe_eventi = []
        for riga in storico:
            riga_colorata = re.sub(r"(\[Parziale:.*?\])", r"<span style='color: #FFD700;'>\1</span>", riga)
            righe_eventi.append(f"&bull; {riga_colorata}<br>")
        
        segno = "+" if totale > 0 else ""
        col_tot = "#09ab3b" if totale > 0 else ("#ff4b4b" if totale < 0 else "#FFD700")
        
        html_str = f"<div style='margin-bottom: 12px; padding-bottom: 8px; border-bottom: 1px dashed rgba(255,255,255,0.2); font-size: 1.05rem;'>"
        html_str += f"<span style='color: #FFD700;'><b>Totale aggiornato:</b> <span style='color: {col_tot}; font-weight: bold;'>{segno}{totale:.2f} €</span></span></div>"
        html_str += "<div style='font-size: 0.85rem; line-height: 1.6; max-height: 350px; overflow-y: auto; padding-right: 5px;'>"
        html_str += "".join(righe_eventi)
        html_str += "</div>"
        
        st.html(html_str)
    else:
        st.info("Nessun evento registrato in questo ciclo.")
        
    if conto:
        mem = carica_memoria(conto)
        stats = mem.get(nome_strumento, {}).get("stats", {})
        if stats:
            st.html("<div style='margin-top: 15px; margin-bottom: 5px; font-weight: 700; color: #00FFCC; font-size: 0.95rem;'>📊 Riepilogo Statistiche Ciclo</div>")
            
            righe_sottotrading = []
            fasi_sotto = ["Micro", "Flip", "Ticket1", "Ticket2", "OverGain", "OverLoss", "Ultima"]
            tot_pnl_sub = 0.0
            tot_trade_sub = 0
            tot_prof_sub = 0
            tot_loss_sub = 0
            
            for k in fasi_sotto:
                s_data = stats.get(k, {"pnl": 0.0, "totale": 0, "profit": 0, "loss": 0})
                pnl = s_data.get("pnl", 0.0)
                tot = s_data.get("totale", 0)
                prof = s_data.get("profit", 0)
                loss = s_data.get("loss", 0)
                tot_pnl_sub += pnl
                tot_trade_sub += tot
                tot_prof_sub += prof
                tot_loss_sub += loss
                
                col_p = "#09ab3b" if pnl > 0 else ("#ff4b4b" if pnl < 0 else "#aaa")
                seg = "+" if pnl > 0 else ""
                righe_sottotrading.append(f"""
                <tr style='border-bottom: 1px solid rgba(255,255,255,0.05);'>
                    <td style='padding: 6px 10px; text-align: left;'><b>{k}</b></td>
                    <td style='padding: 6px 10px; text-align: center;'>{tot}</td>
                    <td style='padding: 6px 10px; text-align: center; color: #09ab3b;'>{prof}</td>
                    <td style='padding: 6px 10px; text-align: center; color: #ff4b4b;'>{loss}</td>
                    <td style='padding: 6px 10px; text-align: right; color: {col_p}; font-weight: bold;'>{seg}{pnl:.2f} €</td>
                </tr>
                """)
            
            col_sub = "#09ab3b" if tot_pnl_sub > 0 else ("#ff4b4b" if tot_pnl_sub < 0 else "#aaa")
            seg_sub = "+" if tot_pnl_sub > 0 else ""
            
            riga_totale_sub = f"""
            <tr style='background-color: rgba(255,215,0,0.08); border-top: 1px solid rgba(255,215,0,0.3); border-bottom: 1px solid rgba(255,215,0,0.3); font-weight: bold;'>
                <td style='padding: 8px 10px; text-align: left; color: #FFD700;'>Totale Sottotrading</td>
                <td style='padding: 8px 10px; text-align: center; color: #FFD700;'>{tot_trade_sub}</td>
                <td style='padding: 8px 10px; text-align: center; color: #09ab3b;'>{tot_prof_sub}</td>
                <td style='padding: 8px 10px; text-align: center; color: #ff4b4b;'>{tot_loss_sub}</td>
                <td style='padding: 8px 10px; text-align: right; color: {col_sub}; font-weight: bold;'>{seg_sub}{tot_pnl_sub:.2f} €</td>
            </tr>
            """
            
            # Assicurazione e Fase3
            ass_data = stats.get("Assicurazione", {"pnl": 0.0})
            ass_pnl = ass_data.get("pnl", 0.0)
            col_ass = "#09ab3b" if ass_pnl > 0 else ("#ff4b4b" if ass_pnl < 0 else "#aaa")
            seg_ass = "+" if ass_pnl > 0 else ""
            riga_ass = f"""
            <tr style='border-bottom: 1px solid rgba(255,255,255,0.05);'>
                <td style='padding: 6px 10px; text-align: left;'><b>Assicurazione</b></td>
                <td style='padding: 6px 10px; text-align: center;'>-</td>
                <td style='padding: 6px 10px; text-align: center;'>-</td>
                <td style='padding: 6px 10px; text-align: center;'>-</td>
                <td style='padding: 6px 10px; text-align: right; color: {col_ass}; font-weight: bold;'>{seg_ass}{ass_pnl:.2f} €</td>
            </tr>
            """
            
            f3_data = stats.get("Fase3", {"pnl": 0.0})
            f3_pnl = f3_data.get("pnl", 0.0)
            col_f3 = "#09ab3b" if f3_pnl > 0 else ("#ff4b4b" if f3_pnl < 0 else "#aaa")
            seg_f3 = "+" if f3_pnl > 0 else ""
            riga_f3 = f"""
            <tr style='border-bottom: 1px solid rgba(255,255,255,0.05);'>
                <td style='padding: 6px 10px; text-align: left;'><b>Fase 3</b></td>
                <td style='padding: 6px 10px; text-align: center;'>-</td>
                <td style='padding: 6px 10px; text-align: center;'>-</td>
                <td style='padding: 6px 10px; text-align: center;'>-</td>
                <td style='padding: 6px 10px; text-align: right; color: {col_f3}; font-weight: bold;'>{seg_f3}{f3_pnl:.2f} €</td>
            </tr>
            """
            
            tot_generale = tot_pnl_sub + ass_pnl + f3_pnl
            col_gen = "#09ab3b" if tot_generale > 0 else ("#ff4b4b" if tot_generale < 0 else "#aaa")
            seg_gen = "+" if tot_generale > 0 else ""
            
            riga_totale_ciclo = f"""
            <tr style='background-color: rgba(0,255,204,0.08); border-top: 1px solid rgba(0,255,204,0.3); font-weight: bold;'>
                <td colspan='4' style='padding: 8px 10px; text-align: left; color: #00FFCC;'>TOTALE CICLO (Sub + Ass + F3)</td>
                <td style='padding: 8px 10px; text-align: right; color: {col_gen}; font-weight: bold; font-size: 0.9rem;'>{seg_gen}{tot_generale:.2f} €</td>
            </tr>
            """
            
            tabella_html = f"""
            <div class='table-responsive'>
            <table style='width: 100%; border-collapse: collapse; font-size: 0.82rem; background-color: rgba(255,255,255,0.03); border-radius: 6px; overflow: hidden; margin-top: 5px;'>
                <thead>
                    <tr style='background-color: rgba(255,255,255,0.08); color: #888; text-transform: uppercase; font-size: 0.75rem;'>
                        <th style='padding: 8px 10px; text-align: left;'>Fase / Modulo</th>
                        <th style='padding: 8px 10px; text-align: center;'>Trade</th>
                        <th style='padding: 8px 10px; text-align: center;'>Profit</th>
                        <th style='padding: 8px 10px; text-align: center;'>Loss</th>
                        <th style='padding: 8px 10px; text-align: right;'>PnL (€)</th>
                    </tr>
                </thead>
                <tbody>
                    {''.join(righe_sottotrading)}
                    {riga_totale_sub}
                    {riga_ass}
                    {riga_f3}
                    {riga_totale_ciclo}
                </tbody>
            </table>
            </div>
            """
            st.html(tabella_html)
    st.markdown("---")

@st.dialog("📈 Cronologia Trend WIP")
def mostra_diario_wip_trend(nome_strumento, storico, conto=None):
    st.markdown(f"### 📈 Cronologia Trend WIP: {nome_strumento}")
    st.markdown("---")
    
    conto_eff = conto or st.session_state.get("conto_selezionato", "FIORDOK_DEMO")
    mem_conto = carica_memoria(conto_eff)
    dati_inst = mem_conto.get(nome_strumento, {})
    stato_sys = leggi_stato_sistema(conto_eff)
    prezzi_live = stato_sys.get("prezzi_live", {})
    px = prezzi_live.get(nome_strumento)

    pos_core = dati_inst.get("posizioni_core", [])
    pos_incr = dati_inst.get("posizioni_incr", [])
    dir_t = dati_inst.get("direzione", "")

    c_cfg = CONFIG_STRUMENTI.get(nome_strumento, {})
    c_mult = c_cfg.get("moltiplicatore", 1)
    c_valore_punto = c_cfg.get("valore_punto", 1)
    c_valuta = c_cfg.get("valuta", "USD")
    c_rate = get_eur_rate(c_valuta, prezzi_live)

    # 1. Core [size] [Aperta/Chiusa]: +-xxxx €
    sz_core = None
    if pos_core:
        c_p = pos_core[0]
        e_c = float(c_p.get("entry", 0))
        sz_c = float(c_p.get("size", 1))
        sz_core = int(sz_c) if sz_c == int(sz_c) else sz_c
        dir_c = c_p.get("direction", dir_t or "LONG")
        if px and c_mult > 0:
            pts_c = (px - e_c)/c_mult if dir_c == "LONG" else (e_c - px)/c_mult
            pnl_c = pts_c * sz_c * c_valore_punto * c_rate
        else:
            pnl_c = 0.0
        stato_c_lbl = "Aperta"
    else:
        pnl_c = 0.0
        for r in (storico or []):
            if any(k.upper() in r.upper() for k in ("Close Core", "Stop Core", "Trailing Core", "Paracadute Core", "Reverse", "STOP MANUALE Core", "STOP Core", "STOP")):
                m_sz = re.search(r"Core\s*(?:\([^)]+\)\s*)?\((\d+(?:\.\d+)?)\)", r, re.IGNORECASE)
                if not m_sz:
                    m_sz = re.search(r"Core\s*\[?\(?(\d+(?:\.\d+)?)\)?\]?", r, re.IGNORECASE)
                if m_sz:
                    try:
                        v_sz = float(m_sz.group(1))
                        sz_core = int(v_sz) if v_sz == int(v_sz) else v_sz
                    except Exception:
                        sz_core = m_sz.group(1)
                m_c = re.search(r"\[PnL:\s*([+-]?\d+(?:[\.,]\d+)?)\s*€\]", r)
                if m_c:
                    pnl_c = float(m_c.group(1).replace(",", "."))
                    break
        if sz_core is None:
            sz_def = float(dati_inst.get("size", dati_inst.get("size_i", 1)))
            sz_core = int(sz_def) if sz_def == int(sz_def) else sz_def
        stato_c_lbl = "Chiusa"

    col_oro = "#FFD700"
    segno_c = "+" if pnl_c >= 0.5 else ""
    col_c = "#00E676" if pnl_c >= 0.5 else ("#FA8072" if pnl_c <= -0.5 else "#cccccc")
    line1_html = f"<div><span style='color: {col_oro}; font-weight: normal;'>Core [{sz_core}] [{stato_c_lbl}]:</span> <span style='color: {col_c}; font-weight: normal;'>{segno_c}{pnl_c:.0f} €</span></div>"

    # 2. Incr. Chiusi [n1]: +-yyyy €
    tot_inc_c = 0.0
    n_inc_c = 0
    sz_inc_c = 0.0
    for r in (storico or []):
        if not any(k.upper() in r.upper() for k in ("Close Core", "Stop Core", "Trailing Core", "Paracadute Core", "STOP MANUALE Core", "Stop Core")):
            m_inc = re.search(r"\[PnL:\s*([+-]?\d+(?:[\.,]\d+)?)\s*€\]", r)
            if m_inc:
                tot_inc_c += float(m_inc.group(1).replace(",", "."))
                n_inc_c += 1
                m_sz_i = re.search(r"(?:Incr|Bancomat|FIFO|Scalino)\s*(?:\([^)]+\)\s*)?\((\d+(?:\.\d+)?)\)", r)
                if m_sz_i:
                    sz_inc_c += float(m_sz_i.group(1))
                else:
                    sz_inc_c += float(dati_inst.get("scala", dati_inst.get("size_i", 1)))
    segno_ic = "+" if tot_inc_c >= 0.5 else ""
    col_ic = "#00E676" if tot_inc_c >= 0.5 else ("#FA8072" if tot_inc_c <= -0.5 else "#cccccc")
    line2_html = f"<div><span style='color: {col_oro}; font-weight: normal;'>Incr. Chiusi [{n_inc_c}]:</span> <span style='color: {col_ic}; font-weight: normal;'>{segno_ic}{tot_inc_c:.0f} €</span></div>"

    # 3. Incr. Aperti [n2]: +-zzzz €
    tot_inc_a = 0.0
    sz_inc_a = 0.0
    n_inc_a = len(pos_incr)
    for ip in pos_incr:
        e_i = float(ip.get("entry", 0))
        sz_i = float(ip.get("size", 1))
        sz_inc_a += sz_i
        dir_i = ip.get("direction", dir_t or "LONG")
        if px and c_mult > 0:
            pts_i = (px - e_i)/c_mult if dir_i == "LONG" else (e_i - px)/c_mult
            tot_inc_a += (pts_i * sz_i * c_valore_punto * c_rate)
    segno_ia = "+" if tot_inc_a >= 0.5 else ""
    col_ia = "#00E676" if tot_inc_a >= 0.5 else ("#FA8072" if tot_inc_a <= -0.5 else "#cccccc")
    line3_html = f"<div><span style='color: {col_oro}; font-weight: normal;'>Incr. Aperti [{n_inc_a}]:</span> <span style='color: {col_ia}; font-weight: normal;'>{segno_ia}{tot_inc_a:.0f} €</span></div>"

    # 4. Totale PnL Ciclo e Rendimento % sul Margine Impiegato (Opzione B)
    try:
        sz_c_val = float(sz_core)
    except Exception:
        sz_c_val = float(dati_inst.get("size", dati_inst.get("size_i", 1)))
    margine_u = float(c_cfg.get("margine_unitario", 300))
    tot_contratti = sz_c_val + sz_inc_c + sz_inc_a
    margine_totale = tot_contratti * margine_u
    tot_pnl_ciclo = pnl_c + tot_inc_c + tot_inc_a

    segno_tot = "+" if tot_pnl_ciclo >= 0.5 else ""
    col_tot = "#00E676" if tot_pnl_ciclo >= 0.5 else ("#FA8072" if tot_pnl_ciclo <= -0.5 else "#cccccc")
    line_tot_html = f"<div><span style='color: {col_oro}; font-weight: normal;'>Totale:</span> <span style='color: {col_tot}; font-weight: normal;'>{segno_tot}{tot_pnl_ciclo:.0f} €</span></div>"

    rendimento_pct = (tot_pnl_ciclo / margine_totale * 100.0) if margine_totale > 0 else 0.0
    segno_rend = "+" if rendimento_pct >= 0.005 else ""
    col_rend = "#00E676" if rendimento_pct >= 0.005 else ("#FA8072" if rendimento_pct <= -0.005 else "#cccccc")
    margine_fmt = f"{margine_totale:,.0f}".replace(",", ".")
    line4_html = f"<div><span style='color: {col_oro}; font-weight: normal;'>Rendimento:</span> <span style='color: {col_rend}; font-weight: normal;'>{segno_rend}{rendimento_pct:.2f}%</span> <span style='color: #888; font-size: 0.85rem;'>(su {margine_fmt} €)</span></div>"

    # Box Sintesi + Linea Divisoria
    box_sintesi_html = f"""
    <div style='background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.12); border-radius: 6px; padding: 10px 14px; font-family: monospace; font-size: 0.95rem; line-height: 1.6; margin-bottom: 8px;'>
        {line1_html}
        {line2_html}
        {line3_html}
        {line_tot_html}
        {line4_html}
    </div>
    <div style='letter-spacing: 2px; color: rgba(255,255,255,0.3); text-align: center; margin-bottom: 12px; font-weight: bold; font-size: 0.9rem;'>================================================</div>
    """
    st.html(box_sintesi_html)

    if storico:
        righe_eventi = []
        for riga in storico:
            riga_arr = re.sub(r"\[PnL:\s*([+-]?\d+)(?:[\.,]\d+)?\s*€\]", r"[PnL: \1 €]", riga)
            riga_colorata = re.sub(r"(\[PnL:.*?\])", r"<span style='color: #FFD700;'>\1</span>", riga_arr)
            righe_eventi.append(f"&bull; {riga_colorata}<br>")
        
        eventi_html = f"<div style='font-size: 0.85rem; line-height: 1.6; max-height: 350px; overflow-y: auto; padding-right: 5px;'>{''.join(righe_eventi)}</div>"
        st.html(eventi_html)
    else:
        st.info("Nessun evento Trend registrato in questo ciclo.")
    st.markdown("---")

def get_ig_headers(conto_selezionato):
    if DEV_MODE: return None
    token_path = os.path.join(conto_selezionato, FILE_TOKEN)
    env_path = os.path.join(conto_selezionato, ".env")
    if not os.path.exists(token_path):
        return None
    try:
        with open(token_path, "r") as f:
            t = json.load(f)
        config_env = dotenv_values(env_path)
        return {
            "X-IG-API-KEY": config_env.get("IG_API_KEY", ""),
            "CST": t.get("CST", ""),
            "X-SECURITY-TOKEN": t.get("X-SECURITY-TOKEN", ""),
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Version": "2"
        }
    except:
        return None

def riavvia_deployment_motore(nome_conto):
    """
    Riavvia il deployment Kubernetes associato al singolo conto selezionato.
    Riavvia ESCLUSIVAMENTE il pod del conto selezionato, lasciando intatti tutti gli altri.
    """
    conto_upper = nome_conto.upper()
    mappa_deployments = {
        "DANY_DEMO": "macchinetta-motore-dany",
        "DANY_REALE": "macchinetta-motore-dany",
        "BONGIOLO_DEMO": "macchinetta-motore-bongiolo",
        "FIORDOK_DEMO": "macchinetta-motore-fiordok",
        "FIORDOK_REALE": "macchinetta-motore-fiordok-reale"
    }
    dep_name = mappa_deployments.get(conto_upper)
    if not dep_name:
        return False, f"Nessun deployment associato al conto {nome_conto}"
    
    token_file = "/var/run/secrets/kubernetes.io/serviceaccount/token"
    ca_file = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
    if not os.path.exists(token_file):
        return False, "Operazione disponibile solo su server Kubernetes (in locale il cluster non è presente)"
    
    try:
        with open(token_file, "r") as f:
            token = f.read().strip()
        url = f"https://kubernetes.default.svc/apis/apps/v1/namespaces/macchinetta/deployments/{dep_name}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/strategic-merge-patch+json"
        }
        ora_iso = datetime.now(timezone.utc).isoformat()
        payload = {
            "spec": {
                "template": {
                    "metadata": {
                        "annotations": {
                            "kubectl.kubernetes.io/restartedAt": ora_iso
                        }
                    }
                }
            }
        }
        r = requests.patch(url, headers=headers, json=payload, verify=ca_file, timeout=10)
        if r.status_code in (200, 201):
            return True, f"Riavvio pod avviato per {dep_name}. Il motore si ricollega in pochi secondi."
        else:
            return False, f"Errore Kubernetes ({r.status_code}): {r.text[:150]}"
    except Exception as e:
        return False, f"Errore durante la richiesta al cluster: {e}"

def chiudi_posizioni_trend_su_ig(conto, nome_strumento):
    """Chiude immediatamente a mercato le posizioni reali su IG appartenenti ESCLUSIVAMENTE a Trend."""
    h = get_ig_headers(conto)
    if not h:
        return False, "Headers IG non disponibili", []
    
    base_url = "https://api.ig.com/gateway/deal" if "_REALE" in conto.upper() else "https://demo-api.ig.com/gateway/deal"
    epic = CONFIG_STRUMENTI.get(nome_strumento, {}).get("epic")
    
    h_v2 = h.copy()
    h_v2["VERSION"] = "2"
    
    from ig_request_manager import ig_api_request
    try:
        r = ig_api_request("GET", f"{base_url}/positions", headers=h_v2, timeout=8)
        if not r or r.status_code != 200:
            return False, f"Errore recupero posizioni IG ({r.status_code if r else 'Timeout'})", []
        
        pos_list = r.json().get("positions", [])
        chiusi = 0
        chiusi_dettagli = []
        errori = []
        rimaste = []
        
        h_del = h.copy()
        h_del["VERSION"] = "1"
        h_del["_method"] = "DELETE"
        
        dati_inst_trend = carica_memoria_trend(conto).get(nome_strumento, {})
        try:
            from oneshot_deals_manager import get_tutti_deal_oneshot_account
            oneshot_deals = get_tutti_deal_oneshot_account(conto)
        except Exception:
            oneshot_deals = set()
        from trend_deals_manager import filtra_posizioni_trend_ig, rimuovi_deal_trend
        pos_filtrate = filtra_posizioni_trend_ig(
            pos_list,
            conto,
            nome_strumento,
            epic=epic,
            dati_strumento=dati_inst_trend,
            excluded_deals=oneshot_deals,
        )

        for p in pos_filtrate:
            m = p.get("market", {})
            pos = p.get("position", {})
            p_epic = m.get("epic", "")
            deal_id = pos.get("dealId")
            direction = pos.get("direction")
            size = pos.get("size")
            m_status = m.get("marketStatus", "TRADEABLE")
            
            if m_status != "TRADEABLE":
                errori.append(f"{m_status}")
                rimaste.append(pos)
                continue
            
            if deal_id and direction and size:
                dir_chiusura = "SELL" if direction in ("BUY", "LONG") else "BUY"
                body = {
                    "dealId": deal_id,
                    "direction": dir_chiusura,
                    "size": str(int(size)) if float(size).is_integer() else str(size),
                    "orderType": "MARKET"
                }
                r_c = ig_api_request("POST", f"{base_url}/positions/otc", headers=h_del, payload=body, timeout=10)
                accettato = False
                c_data = {}
                if r_c and r_c.status_code == 200:
                    ref = r_c.json().get("dealReference")
                    if ref:
                        for _ in range(4):
                            time.sleep(1.0)
                            try:
                                r_conf = ig_api_request("GET", f"{base_url}/confirms/{ref}", headers={"X-IG-API-KEY": h.get("X-IG-API-KEY"), "CST": h.get("CST"), "X-SECURITY-TOKEN": h.get("X-SECURITY-TOKEN"), "VERSION": "1"}, timeout=5)
                                if r_conf and r_conf.status_code == 200:
                                    c_data = r_conf.json()
                                    if c_data.get("dealStatus") == "ACCEPTED":
                                        accettato = True
                                        break
                                    elif c_data.get("dealStatus") == "REJECTED":
                                        errori.append(c_data.get("reason", "REJECTED"))
                                        break
                            except Exception:
                                pass
                    if accettato:
                        chiusi += 1
                        try:
                            rimuovi_deal_trend(conto, p_epic or epic, deal_id, label=f"Dashboard STOP {nome_strumento}")
                        except Exception:
                            pass
                        c_lvl = c_data.get("level")
                        c_prof = c_data.get("profit")
                        op_lvl = pos.get("level") or pos.get("openLevel")
                        pnl_calc = 0.0
                        if c_prof is not None:
                            pnl_calc = float(c_prof)
                        elif c_lvl and op_lvl:
                            try:
                                c_cfg = CONFIG_STRUMENTI.get(nome_strumento, {})
                                c_mult = float(c_cfg.get("moltiplicatore", 1))
                                c_vp = float(c_cfg.get("valore_punto", 1))
                                c_val = c_cfg.get("valuta", "USD")
                                c_r = get_eur_rate(c_val) if "get_eur_rate" in globals() else 1.0
                                pts = (float(c_lvl) - float(op_lvl))/c_mult if direction in ("BUY", "LONG") else (float(op_lvl) - float(c_lvl))/c_mult
                                pnl_calc = pts * float(size) * c_vp * c_r
                            except Exception:
                                pass
                        chiusi_dettagli.append({
                            "deal_id": deal_id,
                            "direction": direction,
                            "size": float(size),
                            "open_level": float(op_lvl or 0.0),
                            "close_level": float(c_lvl or 0.0),
                            "pnl_eur": round(pnl_calc, 2)
                        })
                    else:
                        rimaste.append(pos)
                else:
                    errori.append(f"HTTP {r_c.status_code if r_c else 'Timeout'}")
                    rimaste.append(pos)
                time.sleep(0.5)
                    
        if rimaste or errori:
            err_str = ", ".join(set(errori)) if errori else "Posizioni non chiuse"
            return False, err_str, rimaste
        if chiusi == 0:
            return True, "0 posizioni Trend aperte da chiudere su IG", []
        return True, f"{chiusi} posizioni chiuse", chiusi_dettagli
    except Exception as e:
        return False, str(e), []

def scrivi_console_log(messaggio, conto):
    try:
        path_log = os.path.join(conto, CONSOLE_LOG_FILE)
        t_str = now_it().strftime("%H:%M:%S")
        with open(path_log, "a", encoding="utf-8") as f:
            f.write(f"[{t_str}] {messaggio}\n")
    except Exception:
        pass

def _get_oneshot_pfoglio_context(conto):
    """Restituisce mappa EPIC/prezzi/deal/ordini OneShot per riconoscimento in Pfoglio e Chiusure."""
    os_cfg_map = {}
    os_quotes = {}
    os_deals = set()
    os_orders = set()
    try:
        from oneshot_deals_manager import get_tutti_deal_oneshot_account, get_tutti_ordini_oneshot_account
        os_deals = get_tutti_deal_oneshot_account(conto)
        os_orders = get_tutti_ordini_oneshot_account(conto)
    except Exception:
        pass
    try:
        from macchinetta_oneshot import carica_oneshot_state, get_default_oneshot_config
        os_st = carica_oneshot_state(conto)
        os_cfg = os_st.get("config") or get_default_oneshot_config()
        quotes_raw = os_st.get("quotes") or {}
        for m in os_cfg.get("markets", []):
            if not isinstance(m, dict) or not m.get("epic"):
                continue
            ep = str(m["epic"]).strip()
            disp_name = m.get("name", ep)
            if ep == "CS.D.CFEGOLD.CEB.IP":
                disp_name = "Spot Gold (1 USD)"
            elif ep == "IX.D.SPTRD.IEB.IP":
                disp_name = "US 500 Cash (1 USD)"
            dec_m = int(m.get("decimali", 2) or 2)
            os_cfg_map[ep] = {
                "name": disp_name,
                "epic": ep,
                "decimali": dec_m,
                "moltiplicatore": float(m.get("pip_value", 1.0) or 1.0),
                "valore_punto": float(m.get("contract_size", 1.0) or 1.0),
                "valuta": str(m.get("currency", "EUR") or "EUR"),
                "timeframe_hours": int(m.get("timeframe_hours", 1) or 1),
                "strategy_mode": str(os_cfg.get("strategy_mode", "H2") or "H2").strip().upper(),
            }
            q_ep = quotes_raw.get(ep) or {}
            if q_ep.get("bid") and (q_ep.get("ask") or q_ep.get("offer")):
                ask_v = q_ep.get("ask") if q_ep.get("ask") is not None else q_ep.get("offer")
                os_quotes[disp_name] = round((float(q_ep["bid"]) + float(ask_v)) / 2.0, dec_m)
    except Exception:
        pass
    return os_cfg_map, os_quotes, os_deals, os_orders


def calcola_ruolo_posizione(nome_strum, dir_pos, sz_pos, param_memoria, pos_dict, *args, pos_data=None, **kwargs):
    if pos_data is None: pos_data = []
    deal_id = pos_dict.get("dealId") or pos_dict.get("deal_id")
    deal_ref = str(pos_dict.get("dealReference") or "").strip()

    tipo_strategia = param_memoria.get("tipo_strategia", "RANGE")
    if tipo_strategia != "ONESHOT" and (deal_ref.startswith("OS_") or kwargs.get("is_oneshot")):
        tipo_strategia = "ONESHOT"
    if tipo_strategia not in ("TREND", "ONESHOT") and deal_id:
        try:
            from oneshot_deals_manager import is_deal_oneshot
            if is_deal_oneshot(kwargs.get("conto"), deal_id):
                tipo_strategia = "ONESHOT"
        except Exception:
            pass
    if tipo_strategia not in ("TREND", "ONESHOT") and deal_id:
        try:
            from trend_deals_manager import get_tutti_deal_trend_account
            if str(deal_id).strip() in get_tutti_deal_trend_account(kwargs.get("conto")):
                tipo_strategia = "TREND"
        except Exception:
            pass

    if tipo_strategia == "ONESHOT":
        dir_str = "LONG" if dir_pos in ("BUY", "LONG") else "SHORT"
        s_mode = str(param_memoria.get("strategy_mode") or "").strip().upper()
        tf_h = int(param_memoria.get("timeframe_hours", 2) or 2)
        tf_badge = "D1" if s_mode == "D1" else f"H{tf_h}"
        return f"<span style='color: #38bdf8; font-weight: bold;'>🎯 OneShot ({dir_str}) <span style='color: #FFD700;'>[{tf_badge}]</span></span>"
    
    if tipo_strategia == "TREND":
        tf_val = param_memoria.get("timeframe", "HOUR")
        tf_map = {"MINUTE_5": "M5", "MINUTE_10": "M10", "HOUR": "H1", "HOUR_4": "H4", "DAY": "D1"}
        tf_str = tf_map.get(tf_val, tf_val)
        
        pos_core = param_memoria.get("posizioni_core", [])
        pos_incr = param_memoria.get("posizioni_incr", [])
        dir_str = 'LONG' if dir_pos in ('BUY', 'LONG') else 'SHORT'
        
        if deal_id and any(str(c.get("ticket")) == str(deal_id) for c in pos_core):
            return f"<span style='color: #FF8C00; font-weight: bold;'>Core ({dir_str}) <span style='color: #FFD700;'>[{tf_str}]</span></span>"
        
        if deal_id:
            for idx, i_d in enumerate(pos_incr):
                if str(i_d.get("ticket")) == str(deal_id):
                    return f"<span style='color: #38bdf8; font-weight: bold;'>Incremento n. {idx+1} <span style='color: #FFD700;'>[{tf_str}]</span></span>"
        
        s_c = float(param_memoria.get("size", 1))
        if abs(sz_pos - s_c) < 0.001:
            return f"<span style='color: #FF8C00; font-weight: bold;'>Core ({dir_str}) <span style='color: #FFD700;'>[{tf_str}]</span></span>"
        return f"<span style='color: #38bdf8; font-weight: bold;'>Incremento <span style='color: #FFD700;'>[{tf_str}]</span></span>"
        
    s_c = float(param_memoria.get("size", 0))
    if s_c <= 0: return "-"
    stato_sys = param_memoria.get("stato", "")
    s_m = max(1.0, s_c / 2)
    s_q = max(0.1, s_c / 4)
    
    has_limits = bool(pos_dict.get('limitLevel') or pos_dict.get('limitDistance') or pos_dict.get('stopLevel') or pos_dict.get('stopDistance'))
    dir_label = "LONG" if dir_pos in ('BUY', 'LONG') else "SHORT"
    
    if abs(sz_pos - s_c) < 0.001: 
        return f"Core ({dir_label})"
    elif abs(sz_pos - s_m) < 0.001:
        if "FASE_1" in stato_sys: 
            return "Micro" if has_limits else "Assicurazione"
        if "TICKET1" in stato_sys: return "Ticket1"
        if param_memoria.get("ticket2_active") and dir_pos == param_memoria.get("ticket2_dir") and not pos_dict.get('stopLevel'):
            return "Ticket2"
        if "SATELLITE" in stato_sys: return "SAT1" if dir_pos == param_memoria.get("sat_dir", "") else "OverGain"
        if "FASE_3" in stato_sys: return "Ultima"
        return "SAT1" if "FASE_2" in stato_sys else ("Micro" if has_limits else "Assicurazione")
    elif abs(sz_pos - s_q) < 0.001: 
        if "SATELLIT" in stato_sys:
            if "OL" in stato_sys:
                sat_price = float(param_memoria.get("sat_price", 0))
                tp = float(param_memoria.get("tp", 0))
                c = CONFIG_STRUMENTI.get(nome_strum, {})
                mult = c.get("moltiplicatore", 1)
                if sat_price > 0 and tp > 0:
                    pos_level = float(pos_dict.get('level', 0))
                    distance_pts = abs(pos_level - sat_price) / mult
                    if distance_pts > (tp / 8):
                        return "OverLoss"
                return "SAT2"
            return "Posizione (1/4)"
    elif abs(sz_pos - s_c * 0.15) < 0.001: return "Ultima"
    elif abs(sz_pos - s_c * 0.35) < 0.001: return f"Core ({dir_label}) (Taglio 1)"
    elif abs(sz_pos - s_c * 0.50) < 0.001: return f"Core ({dir_label}) (Taglio 2)"
    return "Posizione Orfana"

get_role_pos = calcola_ruolo_posizione

def chiudi_singola_posizione_ig(conto, deal_id, nome_strumento, direction_open, size, ruolo_label=""):
    """
    Chiude a mercato una singola posizione su IG tramite DELETE /positions/otc con verifica conferma,
    riconciliazione della memoria (Core / Incr per Trend e Range), registrazione in storico CSV,
    aggiornamento del diario WIP per la Sintesi Trend e invio notifica push.
    """
    h = get_ig_headers(conto)
    if not h:
        return False, "Headers IG non disponibili", None

    base_url = "https://api.ig.com/gateway/deal" if "_REALE" in conto.upper() else "https://demo-api.ig.com/gateway/deal"
    h_del = h.copy()
    h_del["VERSION"] = "1"
    h_del["_method"] = "DELETE"

    dir_chiusura = "SELL" if str(direction_open).upper() in ("BUY", "LONG") else "BUY"
    sz_num = float(size)
    sz_str = str(int(sz_num)) if sz_num.is_integer() else str(sz_num)

    body = {
        "dealId": str(deal_id),
        "direction": dir_chiusura,
        "size": sz_str,
        "orderType": "MARKET"
    }

    from ig_request_manager import ig_api_request
    try:
        r_c = ig_api_request("POST", f"{base_url}/positions/otc", headers=h_del, payload=body, timeout=10)
        if not r_c or r_c.status_code != 200:
            err_code = r_c.status_code if r_c else "Timeout"
            return False, f"Errore invio chiusura IG (HTTP {err_code})", None

        ref = r_c.json().get("dealReference")
        if not ref:
            return False, "Nessun dealReference ricevuto da IG", None

        accettato = False
        c_data = {}
        for _ in range(5):
            time.sleep(1.0)
            try:
                r_conf = ig_api_request(
                    "GET",
                    f"{base_url}/confirms/{ref}",
                    headers={
                        "X-IG-API-KEY": h.get("X-IG-API-KEY"),
                        "CST": h.get("CST"),
                        "X-SECURITY-TOKEN": h.get("X-SECURITY-TOKEN"),
                        "VERSION": "1"
                    },
                    timeout=5
                )
                if r_conf and r_conf.status_code == 200:
                    c_data = r_conf.json()
                    status = c_data.get("dealStatus")
                    if status == "ACCEPTED":
                        accettato = True
                        break
                    elif status == "REJECTED":
                        return False, f"Chiusura rifiutata da IG: {c_data.get('reason', 'REJECTED')}", None
            except Exception:
                pass

        if not accettato:
            return False, "Conferma chiusura non pervenuta da IG (possibile ritardo)", None

        close_lvl = float(c_data.get("level") or 0.0)
        c_prof = c_data.get("profit")
        profit = float(c_prof) if c_prof is not None else 0.0

        ora_dt = now_it()
        ora_str = ora_dt.strftime("%d/%m %H:%M:%S")
        sign_p = "+" if profit >= 0 else ""
        dec = CONFIG_STRUMENTI.get(nome_strumento, {}).get("decimali", 2)
        px_str = f" @ {close_lvl:.{dec}f}" if close_lvl > 0 else ""
        ruolo_clean = re.sub(r"<[^>]+>", "", ruolo_label).strip() if ruolo_label else "Manuale"

        # 1. Riconciliazione Memoria Locale (OneShot, Trend, Range)
        is_deal_os = False
        try:
            from oneshot_deals_manager import is_deal_oneshot, rimuovi_deal_oneshot
            if is_deal_oneshot(conto, deal_id):
                is_deal_os = True
        except Exception:
            pass

        if is_deal_os:
            try:
                from macchinetta_oneshot import OneShotEngine, carica_oneshot_state, salva_oneshot_state
                st_os = carica_oneshot_state(conto)
                eng_os = OneShotEngine(st_os)
                pos_os_map = st_os.get("positions") or {}
                matched_ep = next(
                    (ep_k for ep_k, pv in pos_os_map.items() if str((pv or {}).get("deal_id") or (pv or {}).get("position_id") or "").strip() == str(deal_id).strip()),
                    None,
                )
                if matched_ep:
                    pos_os = pos_os_map[matched_ep]
                    mkt_os = eng_os._market_map(include_disabled=True).get(matched_ep)
                    if mkt_os:
                        evs_os = []
                        exit_px_os = close_lvl if close_lvl > 0 else float(pos_os.get("entry_fill", 0.0) or 0.0)
                        eng_os._close_position(
                            mkt_os,
                            pos_os,
                            int(time.time() * 1000),
                            exit_px_os,
                            "manual",
                            evs_os,
                            pnl_eur_override=(profit if c_prof is not None else None),
                        )
                        if c_prof is None and st_os.get("closed"):
                            profit = float(st_os["closed"][-1].get("pnl_eur", 0.0) or 0.0)
                            sign_p = "+" if profit >= 0 else ""
                        salva_oneshot_state(conto, st_os, bump_ui_seq=True)
                rimuovi_deal_oneshot(conto, matched_ep, deal_id, f"chiusura_manuale {nome_strumento}")
            except Exception:
                pass
        else:
            memoria_t = carica_memoria_trend(conto)
            memoria = carica_memoria(conto)
            
            is_deal_t = False
            try:
                from trend_deals_manager import is_deal_trend
                is_deal_t = is_deal_trend(conto, deal_id)
            except Exception:
                pass
            if not is_deal_t and nome_strumento in memoria_t:
                pos_c_chk = memoria_t[nome_strumento].get("posizioni_core", [])
                pos_i_chk = memoria_t[nome_strumento].get("posizioni_incr", [])
                if any(str(p.get("ticket")) == str(deal_id) for p in (pos_c_chk + pos_i_chk)):
                    is_deal_t = True

            if is_deal_t and nome_strumento in memoria_t:
                dati_inst = memoria_t[nome_strumento]
                storico = dati_inst.get("storico_wip_trend", [])
                pos_core = dati_inst.get("posizioni_core", [])
                pos_incr = dati_inst.get("posizioni_incr", [])

                is_incr = any(str(p.get("ticket")) == str(deal_id) for p in pos_incr)
                is_core = any(str(p.get("ticket")) == str(deal_id) for p in pos_core)

                if is_incr:
                    dati_inst["posizioni_incr"] = [p for p in pos_incr if str(p.get("ticket")) != str(deal_id)]
                    msg_wip = f"[{ora_str}] 🛑 STOP MANUALE {ruolo_clean} ({sz_str}c){px_str} [PnL: {sign_p}{profit:.0f} €]"
                    storico.append(msg_wip)
                    dati_inst["storico_wip_trend"] = storico[-30:]
                elif is_core:
                    dati_inst["posizioni_core"] = []
                    dati_inst["trailing_sl_core"] = None
                    if not dati_inst.get("posizioni_incr"):
                        dati_inst["stato"] = "FLAT"
                        dati_inst["attivo"] = False
                        dati_inst["direzione"] = ""
                        msg_wip = f"[{ora_str}] 🛑 STOP MANUALE {ruolo_clean} ({sz_str}c){px_str} [PnL: {sign_p}{profit:.0f} €] ➡️ FLAT"
                    else:
                        msg_wip = f"[{ora_str}] 🛑 STOP MANUALE {ruolo_clean} ({sz_str}c){px_str} [PnL: {sign_p}{profit:.0f} €]"
                    storico.append(msg_wip)
                    dati_inst["storico_wip_trend"] = storico[-30:]
                else:
                    core_sz = float(dati_inst.get("size", 1))
                    if abs(sz_num - core_sz) < 0.001 and pos_core:
                        dati_inst["posizioni_core"] = []
                        if not dati_inst.get("posizioni_incr"):
                            dati_inst["stato"] = "FLAT"
                            dati_inst["attivo"] = False
                            dati_inst["direzione"] = ""
                            msg_wip = f"[{ora_str}] 🛑 STOP MANUALE Core ({sz_str}c){px_str} [PnL: {sign_p}{profit:.0f} €] ➡️ FLAT"
                        else:
                            msg_wip = f"[{ora_str}] 🛑 STOP MANUALE Core ({sz_str}c){px_str} [PnL: {sign_p}{profit:.0f} €]"
                    else:
                        if pos_incr:
                            dati_inst["posizioni_incr"] = pos_incr[1:]
                        msg_wip = f"[{ora_str}] 🛑 STOP MANUALE {ruolo_clean} ({sz_str}c){px_str} [PnL: {sign_p}{profit:.0f} €]"
                    storico.append(msg_wip)
                    dati_inst["storico_wip_trend"] = storico[-30:]
                salva_memoria_trend(conto, memoria_t)
            elif nome_strumento in memoria:
                dati_inst = memoria[nome_strumento]
                storico = dati_inst.get("storico_wip", [])
                msg_wip = f"[{ora_str}] 🛑 STOP MANUALE {ruolo_clean} ({sz_str}c){px_str} [Parziale: {sign_p}{profit:.0f} €]"
                storico.append(msg_wip)
                dati_inst["storico_wip"] = storico[-30:]
                if "SAT" in ruolo_clean.upper() or "OVER" in ruolo_clean.upper():
                    dati_inst["sat_attivo"] = False
                    dati_inst.pop("sat_deal_id", None)
                salva_memoria(conto, memoria)


        # 3. Scrittura su storico_operazioni.csv
        path_csv = os.path.join(conto, FILE_STORICO)
        try:
            file_esiste = os.path.exists(path_csv)
            with open(path_csv, "a", encoding="utf-8") as fc:
                if not file_esiste:
                    fc.write("Data,Strumento,Fase,Profitto_EUR,DealID\n")
                fc.write(f"{ora_dt.strftime('%Y-%m-%d %H:%M:%S')},{nome_strumento},Chiusura Manuale ({ruolo_clean}),{profit:.2f},{deal_id}\n")
        except Exception:
            pass

        # 4. Scrittura Console Live Log
        try:
            scrivi_console_log(f"[{nome_strumento}] 🛑 CHIUSURA MANUALE: {ruolo_clean} ({sz_str}c){px_str} [PnL: {sign_p}{profit:.2f} €]", conto=conto)
        except Exception:
            pass

        # 5. Notifica Push NTFY
        try:
            env_p = os.path.join(conto, ".env")
            if not os.path.exists(env_p): env_p = ".env"
            cfg_env = dotenv_values(env_p)
            topic = cfg_env.get("NTFY_TOPIC")
            if topic:
                body_notif = f"[{nome_strumento}] {ruolo_clean} ({sz_str}c){px_str} [PnL: {sign_p}{profit:.2f} €]"
                try:
                    from Sistema.notifiche_manager import invia_notifica as invia_notifica_centralizzata
                    invia_notifica_centralizzata(
                        topic=topic,
                        titolo=f"🛑 CHIUSURA MANUALE: {nome_strumento}",
                        messaggio=body_notif,
                        tags="octagonal_sign",
                        prioritario=True,
                        prefisso_conto=conto
                    )
                except Exception:
                    t_str = ora_dt.strftime("%H:%M:%S")
                    headers_ntfy = {
                        "Title": f"[{conto}] 🛑 CHIUSURA MANUALE: {nome_strumento}".encode('utf-8'),
                        "Tags": "octagonal_sign"
                    }
                    requests.post(f"https://ntfy.sh/{topic}", data=f"[{t_str}] {body_notif}".encode('utf-8'), headers=headers_ntfy, timeout=5)
        except Exception:
            pass

        return True, f"Posizione {deal_id} ({ruolo_clean}) chiusa con successo! PnL: {sign_p}{profit:.2f} €", profit

    except Exception as e:
        return False, f"Eccezione durante la chiusura: {e}", None

def carica_radar_trend_dash(conto=None):
    """Carica i dati freschi da radar_trend.json come Unica Fonte di Verità per KJ e TK."""
    candidates = []
    if conto:
        candidates.append(os.path.join(conto, "radar_trend.json"))
        candidates.append(os.path.join("..", conto, "radar_trend.json"))
    for c_alt in ["FIORDOK_DEMO", "DANY_DEMO", "BONGIOLO_DEMO", "FIORDOK_REALE", "DANY_REALE", "BONGIOLO_REALE", "."]:
        candidates.append(os.path.join(c_alt, "radar_trend.json"))
        candidates.append(os.path.join("..", c_alt, "radar_trend.json"))
        
    for p in candidates:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    rad = d.get("radar_trend", {})
                    ts = d.get("radar_trend_ts")
                    if rad:
                        return rad, ts
            except Exception:
                pass
    return {}, None

HULL_TREND_FILE = "hull_trend.json"

def carica_hull_trend_dash(conto=None):
    """Carica i dati di Hull Moving Average 377 (H1) da hull_trend.json."""
    candidates = []
    if conto:
        candidates.append(os.path.join(conto, HULL_TREND_FILE))
        candidates.append(os.path.join("..", conto, HULL_TREND_FILE))
        candidates.append(os.path.join("/data", conto, HULL_TREND_FILE))
    for c_alt in ["FIORDOK_DEMO", "DANY_DEMO", "BONGIOLO_DEMO", "FIORDOK_REALE", "DANY_REALE", "BONGIOLO_REALE", "Logs_e_Cache", "."]:
        candidates.append(os.path.join(c_alt, HULL_TREND_FILE))
        candidates.append(os.path.join("..", c_alt, HULL_TREND_FILE))
        candidates.append(os.path.join("/data", c_alt, HULL_TREND_FILE))
    candidates.append(os.path.join("/data", HULL_TREND_FILE))
    candidates.append(HULL_TREND_FILE)
    for p in candidates:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    if isinstance(d, dict) and d:
                        return d
            except Exception:
                pass
    return {}

CACHE_ULTIMI_KJ_FILE = "cache_ultimi_rilevamenti_kj.json"


def carica_cache_ultimi_kj(conto=None):
    candidates = []
    if conto:
        candidates.append(os.path.join(conto, CACHE_ULTIMI_KJ_FILE))
        candidates.append(os.path.join("..", conto, CACHE_ULTIMI_KJ_FILE))
    for c_alt in ["FIORDOK_DEMO", "DANY_DEMO", "BONGIOLO_DEMO", "FIORDOK_REALE", "DANY_REALE", "BONGIOLO_REALE", "."]:
        candidates.append(os.path.join(c_alt, CACHE_ULTIMI_KJ_FILE))
        candidates.append(os.path.join("..", c_alt, CACHE_ULTIMI_KJ_FILE))
    for p in candidates:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    if isinstance(d, dict) and d:
                        return d
            except Exception:
                pass
    return {}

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

def salva_cache_ultimi_kj(conto, cache):
    target = os.path.join(conto, CACHE_ULTIMI_KJ_FILE) if conto else CACHE_ULTIMI_KJ_FILE
    try:
        tmp = f"{target}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
        os.replace(tmp, target)
    except Exception:
        pass

@st.dialog("Configurazione Avvio Sincrono Multiconto", width="large")

def dialog_sync_start(conto_partenza, nome_strumento):
    conti_disponibili = get_accounts()
    if len(conti_disponibili) < 2:
        st.error("⚠️ Sono necessari almeno due conti (Demo o Reali) per utilizzare l'Avvio Sincrono Multiconto.")
        return
        
    st.markdown(f"### ⚖️ Avvio Sincrono per {nome_strumento}")
    st.write("Seleziona i conti su cui avviare le due gambe dell'operazione (una LONG e una SHORT).")
    
    mem_partenza = carica_memoria(conto_partenza)
    dati_partenza = mem_partenza.get(nome_strumento, {})
    
    def_tp, def_opp, def_dts = calcola_default_range_da_atr_dash(conto_partenza, nome_strumento)
    
    tp_val = dati_partenza.get("tp")
    if tp_val is None or tp_val < 80:
        tp_val = def_tp
    opp_val = dati_partenza.get("opp")
    if opp_val is None:
        opp_val = def_opp
    dts_val = dati_partenza.get("dts")
    if dts_val is None:
        dts_val = def_dts
    size_val = dati_partenza.get("size", 4)
    
    st.info(f"**Parametri di base (dal conto attuale):** TP = {tp_val} | OPP = {opp_val} | DTS = {dts_val} | Size = {size_val}")
    
    idx_long = conti_disponibili.index(conto_partenza) if conto_partenza in conti_disponibili else 0
    idx_short = (idx_long + 1) % len(conti_disponibili) if len(conti_disponibili) > 1 else 0
    
    col1, col2 = st.columns(2)
    with col1:
        conto_l = st.selectbox("🟢 Conto Lato LONG", conti_disponibili, index=idx_long, key=f"sync_l_{nome_strumento}")
    with col2:
        conto_s = st.selectbox("🔴 Conto Lato SHORT", conti_disponibili, index=idx_short, key=f"sync_s_{nome_strumento}")
        
    if conto_l == conto_s:
        st.error("⚠️ Devi selezionare due conti differenti per l'Avvio Sincrono!")
        if st.button("❌ ANNULLA", key=f"sync_annulla_err_{nome_strumento}"):
            st.session_state[f"sync_open_{nome_strumento}"] = False
            st.rerun()
        return
        
    # Controllo Congruità Parametri
    mem_l = carica_memoria(conto_l).get(nome_strumento, {})
    mem_s = carica_memoria(conto_s).get(nome_strumento, {})
    
    if mem_l.get("attivo", False) or mem_s.get("attivo", False):
        msg_l = f"- **{conto_l}** risulta già ATTIVO.\n" if mem_l.get("attivo", False) else ""
        msg_s = f"- **{conto_s}** risulta già ATTIVO.\n" if mem_s.get("attivo", False) else ""
        st.error(f"⚠️ **ATTENZIONE: Strumento già occupato!**\n\nPrima di avviare il Sincrono devi spegnere e chiudere {nome_strumento} sui conti selezionati per sistemare il portafoglio:\n{msg_l}{msg_s}")
        if st.button("❌ ANNULLA", key=f"sync_annulla_occ_{nome_strumento}"):
            st.session_state[f"sync_open_{nome_strumento}"] = False
            st.rerun()
        return
    
    p_l = (mem_l.get("tp", def_tp), mem_l.get("opp", def_opp), mem_l.get("dts", def_dts), mem_l.get("size", 4))
    p_s = (mem_s.get("tp", def_tp), mem_s.get("opp", def_opp), mem_s.get("dts", def_dts), mem_s.get("size", 4))
    
    if p_l != p_s:
        st.warning(f"⚠️ **Attenzione: i parametri salvati sui due conti non coincidono.**\n\n- **{conto_l} (LONG):** TP={p_l[0]}, OPP={p_l[1]}, DTS={p_l[2]}, Size={p_l[3]}\n- **{conto_s} (SHORT):** TP={p_s[0]}, OPP={p_s[1]}, DTS={p_s[2]}, Size={p_s[3]}\n\nAssicurati di salvarli identici nella Dashboard di entrambi i conti prima di avviare il Sincrono per mantenere un hedging perfetto.")
        if st.button("❌ ANNULLA", key=f"sync_annulla_warn_{nome_strumento}"):
            st.session_state[f"sync_open_{nome_strumento}"] = False
            st.rerun()
        return
        
    if is_rollover_active():
        st.error("🛑 Avvio disabilitato fino alle 00:15.")
        if st.button("❌ ANNULLA", key=f"sync_annulla_roll_{nome_strumento}"):
            st.session_state[f"sync_open_{nome_strumento}"] = False
            st.rerun()
        return
    elif is_weekend_active():
        st.error("🛑 Avvio disabilitato durante il Weekend (mercati chiusi).")
        if st.button("❌ ANNULLA", key=f"sync_annulla_wkd_{nome_strumento}"):
            st.session_state[f"sync_open_{nome_strumento}"] = False
            st.rerun()
        return

    ruolo_d = st.session_state.get("ruolo", "VIEWER")
    is_op_d = (ruolo_d in ["MANAGER", "REGISTA", "OWNER", "GUEST"])

    c_btn1, c_btn2 = st.columns(2)
    with c_btn1:
        if st.button("⚡ CONFERMA AVVIO SINCRONO", type="primary", use_container_width=True, key=f"sync_conf_{nome_strumento}", disabled=(not is_op_d), help="Disabilitato: profilo Viewer non operativo" if not is_op_d else None):
            if not is_op_d:
                st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                st.rerun()
            full_mem_l = carica_memoria(conto_l)
            full_mem_s = carica_memoria(conto_s)
            
            full_mem_l[nome_strumento] = {"attivo": True, "direzione": "LONG", "tp": p_l[0], "opp": p_l[1], "dts": p_l[2], "size": p_l[3], "stato": "IN_ATTESA", "storico_wip": [], "errore_avvio": False, "errore_ripristino": False, "comando_manuale": False, "msg_manuale": ""}
            salva_memoria(conto_l, full_mem_l)
            
            full_mem_s[nome_strumento] = {"attivo": True, "direzione": "SHORT", "tp": p_s[0], "opp": p_s[1], "dts": p_s[2], "size": p_s[3], "stato": "IN_ATTESA", "storico_wip": [], "errore_avvio": False, "errore_ripristino": False, "comando_manuale": False, "msg_manuale": ""}
            salva_memoria(conto_s, full_mem_s)
            
            st.session_state[f"sync_open_{nome_strumento}"] = False
            st.rerun()
    with c_btn2:
        if st.button("❌ ANNULLA", use_container_width=True, key=f"sync_annulla_{nome_strumento}"):
            st.session_state[f"sync_open_{nome_strumento}"] = False
            st.rerun()


@st.dialog("Configurazione Avvio Multiconto (Trend + Range)", width="large")
def dialog_sync_start_trend(conto_partenza, nome_strumento):
    conti_disponibili = get_accounts()
    if len(conti_disponibili) < 2:
        st.error("⚠️ Sono necessari almeno due conti (Demo o Reali) per utilizzare l'Avvio Multiconto.")
        return
        
    st.markdown(f"### ⚖️ Avvio Multiconto Trend-Range per {nome_strumento}")
    st.write("Avvia contemporaneamente una gamba in **TREND** su un conto e una gamba di copertura in **RANGE** nella direzione opposta su un secondo conto.")
    st.info("ℹ️ **Regola Timeframe:** L'Avvio Multiconto Trend è consentito esclusivamente su **H1 (1 Ora)** e **H4 (4 Ore)**.")
    
    idx_trend = conti_disponibili.index(conto_partenza) if conto_partenza in conti_disponibili else 0
    idx_range = (idx_trend + 1) % len(conti_disponibili) if len(conti_disponibili) > 1 else 0
    
    col_c1, col_c2 = st.columns(2)
    with col_c1:
        conto_t = st.selectbox("📈 Conto TREND", conti_disponibili, index=idx_trend, key=f"synct_ct_{nome_strumento}")
        dir_trend = st.radio("Direzione Trend", ["LONG", "SHORT"], horizontal=True, key=f"synct_dir_{nome_strumento}")
        
        tf_options = {"HOUR": "H1 (1 Ora)", "HOUR_4": "H4 (4 Ore)"}
        mem_t_curr = carica_memoria_trend(conto_t).get(nome_strumento, {})
        tf_curr = mem_t_curr.get("timeframe", "HOUR")
        if tf_curr not in tf_options:
            tf_curr = "HOUR"
        tf_keys = list(tf_options.keys())
        idx_tf = tf_keys.index(tf_curr) if tf_curr in tf_keys else 0
        tf_scelto = st.selectbox("Timeframe Trend (Solo H1 o H4)", tf_keys, index=idx_tf, format_func=lambda x: tf_options[x], key=f"synct_tf_{nome_strumento}")
        
    with col_c2:
        conto_r = st.selectbox("🔄 Conto RANGE (Opposto)", conti_disponibili, index=idx_range, key=f"synct_cr_{nome_strumento}")
        dir_range = "SHORT" if dir_trend == "LONG" else "LONG"
        dir_color = "#FA8072" if dir_range == "SHORT" else "#00E676"
        st.markdown(f"<div style='margin-top: 15px; margin-bottom: 25px;'><b>Direzione Range automatica:</b> <span style='color: {dir_color}; font-weight: bold; font-size: 1.15rem;'>{dir_range}</span></div>", unsafe_allow_html=True)
        
    # Info parametri di entrambi i conti
    mem_t = carica_memoria_trend(conto_t).get(nome_strumento, {})
    mem_r = carica_memoria(conto_r).get(nome_strumento, {})
    
    if mem_t.get("attivo", False) or mem_r.get("attivo", False):
        msg_t = f"- **{conto_t} (Trend)** risulta già ATTIVO.\n" if mem_t.get("attivo", False) else ""
        msg_r = f"- **{conto_r} (Range)** risulta già ATTIVO.\n" if mem_r.get("attivo", False) else ""
        st.error(f"⚠️ **ATTENZIONE: Strumento già occupato!**\n\nPrima di avviare l'Avvio Trend-Range devi spegnere o attendere la chiusura di {nome_strumento} per le strategie già attive:\n{msg_t}{msg_r}")
        if st.button("❌ ANNULLA", key=f"synct_annulla_occ_{nome_strumento}"):
            st.session_state[f"sync_trend_open_{nome_strumento}"] = False
            st.rerun()
        return
    
    sz_t = mem_t.get("size", 4)
    szm_t = mem_t.get("size_max", 10)
    sc_t = mem_t.get("scala", 2)
    
    def_tp, def_opp, def_dts = calcola_default_range_da_atr_dash(conto_r, nome_strumento)
    tp_r = mem_r.get("tp")
    if tp_r is None or tp_r < 80:
        tp_r = def_tp
    opp_r = mem_r.get("opp")
    if opp_r is None:
        opp_r = def_opp
    dts_r = mem_r.get("dts")
    if dts_r is None:
        dts_r = def_dts
    sz_r = mem_r.get("size", 4)
    
    # Controllo di coerenza Kijun per la gamba Trend
    tf_map_d = {"HOUR": "H1", "HOUR_4": "H4", "DAY": "D1"}
    tf_badge_d = tf_map_d.get(tf_scelto, "H1")
    
    rad_d, _ = carica_radar_trend_dash(conto_t)
    kj_dialog = None
    if rad_d and nome_strumento in rad_d:
        kj_dialog = rad_d[nome_strumento].get("timeframes", {}).get(tf_badge_d, {}).get("kj")
        
    st_t = leggi_stato_sistema(conto_t)
    px_live_dialog = st_t.get("prezzi_live", {}).get(nome_strumento)
    dec_d = CONFIG_STRUMENTI.get(nome_strumento, {}).get("decimali", 2)
    
    if kj_dialog is None:
        c_loc_d = carica_candele_locali_dash(conto_t, nome_strumento, tf_scelto, px_live=px_live_dialog)
        kj_dialog = calcola_kj55_da_candele_dash(c_loc_d, periods=55)
    
    blocco_multiconto = False
    msg_blocco_multi = ""
    if is_rollover_active():
        blocco_multiconto = True
        msg_ora_r = "21:58 - 00:15" if now_it().weekday() == 6 else "22:45 - 00:15"
        msg_blocco_multi = f"🛑 **Blocco Pausa Rollover ({msg_ora_r}):** Impossibile avviare il Multiconto durante la pausa Rollover per tutela allargamento spread. Riprova alle 00:15."
    elif is_weekend_active():
        blocco_multiconto = True
        msg_blocco_multi = "🛑 **Blocco Weekend:** Impossibile avviare il Multiconto durante il Weekend (mercati chiusi)."
    elif kj_dialog is not None and px_live_dialog is not None and isinstance(px_live_dialog, (int, float)):
        if dir_trend == "SHORT" and px_live_dialog > kj_dialog:
            blocco_multiconto = True
            msg_blocco_multi = f"🛑 **Blocco Kijun ({tf_options[tf_scelto]}):** Impossibile avviare la gamba Trend in **SHORT** perché il Prezzo Live ({px_live_dialog:.{dec_d}f}) si trova sopra la Kijun ({kj_dialog:.{dec_d}f})."
        elif dir_trend == "LONG" and px_live_dialog < kj_dialog:
            blocco_multiconto = True
            msg_blocco_multi = f"🛑 **Blocco Kijun ({tf_options[tf_scelto]}):** Impossibile avviare la gamba Trend in **LONG** perché il Prezzo Live ({px_live_dialog:.{dec_d}f}) si trova sotto la Kijun ({kj_dialog:.{dec_d}f})."
            
    if blocco_multiconto:
        st.error(msg_blocco_multi)
    
    st.markdown("---")
    col_info_t, col_info_r = st.columns(2)
    with col_info_t:
        inc_t_lbl = "ATTIVI" if mem_t.get("incrementi_attivi", True) else "DISATTIVI"
        st.markdown(f"**🎯 Parametri Trend ({conto_t}):**\n- TF: **{tf_options[tf_scelto]}**\n- Entry Size: **{sz_t}** | Max Size: **{szm_t}**\n- Scala: **{sc_t}** | Incrementi: **{inc_t_lbl}**")
    with col_info_r:
        st.markdown(f"**🛡️ Parametri Range ({conto_r}):**\n- Direzione: **{dir_range}**\n- TP: **{tp_r}** | OPP: **{opp_r}**\n- DTS: **{dts_r}** | Size: **{sz_r}**")
        
    ruolo_dt = st.session_state.get("ruolo", "VIEWER")
    is_op_dt = (ruolo_dt in ["MANAGER", "REGISTA", "OWNER", "GUEST"])
    dis_btn_multi = blocco_multiconto or (not is_op_dt)
    help_btn_multi = "Disabilitato: profilo Viewer non operativo" if not is_op_dt else None

    c_btn1, c_btn2 = st.columns(2)
    with c_btn1:
        if st.button("⚡ CONFERMA AVVIO MULTICONTO", type="primary", use_container_width=True, key=f"synct_conf_{nome_strumento}", disabled=dis_btn_multi, help=help_btn_multi):
            if not is_op_dt:
                st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                st.rerun()
            if blocco_multiconto:
                st.rerun()
            full_mem_t = carica_memoria_trend(conto_t)
            full_mem_r = carica_memoria(conto_r)
            
            full_mem_t[nome_strumento] = {
                **mem_t,
                "attivo": True,
                "comando_reset": False,
                "direzione": dir_trend,
                "stato": "FLAT",
                "tipo_strategia": "TREND",
                "timeframe": tf_scelto,
                "needs_manual_start": True,
                "msg_manuale": "",
                "storico_wip_trend": [],
                "posizioni_core": [],
                "posizioni_incr": [],
                "trailing_sl_core": None,
                "trailing_sl_incr": None,
                "core_ref_line": "KJ",
                "core_ref_value": None,
                "signal_candle_active": False,
                "signal_stop_price": None,
                "signal_candle_tk_active": False,
                "signal_stop_price_tk": None,
                "core_candles_elapsed": 0
            }
            salva_memoria_trend(conto_t, full_mem_t)
            
            full_mem_r[nome_strumento] = {
                **mem_r,
                "attivo": True,
                "direzione": dir_range,
                "tp": tp_r,
                "opp": opp_r,
                "dts": dts_r,
                "size": sz_r,
                "stato": "IN_ATTESA",
                "tipo_strategia": "RANGE",
                "storico_wip": [],
                "errore_avvio": False,
                "errore_ripristino": False,
                "comando_manuale": False,
                "msg_manuale": ""
            }
            salva_memoria(conto_r, full_mem_r)
            
            st.session_state[f"sync_trend_open_{nome_strumento}"] = False
            st.rerun()
    with c_btn2:
        if st.button("❌ ANNULLA", use_container_width=True, key=f"synct_annulla_{nome_strumento}"):
            st.session_state[f"sync_trend_open_{nome_strumento}"] = False
            st.rerun()


@st.dialog("Modifica SL/TP su IG", width="large")
def dialog_sync(conto_selezionato, nome_strumento):
    st.markdown(f"### ⚙️ {nome_strumento} | Gestione Posizioni IG")
    epic = CONFIG_STRUMENTI.get(nome_strumento, {}).get("epic")
    h1 = get_ig_headers(conto_selezionato)
    
    if not h1 or not epic:
        st.error("Connessione API IG non disponibile o strumento non trovato. Avvia il Motore per generare il token.")
        return

    dec = CONFIG_STRUMENTI[nome_strumento]["decimali"]
    mult = CONFIG_STRUMENTI[nome_strumento]["moltiplicatore"]
    step_val = float(f"1e-{dec}")
    
    base_url = "https://api.ig.com/gateway/deal" if "_REALE" in conto_selezionato.upper() else "https://demo-api.ig.com/gateway/deal"

    pos_list = []
    r_pos = requests.get(f"{base_url}/positions", headers=h1)
    
    if r_pos.status_code == 200:
        for p in r_pos.json().get('positions', []):
            if p['market']['epic'] == epic:
                pos = p['position']
                lim_pos = pos.get('limitLevel')
                stop_pos = pos.get('stopLevel')
                
                if lim_pos is None and pos.get('limitDistance') is not None:
                    dist = float(pos['limitDistance'])
                    entry = float(pos.get('level', 0))
                    lim_pos = entry + (dist * mult) if pos['direction'] == 'BUY' else entry - (dist * mult)
                
                if stop_pos is None and pos.get('stopDistance') is not None:
                    dist = float(pos['stopDistance'])
                    entry = float(pos.get('level', 0))
                    stop_pos = entry - (dist * mult) if pos['direction'] == 'BUY' else entry + (dist * mult)
                
                if lim_pos is not None or stop_pos is not None:
                    p['_calc_limit'] = lim_pos
                    p['_calc_stop'] = stop_pos
                    pos_list.append(p)
                    
    if not pos_list:
        st.info("🟢 Nessuna posizione attiva con SL/TP associato è attualmente presente su IG per questo strumento.")
        return
    
    st.markdown("#### 🟢 Posizioni Attive")
    for p in pos_list:
        pos = p['position']
        deal_id = pos['dealId']
        dir_pos = pos['direction']
        size_pos = pos['size']
        lvl_pos = pos.get('level', 0)
        lim_pos = p.get('_calc_limit')
        stop_pos = p.get('_calc_stop')
        
        ruolo_pos = st.session_state.get("ruolo", "VIEWER")
        is_op_pos = (ruolo_pos in ["MANAGER", "REGISTA", "OWNER", "GUEST"])
        
        with st.container(border=True):
            st.markdown(f"**Posizione {dir_pos}** &nbsp;&nbsp;|&nbsp;&nbsp; Size: `{size_pos}` &nbsp;&nbsp;|&nbsp;&nbsp; Entry: `{lvl_pos}`")
            c1, c2, c3 = st.columns([2, 2, 1])
            with c1:
                new_tp = st.number_input("Take Profit", value=float(lim_pos) if lim_pos else 0.0, format=f"%.{dec}f", step=step_val, key=f"{conto_selezionato}_pos_tp_{deal_id}", disabled=(not is_op_pos))
            with c2:
                new_sl = st.number_input("Stop Loss", value=float(stop_pos) if stop_pos else 0.0, format=f"%.{dec}f", step=step_val, key=f"{conto_selezionato}_pos_sl_{deal_id}", disabled=(not is_op_pos))
            with c3:
                st.write("")
                if st.button("💾 Invia a IG", key=f"{conto_selezionato}_btn_pos_{deal_id}", width="stretch", disabled=(not is_op_pos), help="Disabilitato: profilo Viewer non operativo" if not is_op_pos else None):
                    if not is_op_pos:
                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                        st.rerun()
                    payload = {}
                    if new_tp > 0:
                        payload["limitLevel"] = formatta_numero(new_tp, dec)
                    if new_sl > 0:
                        payload["stopLevel"] = formatta_numero(new_sl, dec)
                    
                    r_upd = requests.put(f"{base_url}/positions/otc/{deal_id}", headers=h1, json=payload)
                    if r_upd.status_code == 200:
                        st.success("Modificato!")
                        time.sleep(1)
                        st.rerun()
                    else:
                        st.error(f"Rifiutato da IG: {r_upd.text}")

st.markdown("""
    <style>
        div[data-testid="stButton"] > button[kind="secondary"] { min-height: 42px !important; height: 42px !important; white-space: nowrap !important; }
        div[data-testid="stButton"] > button[kind="primary"] { background-color: #198754 !important; border-color: #198754 !important; color: white !important; min-height: 32px !important; height: 32px !important; padding: 0px 5px !important; font-size: 0.95rem !important; font-weight: 600 !important; margin: 0px !important; }
        div[data-testid="stButton"] > button[kind="primary"]:hover { background-color: #146c43 !important; border-color: #146c43 !important; }
        .sintesi-testo { display: flex; align-items: center; height: 32px; margin: 0px !important; padding: 0px !important; font-size: 0.95rem; }
        .sintesi-testo p { margin: 0px !important; }
        /* Bottoni Selezione Conto Sidebar */
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button {
            display: flex !important;
            flex-direction: column !important;
            justify-content: center !important;
            align-items: stretch !important;
            padding: 6px 10px !important;
            border-radius: 8px !important;
            min-height: 56px !important;
            height: auto !important;
            margin-bottom: 6px !important;
            white-space: normal !important;
            width: 100% !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stButton"] div[data-testid="stMarkdownContainer"] {
            width: 100% !important;
            display: flex !important;
            flex-direction: column !important;
            gap: 2px !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p {
            display: flex !important;
            justify-content: flex-start !important;
            align-items: center !important;
            width: 100% !important;
            margin: 0 !important;
            line-height: 1.25 !important;
            white-space: nowrap !important;
            gap: 4px !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:first-child {
            font-size: 0.74rem !important;
            font-weight: 700 !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(2),
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(3) {
            font-size: 0.68rem !important;
            font-weight: 500 !important;
            color: #bbb !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:first-child > span:last-child,
        section[data-testid="stSidebar"] div[data-testid="stButton"] span[style*="color: rgb(255, 171, 0)"],
        section[data-testid="stSidebar"] div[data-testid="stButton"] span[style*="color:rgb(255, 171, 0)"],
        section[data-testid="stSidebar"] div[data-testid="stButton"] span[style*="orange"] {
            color: #FFD700 !important;
            font-weight: 700 !important;
            margin-left: auto !important;
            text-align: right !important;
            white-space: nowrap !important;
            flex-shrink: 0 !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(2) > span:last-child,
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(3) > span:last-child {
            margin-left: auto !important;
            text-align: right !important;
            white-space: nowrap !important;
            font-weight: 700 !important;
            font-size: 0.68rem !important;
            flex-shrink: 0 !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(2) span[style*="color: rgb(255, 43, 43)"],
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(2) span[style*="red"],
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(3) span[style*="color: rgb(255, 43, 43)"],
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(3) span[style*="red"] {
            color: #ef4444 !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(2) span[style*="color: rgb(33, 195, 84)"],
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(2) span[style*="color: rgb(9, 171, 59)"],
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(2) span[style*="green"] {
            color: #22c55e !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(3) > span:first-of-type,
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(3) span[style*="color: rgb(33, 195, 84)"],
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(3) span[style*="color:rgb(33, 195, 84)"],
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(3) span[style*="color: rgb(9, 171, 59)"],
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(3) span[style*="color:rgb(9, 171, 59)"],
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(3) span[style*="green"] {
            color: #00E676 !important;
            font-weight: normal !important;
            margin-left: 0 !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(2) span[style*="gray"],
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button p:nth-child(3) span[style*="gray"] {
            color: #94a3b8 !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stButton"] > button[kind="primary"] {
            box-shadow: 0 2px 8px rgba(25, 135, 84, 0.4) !important;
        }
        @media (min-width: 769px) {
            section[data-testid="stSidebar"] { min-width: 250px !important; max-width: 250px !important; }
        }
        button[data-testid="stNumberInputStepUp"], button[data-testid="stNumberInputStepDown"] { display: flex !important; }
        div[data-testid="stNumberInputContainer"] { padding-left: 0.2rem !important; padding-right: 0.2rem !important; }

        /* Checkbox Auto-Restart e Incrementi (Trend) verde erba (#00E676) quando spuntate */
        div[data-testid="stCheckbox"] label[data-baseweb="checkbox"]:has(input[aria-label="Incrementi"]:checked) > span:first-of-type,
        div[data-testid="stCheckbox"] label[data-baseweb="checkbox"]:has(input[aria-label="Auto-Restart"]:checked) > span:first-of-type {
            background-color: #00E676 !important;
            border-color: #00E676 !important;
            background-image: url("data:image/svg+xml,%3Csvg width='17' height='13' viewBox='0 0 17 13' fill='none' xmlns='http://www.w3.org/2000/svg'%3E%3Cpath d='M6.50002 12.6L0.400024 6.60002L2.60002 4.40002L6.50002 8.40002L13.9 0.900024L16.1 3.10002L6.50002 12.6Z' fill='%230b1220'/%3E%3C/svg%3E") !important;
        }
        div[data-testid="stCheckbox"] label[data-baseweb="checkbox"]:has(input[aria-label="Incrementi"]:checked:focus-visible) > span:first-of-type,
        div[data-testid="stCheckbox"] label[data-baseweb="checkbox"]:has(input[aria-label="Auto-Restart"]:checked:focus-visible) > span:first-of-type {
            box-shadow: 0 0 0 0.2rem rgba(0, 230, 118, 0.4) !important;
        }
        
        /* Contenitore per Scrolling Orizzontale Fluido (Tabelle e Pannelli) */
        .table-responsive {
            width: 100% !important;
            overflow-x: auto !important;
            -webkit-overflow-scrolling: touch !important;
            margin-bottom: 20px !important;
            display: block !important;
        }

        /* CSS per Tabelle Portafoglio IG */
        .ig-table { width: 90%; max-width: 1400px; margin: 0 auto; border-collapse: collapse; font-family: -apple-system, BlinkMacSystemFont, sans-serif; font-size: 0.77rem; color: #d1d4dc; margin-bottom: 20px; }
        .ig-table th { text-align: center; color: white; padding: 10px 8px; border-bottom: 1px solid rgba(255,255,255,0.1); font-weight: 600; font-size: 0.68rem; text-transform: uppercase; }
        .ig-table th:first-child { text-align: left; padding-left: 15px; color: #888; }
        
        /* Master Row in Grassetto e sottolineato */
        .ig-row { border-bottom: 1px solid rgba(255,255,255,0.05); font-weight: normal; }
        .ig-master-row td { text-decoration: underline; text-underline-offset: 3px; }
        .ig-master-row span.ig-dot, .ig-master-row span.entry-date, .entry-date { text-decoration: none !important; display: inline-block !important; }
        
        .ig-row:hover { background-color: rgba(255,255,255,0.02); }
        .ig-row td { padding: 10px 8px; text-align: center; }
        .col-mercato { text-align: left !important; padding-left: 15px !important; }
        
        /* Sub Row NON in Grassetto e con P/L colorato preservato */
        .ig-subrow { background-color: rgba(0,0,0,0.2); font-weight: normal !important; }
        .ig-subrow td { color: #aaa; font-size: 0.72rem; border-bottom: none; padding: 6px 8px; font-weight: normal !important; text-decoration: none !important; }
        .ig-subrow td.pnl-pos { color: #3b82f6 !important; font-weight: bold !important; }
        .ig-subrow td.pnl-neg { color: #ef4444 !important; font-weight: bold !important; }

        .size-buy { color: #3b82f6; }
        .size-sell { color: #ef4444; }
        .size-trend { color: #FF8C00 !important; }
        .ig-row .size-buy, .ig-row .size-sell, .ig-row .size-trend { font-weight: normal; text-align: center !important; }
        
        /* Modifica per far ereditare correttamente il colore della size nei subrows */
        .ig-subrow td.size-buy { color: #3b82f6 !important; font-weight: normal !important; }
        .ig-subrow td.size-sell { color: #ef4444 !important; font-weight: normal !important; }
        .ig-subrow td.size-trend { color: #FF8C00 !important; font-weight: normal !important; }

        .pnl-pos { color: #3b82f6; font-weight: bold; }
        .pnl-neg { color: #ef4444; font-weight: bold; }
        
        .ig-multiplo { font-style: italic; color: #888; font-weight: normal; text-decoration: none !important; }
        .ig-dot { height: 8px; width: 8px; background-color: #09ab3b; border-radius: 50%; display: inline-block; margin-right: 8px; }
        
        /* CSS per Tabelle Statistiche Aggiuntive */
        .stat-table { width: 100%; margin: 0 auto; border-collapse: collapse; font-family: -apple-system, BlinkMacSystemFont, sans-serif; font-size: 0.95rem; color: #d1d4dc; margin-bottom: 30px; }
        .stat-table th { text-align: center; color: white; padding: 8px 10px; border-bottom: 2px solid rgba(255,255,255,0.2); font-weight: bold; font-size: 0.85rem; text-transform: uppercase; background-color: rgba(255,255,255,0.02); }
        .stat-table td { text-align: center; padding: 8px 10px; border-bottom: 1px solid rgba(255,255,255,0.05); }
        .stat-table tr:hover { background-color: rgba(255,255,255,0.04); }
        .text-green { color: #4ade80 !important; }
        .text-red { color: #f87171 !important; }
        .text-bold { font-weight: bold !important; }

        /* ========================================================= */
        /* --- REGOLE RESPONSIVE PER TABLET (fino a 1024px) --- */
        /* ========================================================= */
        @media (max-width: 1024px) {
            .ig-table { width: 100% !important; font-size: 0.74rem !important; }
            .ig-table th, .ig-table td { padding: 7px 5px !important; }
            .stat-table { font-size: 0.85rem !important; }
            .stat-table th, .stat-table td { padding: 7px 5px !important; }
            section[data-testid="stSidebar"] { min-width: 200px !important; max-width: 250px !important; }
        }

        /* ========================================================= */
        /* --- REGOLE RESPONSIVE PER SMARTPHONE (fino a 768px) --- */
        /* ========================================================= */
        @media (max-width: 768px) {
            /* Container generale e margini */
            .main .block-container {
                padding-top: 1.5rem !important;
                padding-left: 0.5rem !important;
                padding-right: 0.5rem !important;
                padding-bottom: 2rem !important;
                max-width: 100% !important;
            }

            /* Tipografia mobile friendly */
            h1 { font-size: 1.4rem !important; text-align: center !important; margin-bottom: 0.5rem !important; }
            h2 { font-size: 1.2rem !important; }
            h3 { font-size: 1.05rem !important; }
            h4 { font-size: 0.95rem !important; }
            
            div[data-testid="stMetricValue"] { font-size: 1.15rem !important; }
            div[data-testid="stMetricLabel"] { font-size: 0.75rem !important; }

            /* Tabelle Touch Friendly con scorrimento */
            .ig-table {
                min-width: 580px !important;
                width: 100% !important;
                font-size: 0.68rem !important;
                margin-bottom: 10px !important;
            }
            .ig-table th, .ig-table td {
                padding: 5px 3px !important;
                font-size: 0.65rem !important;
            }
            .stat-table {
                min-width: 520px !important;
                width: 100% !important;
                font-size: 0.75rem !important;
                margin-bottom: 15px !important;
            }
            .stat-table th, .stat-table td {
                padding: 5px 3px !important;
                font-size: 0.72rem !important;
            }

            /* Bottoni a misura di tocco */
            div[data-testid="stButton"] > button {
                padding: 4px 6px !important;
                font-size: 0.82rem !important;
                min-height: 38px !important;
            }
            div[data-testid="stButton"] > button[kind="primary"] {
                min-height: 34px !important;
                height: auto !important;
                font-size: 0.82rem !important;
                padding: 4px 8px !important;
            }
            /* Bottoni Selezione Conto Sidebar */
            section[data-testid="stSidebar"] div[data-testid="stButton"] > button {
                padding: 4px 6px !important;
                font-size: 0.72rem !important;
                min-height: 52px !important;
                height: auto !important;
            }
            section[data-testid="stSidebar"] div[data-testid="stButton"] > button p {
                font-size: 0.72rem !important;
            }

            /* Barra dei Tab a scorrimento orizzontale */
            div[data-baseweb="tab-list"] {
                display: flex !important;
                overflow-x: auto !important;
                white-space: nowrap !important;
                -webkit-overflow-scrolling: touch !important;
                scrollbar-width: thin !important;
                padding-bottom: 4px !important;
            }
            div[data-baseweb="tab"] {
                flex-shrink: 0 !important;
                padding: 8px 12px !important;
                font-size: 0.85rem !important;
            }

            /* Sidebar mobile fluida */
            section[data-testid="stSidebar"] {
                min-width: 250px !important;
                max-width: 85vw !important;
            }

            /* Righe Sintesi */
            .sintesi-testo {
                font-size: 0.82rem !important;
                height: auto !important;
            }

            /* Modal/Dialogo WIP */
            div[data-testid="stModal"] > div {
                width: 95vw !important;
                max-width: 95vw !important;
                padding: 10px !important;
            }
        }

        /* ANTI-FLICKER GLOBALE: Elimina il lampeggio/dissolvenza di Streamlit durante i refresh dei frammenti */
        div[data-testid="stFragment"],
        div[data-testid="stFragment"] > div,
        div[data-stale="true"],
        div[data-stale="true"] * {
            opacity: 1 !important;
            filter: none !important;
            transition: none !important;
            animation: none !important;
        }
        /* Nasconde il widget rotante di caricamento in alto a destra */
        div[data-testid="stStatusWidget"] {
            display: none !important;
            visibility: hidden !important;
        }
    </style>
""", unsafe_allow_html=True)

def leggi_stato_sistema(conto_selezionato):
    path = os.path.join(conto_selezionato, STATO_SISTEMA)
    if os.path.exists(path):
        try:
            with open(path, "r") as f: return json.load(f)
        except: pass
    return {"saldo": "0.00", "disponibile": "0.00", "margine": "0.00", "drawdown": "0.00", "messaggio": "In attesa...", "durata_sessione": "0h 00m", "ultimo_aggiornamento": "--", "prezzi_live": {}, "distanze_minime": {}}

def carica_memoria(conto_selezionato):
    path = os.path.join(conto_selezionato, FILE_MEMORIA)
    if os.path.exists(path):
        try:
            with open(path, "r") as f: return json.load(f)
        except: return {}
    return {}

def salva_memoria(conto_selezionato, dati):
    path = os.path.join(conto_selezionato, FILE_MEMORIA)
    tmp_path = f"{path}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(dati, f, indent=4)
        os.replace(tmp_path, path)
    except Exception:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(dati, f, indent=4)

def carica_memoria_trend(conto_selezionato):
    path = os.path.join(conto_selezionato, FILE_MEMORIA_TREND)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f: return json.load(f)
        except: pass
    # Auto-migrazione se memoria_trend.json non esiste ancora
    path_old = os.path.join(conto_selezionato, FILE_MEMORIA)
    trend_mem = {}
    if os.path.exists(path_old):
        try:
            with open(path_old, "r", encoding="utf-8") as f:
                d_old = json.load(f)
            for k, v in d_old.items():
                if v.get("tipo_strategia") == "TREND":
                    trend_mem[k] = v
        except Exception:
            pass
    if trend_mem:
        salva_memoria_trend(conto_selezionato, trend_mem)
    return trend_mem

def salva_memoria_trend(conto_selezionato, dati):
    path = os.path.join(conto_selezionato, FILE_MEMORIA_TREND)
    tmp_path = f"{path}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(dati, f, indent=4)
        os.replace(tmp_path, path)
    except Exception:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(dati, f, indent=4)

def carica_preferenze(conto_selezionato):
    path = os.path.join(conto_selezionato, "preferenze_ui.json")
    if os.path.exists(path):
        try:
            with open(path, "r") as f: return json.load(f)
        except: return {}
    return {}

def salva_preferenze(conto_selezionato, prefs):
    path = os.path.join(conto_selezionato, "preferenze_ui.json")
    tmp_path = f"{path}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(prefs, f, indent=4)
        os.replace(tmp_path, path)
    except Exception:
        pass

def carica_ultimo_utente():
    path = "ultimo_utente.json"
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f).get("ultimo_utente", "Fiordok")
        except Exception:
            return "Fiordok"
    return "Fiordok"

def salva_ultimo_utente(username):
    try:
        with open("ultimo_utente.json", "w", encoding="utf-8") as f:
            json.dump({"ultimo_utente": username}, f)
    except Exception:
        pass

def calcola_kj55_da_candele_dash(candele_list, periods=55):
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
    if not valid or len(valid) < periods:
        return None
    highest = max(v[0] for v in valid)
    lowest = min(v[1] for v in valid)
    return (highest + lowest) / 2.0

def is_valid_candele_dash(data, tf=None):
    if not data or len(data) < 2:
        return False
    try:
        highs = [float(c.get('highPrice', {}).get('bid', c.get('high', 0))) for c in data if c.get('highPrice', {}).get('bid') or c.get('high')]
        lows = [float(c.get('lowPrice', {}).get('bid', c.get('low', 0))) for c in data if c.get('lowPrice', {}).get('bid') or c.get('low')]
        if not highs or not lows:
            return False
        if (max(highs) - min(lows)) <= 1e-6:
            return False
            
        tf_mins = {'MINUTE_5': 5, 'MINUTE_15': 15, 'HOUR': 60, 'HOUR_4': 240, 'DAY': 1440}
        if tf and tf in tf_mins:
            expected_min = tf_mins[tf]
            times = []
            for c in data[:10]:
                st_str = c.get('snapshotTime')
                if st_str:
                    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M:00", "%Y-%m-%d %H:%M:%S"):
                        try:
                            times.append(datetime.strptime(st_str, fmt))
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
                            t_a = datetime.strptime(st_a[:19], "%Y/%m/%d %H:%M:%S")
                            t_b = datetime.strptime(st_b[:19], "%Y/%m/%d %H:%M:%S")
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
                    delta_m = round((times[1] - times[0]).total_seconds() / 60.0)
                    if expected_min <= 15 and delta_m >= 30:
                        return False
                    if expected_min == 60 and (delta_m < 30 or delta_m > 3600):
                        return False
                    if expected_min >= 1440 and delta_m < 720:
                        return False
        return True
    except Exception:
        return False

def aggrega_candele_dash(candele_src, tf_src, tf_dest):
    tf_mins = {'MINUTE_5': 5, 'MINUTE_15': 15, 'HOUR': 60, 'HOUR_4': 240, 'DAY': 1440}
    m_src = tf_mins.get(tf_src, 5)
    m_dest = tf_mins.get(tf_dest, 60)
    if m_dest <= m_src:
        return []
    groups = {}
    for c in candele_src:
        st_str = c.get("snapshotTime")
        if not st_str:
            continue
        dt = None
        for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M:00", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = datetime.strptime(st_str, fmt)
                break
            except Exception:
                pass
        if not dt:
            continue
        offset = 60 if m_dest in (60, 240, 1440) else 0
        min_tot = dt.hour * 60 + dt.minute
        boundary_min = ((min_tot - offset) // m_dest) * m_dest + offset
        base_dt = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        target_dt = base_dt + timedelta(minutes=boundary_min)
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

def is_session_break_active_dash(nome, dt=None):
    """
    Ritorna True se lo strumento si trova nella pausa tecnica giornaliera a mercato chiuso (23:00 - 00:00 italiana, Lunedì-Giovedì).
    Applicabile a Spot Gold (COMEX).
    """
    if nome not in ("Spot Gold",):
        return False
    ora = dt if dt else now_it()
    if ora.weekday() in (0, 1, 2, 3) and ora.hour == 23:
        return True
    return False

def allinea_candele_live_dash(candele_locali, nome, tf, px_live):
    if not candele_locali or not px_live or not isinstance(px_live, (int, float)):
        return candele_locali
    now_t = now_it()
    ora_dt = now_t.time()
    wd = now_t.weekday()
    if (wd == 4 and ora_dt >= time(23, 0)) or wd == 5 or (wd == 6 and ora_dt < time(21, 45)):
        return candele_locali
    if is_session_break_active_dash(nome, now_t):
        return candele_locali
        
    tf_mins = {'MINUTE_5': 5, 'MINUTE_15': 15, 'HOUR': 60, 'HOUR_4': 240, 'DAY': 1440}
    min_tf = tf_mins.get(tf, 5)
    offset = 60 if min_tf in (60, 240, 1440) else 0
    min_tot = now_t.hour * 60 + now_t.minute
    boundary_min = ((min_tot - offset) // min_tf) * min_tf + offset
    base_dt = now_t.replace(hour=0, minute=0, second=0, microsecond=0)
    target_dt = base_dt + timedelta(minutes=boundary_min)
    
    try:
        last_t_str = candele_locali[-1].get("snapshotTime")
        last_dt = datetime.strptime(last_t_str, "%Y/%m/%d %H:%M:%S").replace(tzinfo=TZ_ITALIA)
    except Exception:
        return candele_locali

    if last_dt >= target_dt:
        return candele_locali
        
    snap_synth = target_dt.strftime("%Y/%m/%d %H:%M:00")
    last_c = candele_locali[-1]
    try:
        prev_close = (float(last_c.get('closePrice',{}).get('bid', px_live)) + float(last_c.get('closePrice',{}).get('ask', px_live))) / 2
    except Exception:
        prev_close = px_live
        
    synth_candle = {
        "snapshotTime": snap_synth,
        "openPrice": {"bid": prev_close, "ask": prev_close, "lastTraded": None},
        "highPrice": {"bid": max(prev_close, px_live), "ask": max(prev_close, px_live), "lastTraded": None},
        "lowPrice": {"bid": min(prev_close, px_live), "ask": min(prev_close, px_live), "lastTraded": None},
        "closePrice": {"bid": px_live, "ask": px_live, "lastTraded": None}
    }
    candele_locali.append(synth_candle)
    return candele_locali[-100:]

def carica_candele_locali_dash(conto, nome, tf, px_live=None):
    clean = nome.replace("/", "_").replace(" ", "_")
    fname = f"candele_{clean}_{tf}.json"
    candidates = [
        os.path.join(conto, fname) if conto else fname,
        fname,
        os.path.join("..", conto, fname) if conto else fname
    ]
    for altro in ["DANY_DEMO", "FIORDOK_DEMO", "BONGIOLO_DEMO"]:
        candidates.append(os.path.join(altro, fname))
        candidates.append(os.path.join("..", altro, fname))
        
    for p in candidates:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    if len(d) >= 55 and is_valid_candele_dash(d, tf):
                        if tf == "HOUR" and nome in ("Spot Gold",):
                            d = [c for c in d if " 23:00:00" not in c.get("snapshotTime", "")]
                        d = [
                            c for c in d
                            if not ("/01/01 " in str(c.get("snapshotTime", "")) or "/12/25 " in str(c.get("snapshotTime", "")))
                        ]
                        if px_live and isinstance(px_live, (int, float)):
                            return allinea_candele_live_dash(d, nome, tf, px_live)
                        return d
            except Exception:
                pass
                

    tf_order = ["MINUTE_5", "MINUTE_15", "HOUR", "HOUR_4", "DAY"]
    tf_mins = {'MINUTE_5': 5, 'MINUTE_15': 15, 'HOUR': 60, 'HOUR_4': 240, 'DAY': 1440}
    for tf_try in tf_order:
        if tf_try == tf or tf_mins.get(tf_try, 0) >= tf_mins.get(tf, 0):
            continue
        fname_alt = f"candele_{clean}_{tf_try}.json"
        for altro in ["DANY_DEMO", "FIORDOK_DEMO", "BONGIOLO_DEMO", "."]:
            p_alt = os.path.join(altro, fname_alt) if altro != "." else fname_alt
            if os.path.exists(p_alt):
                try:
                    with open(p_alt, "r", encoding="utf-8") as f:
                        d = json.load(f)
                        if is_valid_candele_dash(d, tf_try):
                            c_agg = aggrega_candele_dash(d, tf_try, tf)
                            if is_valid_candele_dash(c_agg, tf):
                                if px_live and isinstance(px_live, (int, float)):
                                    return allinea_candele_live_dash(c_agg, nome, tf, px_live)
                                return c_agg
                except Exception:
                    pass
                    
    if px_live and isinstance(px_live, (int, float)):
        return [{"highPrice": {"bid": px_live, "ask": px_live}, "lowPrice": {"bid": px_live, "ask": px_live}}]
    return []

def calcola_atr_da_candele_dash(candele_list, periods=21):
    """Calcola l'ATR a 21 periodi (formula Wilder). Restituisce il valore in delta prezzo."""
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

def calcola_hma377_da_candele_dash(candele_list, mult=0.0001):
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


def calcola_default_range_da_atr_dash(conto, nome):
    """Calcola TP, OPP, DTS consigliati per il Range usando ATR(21) Daily (D1) con step 20 e min 80."""
    try:
        candele_d1 = carica_candele_locali_dash(conto, nome, "DAY")
        atr_d1 = calcola_atr_da_candele_dash(candele_d1, periods=21)
        if atr_d1 is not None:
            mult = CONFIG_STRUMENTI.get(nome, {}).get("moltiplicatore", 0.0001)
            pips_d1 = atr_d1 / mult
            tp_suggerito = max(80, int(round(pips_d1 / 20.0) * 20))
        else:
            tp_suggerito = 100 if nome in ["Spot Gold", "US 500 Cash"] else 80
    except Exception:
        tp_suggerito = 100 if nome in ["Spot Gold", "US 500 Cash"] else 80
        
    opp_suggerito = max(1, int(round(tp_suggerito / 4.0)))
    dts_suggerito = max(1, int(round(tp_suggerito / 8.0)))
    return tp_suggerito, opp_suggerito, dts_suggerito

def raccogli_stato_radar_trend(conto_selezionato=None, includi_pnl=True):
    """
    Raccoglie lo stato completo del Radar Trend Multi-Timeframe (H1, H4, D1)
    come fonte unica condivisa tra schermata Radar e widget live in Sidebar.
    Restituisce (ts_aggiornamento, gruppi_risultati, possibili_entrate).
    """
    radar_data = {}
    ts_aggiornamento = None
    prezzi_live = {}

    accs = get_accounts()
    if conto_selezionato:
        accs = [c for c in accs if c != conto_selezionato] + [conto_selezionato]
    cache_kj_master = carica_cache_ultimi_kj(conto_selezionato)

    for c_dir in accs:
        r_file = os.path.join(c_dir, "radar_trend.json")
        if os.path.exists(r_file):
            try:
                with open(r_file, "r", encoding="utf-8") as f_rf:
                    rf_d = json.load(f_rf)
                    d_r = rf_d.get("radar_trend", {})
                    ts_r = rf_d.get("radar_trend_ts")
                    if d_r:
                        radar_data.update(d_r)
                        if not ts_aggiornamento or (ts_r and ts_r > ts_aggiornamento):
                            ts_aggiornamento = ts_r
            except Exception:
                pass
        st_file = os.path.join(c_dir, STATO_SISTEMA)
        if os.path.exists(st_file):
            try:
                with open(st_file, "r", encoding="utf-8") as f_st:
                    st_d = json.load(f_st)
                    pl = st_d.get("prezzi_live", {})
                    if pl:
                        prezzi_live.update(pl)
            except Exception:
                pass

    if not ts_aggiornamento:
        ts_aggiornamento = now_it().strftime("%d/%m/%Y %H:%M:%S")

    gruppi_tabelle = [
        ("💱 Cross Forex", ["AUD/NZD", "CAD/JPY", "CHF/JPY", "EUR/JPY", "GBP/JPY", "GBP/USD", "USD/CAD", "USD/CHF", "USD/JPY"], "#38bdf8"),
        ("🪙 Commodities & Indici (Spot Gold, US 500)", ["Spot Gold", "US 500 Cash"], "#f59e0b")
    ]
    tf_map_code = {"H1": "HOUR", "H4": "HOUR_4", "D1": "DAY"}
    check_dirs = [conto_selezionato] + [d for d in accs if d != conto_selezionato] if conto_selezionato else accs

    def _map_tf_lbl(tf_raw):
        tf_s = str(tf_raw or "HOUR")
        return "M5" if "MINUTE_5" in tf_s else ("H1" if "HOUR" in tf_s and "HOUR_4" not in tf_s else ("H4" if "HOUR_4" in tf_s else "D1"))

    gruppi_risultati = []
    possibili_entrate = []

    for titolo_gruppo, lista_strumenti, col_titolo_gruppo in gruppi_tabelle:
        righe_gruppo = []
        for s_nome in lista_strumenti:
            cfg_s = CONFIG_STRUMENTI.get(s_nome, {})
            dec = cfg_s.get("decimali", 2)
            mult = cfg_s.get("moltiplicatore", 0.0001)
            px = prezzi_live.get(s_nome)
            tf_dict = radar_data.get(s_nome, {}).get("timeframes", {})

            valore_punto = cfg_s.get("valore_punto", 1)
            valuta = cfg_s.get("valuta", "USD")
            c_rate = get_eur_rate(valuta, prezzi_live) if includi_pnl else 1.0

            def _calc_pnl_posizioni(pos_list, default_dir):
                tot_pts = 0.0
                tot_eur = 0.0
                has_p = False
                if includi_pnl and px and isinstance(px, (int, float)):
                    for p_item in (pos_list or []):
                        e_px = p_item.get("entry")
                        sz = p_item.get("size", 1)
                        d_pos = p_item.get("direction", default_dir)
                        if e_px and isinstance(e_px, (int, float)) and e_px > 0:
                            has_p = True
                            diff = (px - e_px) if d_pos == "LONG" else (e_px - px)
                            pts = diff / mult
                            tot_pts += pts * sz
                            tot_eur += pts * sz * valore_punto * c_rate
                return has_p, tot_pts, tot_eur

            trades_tf = {}
            ombra_tf = {}
            for c_dir in check_dirs:
                if not c_dir:
                    continue
                conto_short = c_dir.replace("_DEMO", "").replace("_REALE", "")
                try:
                    mem_c = carica_memoria_trend(c_dir)
                    mem_s = mem_c.get(s_nome, {})
                    if mem_s.get("attivo", False) and mem_s.get("stato") in ("LONG", "SHORT"):
                        tf_lbl = _map_tf_lbl(mem_s.get("timeframe", "HOUR"))
                        if tf_lbl not in trades_tf:
                            pos_all = list(mem_s.get("posizioni_core", [])) + list(mem_s.get("posizioni_incr", []))
                            has_pos, tot_pnl_pts, tot_pnl_eur = _calc_pnl_posizioni(pos_all, mem_s.get("stato"))
                            trades_tf[tf_lbl] = {
                                "stato": mem_s.get("stato"),
                                "conto": conto_short,
                                "is_profit": (tot_pnl_eur >= 0) if has_pos else True,
                                "pnl_pts": tot_pnl_pts,
                                "pnl_eur": tot_pnl_eur
                            }
                except Exception:
                    pass
                try:
                    om_file = os.path.join(c_dir, "ombra_trend.json")
                    if os.path.exists(om_file):
                        with open(om_file, "r", encoding="utf-8") as f_om:
                            om_attive = (json.load(f_om) or {}).get("attive", {})
                        for camp_om in om_attive.values():
                            if camp_om.get("nome") != s_nome:
                                continue
                            dir_om = str(camp_om.get("direzione") or camp_om.get("stato") or "").upper()
                            if dir_om not in ("LONG", "SHORT"):
                                continue
                            tf_lbl_om = _map_tf_lbl(camp_om.get("timeframe", "HOUR"))
                            if tf_lbl_om not in ombra_tf:
                                pos_core_om = camp_om.get("posizioni_core") or (
                                    [{"entry": camp_om.get("entry_price"), "size": camp_om.get("size", 1), "direction": dir_om}]
                                    if camp_om.get("entry_price") else []
                                )
                                pos_all_om = list(pos_core_om) + list(camp_om.get("posizioni_incr", []))
                                has_pos_om, tot_pts_om, tot_eur_om = _calc_pnl_posizioni(pos_all_om, dir_om)
                                ombra_tf[tf_lbl_om] = {
                                    "stato": dir_om,
                                    "conto": conto_short,
                                    "is_profit": (tot_eur_om >= 0) if has_pos_om else True,
                                    "pnl_pts": tot_pts_om,
                                    "pnl_eur": tot_eur_om
                                }
                except Exception:
                    pass

            celle = {}
            for lbl_key in ("H1", "H4", "D1"):
                try:
                    t_data = tf_dict.get(lbl_key, {})
                    kj_v = t_data.get("kj")
                    dist_p = t_data.get("dist_pips")
                    vicino = t_data.get("vicino", False)

                    # Fonte primaria certificata: candela chiusa da cache_ultimi_rilevamenti_kj (stessa di KJ55-TK21)
                    riga_cache = cache_kj_master.get(s_nome, {}).get(lbl_key)
                    kj_c, _, _ = estrai_valori_kj_tk_riga(riga_cache)
                    if kj_c is not None:
                        kj_v = kj_c
                        if px and isinstance(px, (int, float)):
                            dist_p = round(abs(px - kj_v) / mult)
                            vicino = (dist_p < 20)
                    elif kj_v is None and px and isinstance(px, (int, float)):
                        tf_code = tf_map_code.get(lbl_key, "HOUR")
                        candele_c = carica_candele_locali_dash(conto_selezionato or "FIORDOK_DEMO", s_nome, tf_code)
                        kj_c = calcola_kj55_da_candele_dash(candele_c, 55)
                        if kj_c is not None:
                            kj_v = kj_c
                            dist_p = round(abs(px - kj_v) / mult)
                            vicino = (dist_p < 20)

                    if lbl_key in trades_tf:
                        celle[lbl_key] = {"kind": "TREND", "info": trades_tf[lbl_key], "kj_v": kj_v}
                    elif lbl_key in ombra_tf:
                        celle[lbl_key] = {"kind": "OMBRA", "info": ombra_tf[lbl_key], "kj_v": kj_v}
                    elif kj_v is None or dist_p is None:
                        celle[lbl_key] = {"kind": "VUOTO"}
                    else:
                        is_vicino = bool(vicino)
                        celle[lbl_key] = {"kind": "RADAR", "kj_v": kj_v, "dist_p": dist_p, "vicino": is_vicino}
                        if is_vicino:
                            possibili_entrate.append({"nome": s_nome, "tf": lbl_key})
                except Exception:
                    celle[lbl_key] = {"kind": "VUOTO"}

            righe_gruppo.append({"nome": s_nome, "dec": dec, "px": px, "celle": celle})
        gruppi_risultati.append((titolo_gruppo, col_titolo_gruppo, righe_gruppo))

    return ts_aggiornamento, gruppi_risultati, possibili_entrate


def renderizza_schermata_radar(conto_selezionato=None):
    try:
        ts_aggiornamento, gruppi_risultati, _ = raccogli_stato_radar_trend(conto_selezionato, includi_pnl=True)

        col_radar_info, col_radar_btn = st.columns([5.2, 1.0])
        with col_radar_info:
            st.html(f"""
            <h2 style='color: #FFD700; margin-top: -15px; margin-bottom: 2px; font-size: 1.35rem; font-weight: bold;'>📡 Radar Trend Multi-Timeframe (KJ55)</h2>
            <div style='color: #aaa; font-size: 0.78rem; margin-top: -2px; margin-bottom: 8px;'>Scanner di prossimità a <b>0 chiamate API</b> su Kijun 55 periodi (H1, H4, D1). Ultimo aggiornamento: <b style='color: #FFD700; font-size: 0.90rem; margin-left: 3px;'>{ts_aggiornamento}</b></div>
            <div style='display: flex; gap: 14px; flex-wrap: wrap; margin-bottom: 10px; font-size: 0.76rem;'>
                <div style='display: flex; align-items: center; gap: 5px;'><span style='display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #22c55e;'></span> <b>Zona Segnalata (&lt; 20 pip)</b>: Possibile ingresso</div>
                <div style='display: flex; align-items: center; gap: 5px;'><span style='display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #64748b;'></span> <b>Distanza (&ge; 20 punti)</b>: Monitoraggio continuo</div>
                <div style='display: flex; align-items: center; gap: 5px;'><span style='display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #3b82f6;'></span> <b>In Trend</b>: Posizione già a mercato</div>
                <div style='display: flex; align-items: center; gap: 5px;'><span style='display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: #cbd5e1;'></span> <b>Ombra</b>: Posizione in gestione Ombra</div>
            </div>
            """)
        with col_radar_btn:
            st.markdown("""
            <style>
            div.st-key-btn_radar_nav_trend button {
                background: linear-gradient(135deg, #1e3a8a 0%, #2563eb 100%) !important;
                color: #ffffff !important;
                border: 1px solid #60a5fa !important;
                font-weight: bold !important;
                font-size: 0.85rem !important;
                border-radius: 6px !important;
                padding: 4px 10px !important;
                box-shadow: 0 2px 10px rgba(37, 99, 235, 0.35) !important;
                transition: all 0.2s ease-in-out !important;
            }
            div.st-key-btn_radar_nav_trend button:hover {
                background: linear-gradient(135deg, #2563eb 0%, #3b82f6 100%) !important;
                border-color: #93c5fd !important;
                box-shadow: 0 4px 16px rgba(59, 130, 246, 0.6) !important;
                transform: translateY(-1px);
            }
            </style>
            """, unsafe_allow_html=True)
            if st.button("📈 TREND", key="btn_radar_nav_trend", use_container_width=True):
                st.session_state.vista_sidebar = "CONTO"
                st.session_state.target_tab = "Trend"
                st.rerun()

        html_output = ""
        for g_idx, (titolo_gruppo, col_titolo_gruppo, righe_gruppo) in enumerate(gruppi_risultati):
            margin_top = "0px" if g_idx == 0 else "14px"
            html_table = f"""
            <div style='margin-top: {margin_top}; margin-bottom: 5px; font-size: 0.78rem; font-weight: 700; color: {col_titolo_gruppo}; text-transform: uppercase; letter-spacing: 0.04em; display: flex; align-items: center; gap: 6px;'>
                {titolo_gruppo}
            </div>
            <table style='width: 100%; border-collapse: collapse; background: #0f172a; border-radius: 6px; overflow: hidden; font-family: -apple-system, BlinkMacSystemFont, sans-serif; font-size: 0.75rem; table-layout: fixed;'>
                <colgroup>
                    <col style='width: 25%;'>
                    <col style='width: 15%;'>
                    <col style='width: 20%;'>
                    <col style='width: 20%;'>
                    <col style='width: 20%;'>
                </colgroup>
                <thead>
                    <tr style='background: #1e293b; color: #cbd5e1; text-align: center; border-bottom: 2px solid #334155;'>
                        <th style='padding: 5px 8px; text-align: center; font-size: 0.73rem; text-transform: uppercase;'>Strumento</th>
                        <th style='padding: 5px 8px; font-size: 0.73rem; text-transform: uppercase;'>Live</th>
                        <th style='padding: 5px 8px; font-size: 0.73rem; text-transform: uppercase;'>H1</th>
                        <th style='padding: 5px 8px; font-size: 0.73rem; text-transform: uppercase;'>H4</th>
                        <th style='padding: 5px 8px; font-size: 0.73rem; text-transform: uppercase;'>D1</th>
                    </tr>
                </thead>
                <tbody>
            """

            for idx, riga in enumerate(righe_gruppo):
                s_nome = riga["nome"]
                dec = riga["dec"]
                px = riga["px"]
                celle = riga["celle"]
                px_str = f"<b>{px:.{dec}f}</b>" if (px and isinstance(px, (int, float))) else "<span style='color:#64748b;'>-</span>"

                def format_radar_cell(lbl_key):
                    cella = celle.get(lbl_key, {"kind": "VUOTO"})
                    kind = cella.get("kind")

                    def _render_active_cell(badge_lbl, t_info, kj_v, bg_css, border_col, title_col, tip_prefix=""):
                        st_val = t_info["stato"]
                        ct_val = t_info["conto"]
                        is_profit = t_info.get("is_profit", True)
                        pnl_pts = t_info.get("pnl_pts", 0.0)
                        pnl_eur = t_info.get("pnl_eur", 0.0)
                        col_dir_tr = "#4ade80" if is_profit else "#f87171"
                        icon_dir = "🟢" if is_profit else "🔴"

                        if abs(pnl_eur) < 10 and abs(pnl_eur) >= 0.05:
                            pnl_fmt = f"+{pnl_eur:.1f}" if pnl_eur > 0 else f"{pnl_eur:.1f}"
                        else:
                            pnl_fmt = f"+{pnl_eur:.0f}" if pnl_eur > 0 else (f"{pnl_eur:.0f}" if pnl_eur < 0 else "0")
                        pnl_str = f"{pnl_fmt} €"

                        pnl_pts_sign = f"+{pnl_pts:.0f}" if pnl_pts > 0 else f"{pnl_pts:.0f}"
                        title_tip = f"{tip_prefix}Conto: {ct_val} ({st_val}) | PnL: {pnl_str} ({pnl_pts_sign} pt)".replace("'", "&#39;")
                        kj_line = f"<span style='font-size:0.60rem; color:#FFFF00; font-weight:500;'>KJ: {kj_v:.{dec}f}</span>" if (kj_v is not None) else "<span style='font-size:0.60rem; color:#64748b;'>-</span>"
                        return f"<div style='background: {bg_css}; border: 2px solid {border_col}; border-radius: 4px; padding: 2px 4px; text-align: center; line-height: 1.15;' title='{title_tip}'><b style='color: {title_col}; font-size: 0.70rem;'>{badge_lbl}</b><br><span style='white-space: nowrap;'><span style='font-size:0.66rem; color:{col_dir_tr}; font-weight:bold;'>{icon_dir} {st_val}</span> <span style='font-size:0.60rem; color:{col_dir_tr}; font-weight:600;'>({pnl_str})</span></span><br>{kj_line}</div>"

                    if kind == "TREND":
                        return _render_active_cell("IN TREND", cella["info"], cella.get("kj_v"), "rgba(59, 130, 246, 0.2)", "#3b82f6", "#60a5fa")
                    if kind == "OMBRA":
                        return _render_active_cell("OMBRA", cella["info"], cella.get("kj_v"), "rgba(203, 213, 225, 0.16)", "#cbd5e1", "#e2e8f0", tip_prefix="Ombra | ")
                    if kind != "RADAR":
                        return "<div style='color: #64748b; text-align: center; font-size: 0.75rem;'>-</div>"

                    kj_formatted = f"{cella['kj_v']:.{dec}f}"
                    dist_int = int(round(cella["dist_p"]))
                    dir_label = "Possibile Entrata"
                    col_gold = "#fbbf24"
                    if cella.get("vicino"):
                        return f"<div style='background: rgba(251, 191, 36, 0.2); border: 1px solid #f59e0b; border-radius: 4px; padding: 2px 4px; text-align: center; line-height: 1.15;'><b style='color: {col_gold}; font-size: 0.64rem;'>⚡ {dist_int} punti</b><br><span style='font-size:0.64rem; color:{col_gold}; font-weight:bold;'>{dir_label}</span><br><span style='font-size:0.60rem; color:#FFFF00; font-weight:500;'>KJ: {kj_formatted}</span></div>"
                    return f"<div style='text-align: center; color: #94a3b8; line-height: 1.15;'><span style='font-weight: bold; font-size: 0.64rem;'>{dist_int} punti</span><br><span style='font-size:0.64rem; color:{col_gold};'>{dir_label}</span><br><span style='font-size:0.60rem; color:#FFFF00; font-weight:500;'>KJ: {kj_formatted}</span></div>"

                c_h1 = format_radar_cell("H1")
                c_h4 = format_radar_cell("H4")
                c_d1 = format_radar_cell("D1")

                bg_row = "#1e293b" if idx % 2 == 1 else "#0f172a"
                html_table += f"""
                <tr style='background: {bg_row}; border-bottom: 1px solid rgba(255,255,255,0.05);'>
                    <td style='padding: 3px 8px; font-weight: bold; font-size: 0.76rem;'>{formatta_mercato_con_bandiere(s_nome)}</td>
                    <td style='padding: 3px 6px; text-align: center; color: #00E676; font-size: 0.76rem;'>{px_str}</td>
                    <td style='padding: 2px 4px;'>{c_h1}</td>
                    <td style='padding: 2px 4px;'>{c_h4}</td>
                    <td style='padding: 2px 4px;'>{c_d1}</td>
                </tr>
                """

            html_table += "</tbody></table>"
            html_output += html_table

        st.html(html_output)
    except Exception as err:
        st.error(f"⚠️ Errore rendering Radar Trend: {err}")

if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
    st.session_state.ruolo = "VIEWER"
    st.session_state.conti_autorizzati = []
    st.session_state.tutti_i_conti = False

if not st.session_state.logged_in:
    if st.session_state.get("must_change_password"):
        st.title("🔐 Cambio Password Obbligatorio")
        st.warning("È il tuo primo accesso o la password è stata resettata. Inserisci una nuova password per continuare.")
        with st.form("change_pwd_form"):
            new_pw = st.text_input("Nuova Password", type="password")
            new_pw2 = st.text_input("Conferma Password", type="password")
            if st.form_submit_button("Salva e Accedi"):
                if new_pw and new_pw == new_pw2 and new_pw != "init":
                    auth_manager.modifica_password(st.session_state.temp_user, new_pw)
                    st.session_state.must_change_password = False
                    st.session_state.logged_in = True
                    st.session_state.user = st.session_state.temp_user
                    salva_ultimo_utente(st.session_state.user)
                    res = auth_manager.verifica_login(st.session_state.user, new_pw)
                    st.session_state.ruolo = res.get("ruolo", "VIEWER")
                    st.session_state.conti_autorizzati = res.get("conti_autorizzati", [])
                    st.session_state.tutti_i_conti = res.get("tutti_i_conti", False)
                    st.session_state.nascondi_fiordok_reale = bool(res.get("nascondi_fiordok_reale", False))
                    st.rerun()
                elif new_pw == "init":
                    st.error("La nuova password non può essere 'init'.")
                else:
                    st.error("Le password non coincidono o sono vuote.")
    else:
        st.title("🔐 Fiordok Trading")
        ultimo_acc = carica_ultimo_utente()
        lista_utenti = list(auth_manager.get_tutti_utenti().keys())
        with st.form("login_form"):
            if lista_utenti:
                idx_default = lista_utenti.index(ultimo_acc) if ultimo_acc in lista_utenti else 0
                user = st.selectbox("Account", options=lista_utenti, index=idx_default)
            else:
                user = st.text_input("Account", value=ultimo_acc, autocomplete="username")
            
            # Campo username associato per consentire a Chrome e ai Password Manager
            # di mappare correttamente le credenziali senza sovrascrivere la label della Password
            st.html(f'''<input type="text" name="username" value="{user}" autocomplete="username" 
                       style="position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0; border: 0; clip: rect(0, 0, 0, 0); overflow: hidden; opacity: 0; pointer-events: none;" 
                       tabindex="-1" aria-hidden="true" />''')
            
            pw = st.text_input("Password", type="password", autocomplete="current-password")
            if st.form_submit_button("Accedi"):
                res = auth_manager.verifica_login(user, pw)
                if res.get("success"):
                    if pw == "init":
                        st.session_state.must_change_password = True
                        st.session_state.temp_user = user
                        st.rerun()
                    else:
                        st.session_state.logged_in = True
                        st.session_state.user = user
                        salva_ultimo_utente(user)
                        st.session_state.ruolo = res.get("ruolo", "VIEWER")
                        st.session_state.conti_autorizzati = res.get("conti_autorizzati", [])
                        st.session_state.tutti_i_conti = res.get("tutti_i_conti", False)
                        st.session_state.nascondi_fiordok_reale = bool(res.get("nascondi_fiordok_reale", False))
                        st.rerun()
                else:
                    st.error("Credenziali errate")
else:
    conti_disponibili = get_accounts()
    if not conti_disponibili:
        st.warning("⚠️ Nessun conto trovato. Crea una cartella (es. ROSSI_DEMO) e inserisci al suo interno il file .env per cominciare.")
        st.stop()

    if "conto_selezionato" not in st.session_state or st.session_state.conto_selezionato not in conti_disponibili:
        st.session_state.conto_selezionato = conti_disponibili[0]

    conto_selezionato = st.session_state.conto_selezionato
    is_reale = "_REALE" in conto_selezionato.upper()

    ruolo = st.session_state.get("ruolo", "VIEWER")
    is_manager = (ruolo in ["MANAGER", "REGISTA"])
    is_owner = (ruolo in ["OWNER", "GUEST"])
    is_viewer = (ruolo == "VIEWER")
    is_operativo = (is_manager or is_owner)
    is_regista = is_manager
    mostra_tipo = is_operativo

    with st.sidebar:
        cur_r = html.escape(str(ruolo or ""))
        cur_u = html.escape(str(st.session_state.user or ""))
        st.markdown(
            f"<div style='font-size: 0.86rem; font-weight: 700; white-space: nowrap; overflow: hidden; "
            f"text-overflow: ellipsis; margin: 0 0 6px 0; line-height: 1.3;'>"
            f"👤 Utente: {cur_u} "
            f"<code style='font-size: 0.76rem; padding: 1px 5px; border-radius: 4px;'>{cur_r}</code>"
            f"</div>",
            unsafe_allow_html=True,
        )
        
        conti_reali = [c for c in conti_disponibili if "_REALE" in c.upper()]
        conti_demo = [c for c in conti_disponibili if "_REALE" not in c.upper()]
        
        @st.fragment(run_every=15)
        def renderizza_sidebar_conti():
            conto_attivo = st.session_state.get("conto_selezionato", conto_selezionato)
            
            def get_tempo_connessione(acc, st_acc):
                motore_attivo = False
                path_stato = os.path.join(acc, STATO_SISTEMA)
                if os.path.exists(path_stato) and (time.time() - os.path.getmtime(path_stato)) < TIMEOUT_STATO_SISTEMA_SEC:
                    motore_attivo = True

                durata_str = "--"
                path_token = os.path.join(acc, FILE_TOKEN)
                if motore_attivo and os.path.exists(path_token):
                    try:
                        durata_sec = time.time() - os.path.getmtime(path_token)
                        ore = int(durata_sec // 3600)
                        minuti = int((durata_sec % 3600) // 60)
                        durata_str = f"{ore}h {minuti}m"
                    except Exception:
                        durata_str = st_acc.get("durata_sessione", "--")
                elif motore_attivo:
                    durata_str = st_acc.get("durata_sessione", "--")

                if motore_attivo:
                    return f"🟢 Connesso: {durata_str}"
                else:
                    return "🔴 Offline"

            def get_stato_salute(acc):
                path_memoria = os.path.join(acc, FILE_MEMORIA)
                if not os.path.exists(path_memoria): return ""
                try:
                    with open(path_memoria, "r", encoding="utf-8") as f:
                        memoria = json.load(f)
                    has_yellow = False
                    for strum, dati in memoria.items():
                        stato = dati.get("stato", "")
                        # L'emergenza scatta se c'è un errore di avvio/ripristino esplicito
                        emergenza = (stato == "MANUALE" and (dati.get("errore_ripristino") or dati.get("errore_avvio")))
                        
                        # L'emergenza scatta anche se il motore si è autosospeso in corsa (attivo = False + msg_manuale di emergenza)
                        msg = dati.get("msg_manuale", "")
                        if dati.get("attivo") is False and msg and ("🆘" in msg or "Emergenza" in msg or "Fallita" in msg or "Rifiuto" in msg or "Fallito" in msg):
                            emergenza = True
                            
                        if emergenza: return "🔴"
                        if dati.get("alert_falso_allarme"): has_yellow = True
                    return "🟡" if has_yellow else ""
                except:
                    return ""

            def get_dd_tag_conto(st_acc):
                try:
                    dd_raw = st_acc.get('drawdown', 0.0)
                    dd_num = float(dd_raw) if dd_raw not in (None, "") else 0.0
                    if dd_num > 0:
                        return f":green[+{formatta_eur(dd_num)} €]"
                    elif dd_num < 0:
                        return f":red[{formatta_eur(dd_num)} €]"
                    else:
                        return ":gray[0,00 €]"
                except Exception:
                    return ":gray[0,00 €]"

            def get_margine_tag_conto(st_acc):
                try:
                    marg_raw = st_acc.get('margine', 0.0)
                    marg_num = float(marg_raw) if marg_raw not in (None, "") else 0.0
                    if marg_num > 0:
                        return f":orange[{formatta_eur(marg_num)} €]"
                    else:
                        return ":gray[0,00 €]"
                except Exception:
                    return ":gray[0,00 €]"

            def get_disp_tag_conto(st_acc):
                try:
                    disp_raw = st_acc.get('disponibile', 0.0)
                    disp_num = float(disp_raw) if disp_raw not in (None, "") else 0.0
                    return f"⚪ Disp : :green[{formatta_eur(disp_num)} €]"
                except Exception:
                    return "⚪ Disp : :green[0,00 €]"

            vista_side = st.session_state.get("vista_sidebar", "CONTO")
            if conti_demo:
                st.markdown("<p style='font-size: 0.78rem; font-weight: 700; color: #38bdf8; margin: 8px 0 4px 0; letter-spacing: 0.8px;'>🔵 CONTI DEMO</p>", unsafe_allow_html=True)
                for cd in conti_demo:
                    nome_cd_clean = cd.replace("_DEMO", "")
                    st_cd = leggi_stato_sistema(cd)
                    cap_cd = formatta_eur(st_cd.get('saldo', '0'))
                    dd_cd = get_dd_tag_conto(st_cd)
                    marg_cd = get_margine_tag_conto(st_cd)
                    disp_cd = get_disp_tag_conto(st_cd)
                    is_sel = (cd == conto_attivo and vista_side == "CONTO")
                    tempo_conn = get_tempo_connessione(cd, st_cd)
                    salute = get_stato_salute(cd)
                    salute_str = f" {salute}" if salute else ""
                    label_cd = f"🔵 {nome_cd_clean} :blue[{cap_cd} €]\n\n{tempo_conn}{salute_str} {dd_cd}\n\n{disp_cd} {marg_cd}"
                    if st.button(label_cd, key=f"side_acc_{cd}", type="primary" if is_sel else "secondary", use_container_width=True):
                        st.session_state.conto_selezionato = cd
                        st.session_state.vista_sidebar = "CONTO"
                        st.rerun()
                st.markdown("<div style='margin: 4px 0;'></div>", unsafe_allow_html=True)
                
            mostra_preview_bongiolo = (
                "BONGIOLO_REALE" not in [c.upper() for c in conti_reali]
                and (is_manager or "BONGIOLO_DEMO" in [c.upper() for c in conti_disponibili])
            )
            if conti_reali or mostra_preview_bongiolo:
                st.markdown("<p style='font-size: 0.78rem; font-weight: 700; color: #FFD700; margin: 8px 0 4px 0; letter-spacing: 0.8px;'>🟡 CONTI REALI</p>", unsafe_allow_html=True)
                preview_rendered = False

                def _render_preview_bongiolo():
                    cap_bp = formatta_eur(4123.34)
                    dur_sec_bp = max(0, int(time.time()) % 86400)
                    dur_bp_str = f"{dur_sec_bp // 3600}h {(dur_sec_bp % 3600) // 60}m"
                    label_bongiolo_prev = (
                        f"🟡 BONGIOLO :orange[{cap_bp} €]\n\n"
                        f"🟢 Connesso: {dur_bp_str} :gray[0,00 €]\n\n"
                        f"⚪ Disp : :green[{cap_bp} €] :gray[0,00 €]"
                    )
                    if st.button(label_bongiolo_prev, key="side_acc_BONGIOLO_REALE_PREVIEW", type="secondary", width="stretch"):
                        st.toast(f"🟡 Conto reale BONGIOLO ({cap_bp} €) — anteprima dimostrativa.", icon="ℹ️")

                for cr in conti_reali:
                    if mostra_preview_bongiolo and not preview_rendered and cr.upper() == "FIORDOK_REALE":
                        _render_preview_bongiolo()
                        preview_rendered = True
                    nome_cr_clean = cr.replace("_REALE", "")
                    st_cr = leggi_stato_sistema(cr)
                    cap_cr = formatta_eur(st_cr.get('saldo', '0'))
                    dd_cr = get_dd_tag_conto(st_cr)
                    marg_cr = get_margine_tag_conto(st_cr)
                    disp_cr = get_disp_tag_conto(st_cr)
                    is_sel = (cr == conto_attivo and vista_side == "CONTO")
                    tempo_conn = get_tempo_connessione(cr, st_cr)
                    salute = get_stato_salute(cr)
                    salute_str = f" {salute}" if salute else ""
                    label_cr = f"🟡 {nome_cr_clean} :orange[{cap_cr} €]\n\n{tempo_conn}{salute_str} {dd_cr}\n\n{disp_cr} {marg_cr}"
                    if st.button(label_cr, key=f"side_acc_{cr}", type="primary" if is_sel else "secondary", width="stretch"):
                        st.session_state.conto_selezionato = cr
                        st.session_state.vista_sidebar = "CONTO"
                        st.rerun()
                if mostra_preview_bongiolo and not preview_rendered:
                    _render_preview_bongiolo()
                            
        renderizza_sidebar_conti()

        # --- PUSH LIVE POSSIBILI ENTRATE RADAR IN SIDEBAR (TRA CONTI REALI E RADAR TREND) ---
        @st.fragment(run_every=15)
        def renderizza_sidebar_possibili_entrate():
            _, _, possibili_entrate = raccogli_stato_radar_trend(
                st.session_state.get("conto_selezionato", conto_selezionato),
                includi_pnl=False
            )
            if not possibili_entrate:
                return

            cards_html = ""
            for item in possibili_entrate:
                nome_s = item["nome"]
                tf_s = item["tf"]
                cards_html += (
                    "<div style='display: flex; align-items: center; justify-content: space-between; gap: 6px; "
                    "background: linear-gradient(135deg, rgba(245, 158, 11, 0.24) 0%, rgba(15, 23, 42, 0.96) 100%); "
                    "border: 1.5px solid #f59e0b; border-radius: 7px; padding: 6px 10px; "
                    "box-shadow: 0 0 10px rgba(245, 158, 11, 0.28);'>"
                    f"<span style='color: #fde68a; font-size: 0.84rem; font-weight: 800; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;'>⚡ {nome_s}</span>"
                    f"<span style='background: #f59e0b; color: #0f172a; font-size: 0.72rem; font-weight: 900; padding: 1px 7px; border-radius: 4px; letter-spacing: 0.4px; white-space: nowrap;'>{tf_s}</span>"
                    "</div>"
                )

            st.html(
                "<div style='margin-top: 10px; display: flex; flex-direction: column; gap: 6px;'>"
                "<div style='font-size: 0.68rem; font-weight: 800; color: #fbbf24; letter-spacing: 0.8px; text-transform: uppercase; text-align: center;'>"
                f"⚡ Possibili Entrate ({len(possibili_entrate)})"
                "</div>"
                f"{cards_html}"
                "</div>"
            )

        renderizza_sidebar_possibili_entrate()

        # Pulsante RADAR TREND posizionato stabilmente fuori da ogni fragment temporizzato
        st.markdown("""
            <style>
            div.st-key-btn_radar_sidebar, div.st-key-btn_xtrader_sidebar {
                display: flex !important;
                justify-content: center !important;
                align-items: center !important;
                width: 100% !important;
                margin: 0 auto !important;
            }
            div.st-key-btn_radar_sidebar button, div.st-key-btn_xtrader_sidebar button {
                background-color: #000000 !important;
                border: 2px solid #FFD700 !important;
                border-radius: 8px !important;
                padding: 12px 6px !important;
                min-height: 54px !important;
                width: 100% !important;
                display: flex !important;
                justify-content: center !important;
                align-items: center !important;
                text-align: center !important;
                box-shadow: 0 0 16px rgba(255, 215, 0, 0.4) !important;
                transition: all 0.2s ease-in-out !important;
            }
            div.st-key-btn_radar_sidebar button div[data-testid="stMarkdownContainer"], div.st-key-btn_xtrader_sidebar button div[data-testid="stMarkdownContainer"],
            div.st-key-btn_radar_sidebar button div, div.st-key-btn_xtrader_sidebar button div,
            div.st-key-btn_radar_sidebar button p, div.st-key-btn_xtrader_sidebar button p,
            div.st-key-btn_radar_sidebar button span, div.st-key-btn_xtrader_sidebar button span {
                display: flex !important;
                justify-content: center !important;
                align-items: center !important;
                text-align: center !important;
                color: #FFD700 !important;
                font-size: 1.22rem !important;
                font-weight: 900 !important;
                letter-spacing: 1.2px !important;
                text-transform: uppercase !important;
                width: 100% !important;
                margin: 0 auto !important;
                padding: 0 !important;
                line-height: 1.2 !important;
            }
            div.st-key-btn_radar_sidebar button:hover, div.st-key-btn_xtrader_sidebar button:hover {
                background-color: #1a1a00 !important;
                border-color: #FFE55C !important;
                box-shadow: 0 0 24px rgba(255, 215, 0, 0.65) !important;
                transform: translateY(-1px);
            }
            div.st-key-btn_radar_sidebar button:hover div[data-testid="stMarkdownContainer"], div.st-key-btn_xtrader_sidebar button:hover div[data-testid="stMarkdownContainer"],
            div.st-key-btn_radar_sidebar button:hover div, div.st-key-btn_xtrader_sidebar button:hover div,
            div.st-key-btn_radar_sidebar button:hover p, div.st-key-btn_xtrader_sidebar button:hover p,
            div.st-key-btn_radar_sidebar button:hover span, div.st-key-btn_xtrader_sidebar button:hover span {
                color: #FFE55C !important;
            }
            </style>
        """, unsafe_allow_html=True)
        
        st.markdown("<div style='margin-top: 15px; margin-bottom: 5px;'></div>", unsafe_allow_html=True)
        is_radar_sel = (st.session_state.get("vista_sidebar", "CONTO") == "RADAR")
        if st.button("📡 RADAR TREND", key="btn_radar_sidebar", type="primary" if is_radar_sel else "secondary", use_container_width=True):
            if is_radar_sel:
                st.session_state.vista_sidebar = "CONTO"
                st.session_state.target_tab = "Pfoglio"
            else:
                st.session_state.vista_sidebar = "RADAR"
                st.session_state.target_tab = "Radar"
            st.rerun()

        st.markdown("<div style='margin-top: 14px;'></div>", unsafe_allow_html=True)
        if st.button("🚪 Logout", key="btn_logout_side", width="stretch"):
            st.session_state.logged_in = False
            st.session_state.pop("nascondi_fiordok_reale", None)
            st.rerun()

        # Pulsante XTRADER (riservato esclusivamente al ruolo MANAGER)
        if is_manager:
            st.markdown("<div style='margin-top: 14px; margin-bottom: 5px;'></div>", unsafe_allow_html=True)
            is_xtrader_sel = (st.session_state.get("vista_sidebar", "CONTO") == "XTRADER")
            if st.button("🚀 XTRADER", key="btn_xtrader_sidebar", type="primary" if is_xtrader_sel else "secondary", width="stretch"):
                if is_xtrader_sel:
                    st.session_state.vista_sidebar = "CONTO"
                    st.session_state.target_tab = "Pfoglio"
                else:
                    st.session_state.vista_sidebar = "XTRADER"
                st.rerun()

    ruolo = st.session_state.get("ruolo", "VIEWER")
    is_manager = (ruolo in ["MANAGER", "REGISTA"])
    is_owner = (ruolo in ["OWNER", "GUEST"])
    is_viewer = (ruolo == "VIEWER")
    is_operativo = (is_manager or is_owner)
    is_regista = is_manager  # Retrocompatibilità interna
    mostra_tipo = is_operativo

    st.markdown("""
        <style>
        div[data-testid="stTabs"] > div[role="tablist"] {
            gap: 5px !important;
            justify-content: flex-start !important;
        }
        div[data-testid="stTabs"] button {
            padding-left: 0.3rem !important;
            padding-right: 0.3rem !important;
            padding-top: 0.2rem !important;
            padding-bottom: 0.2rem !important;
            font-size: 0.75rem !important;
            min-width: 0 !important;
        }
        /* Assicura visibilità continua per i pulsanti + e - degli stNumberInput */
        div[data-testid="stNumberInput"] button {
            display: flex !important;
            visibility: visible !important;
            opacity: 1 !important;
            align-items: center !important;
            justify-content: center !important;
        }
        div[data-testid="stNumberInput"] button svg {
            display: block !important;
            visibility: visible !important;
        }

        /* Tab selezionate in Giallo Oro anziché rosso scuro Streamlit */
        div[data-testid="stTabs"] button[aria-selected="true"],
        div[role="tablist"] button[aria-selected="true"] {
            color: #FFD700 !important;
            border-bottom: 2px solid #FFD700 !important;
            border-bottom-color: #FFD700 !important;
            border-color: #FFD700 !important;
        }
        div[data-testid="stTabs"] button[aria-selected="true"] p,
        div[data-testid="stTabs"] button[aria-selected="true"] span,
        div[data-testid="stTabs"] button[aria-selected="true"] div,
        div[role="tablist"] button[aria-selected="true"] p,
        div[role="tablist"] button[aria-selected="true"] span,
        div[role="tablist"] button[aria-selected="true"] div {
            color: #FFD700 !important;
            font-weight: 700 !important;
        }
        div[data-testid="stTabs"] button[aria-selected="true"]::after,
        div[role="tablist"] button[aria-selected="true"]::after {
            background-color: #FFD700 !important;
            border-color: #FFD700 !important;
        }
        div[data-testid="stTabs"] button:hover,
        div[role="tablist"] button:hover {
            color: #fef08a !important;
            border-bottom-color: #facc15 !important;
        }
        div[data-testid="stTabs"] button:hover p,
        div[data-testid="stTabs"] button:hover span,
        div[data-testid="stTabs"] button:hover div,
        div[role="tablist"] button:hover p,
        div[role="tablist"] button:hover span,
        div[role="tablist"] button:hover div {
            color: #fef08a !important;
        }

        /* Nasconde la linguetta della tab Radar solo dalla barra orizzontale principale:
           il Radar rimane accessibile unicamente tramite il pulsante dorato in Sidebar */
        .block-container > div[data-testid="stTabs"] > div[role="tablist"] > button:nth-child(2),
        div[data-testid="stMainBlockContainer"] > div[data-testid="stTabs"] > div[role="tablist"] > button:nth-child(2) {
            display: none !important;
        }
        </style>
    """, unsafe_allow_html=True)

    if st.session_state.get("vista_sidebar", "CONTO") == "XTRADER":
        if not is_manager:
            st.session_state.vista_sidebar = "CONTO"
        else:
            try:
                from xtrader import renderizza_xtrader
                renderizza_xtrader()
            except Exception as err_xt:
                st.error(f"⚠️ Errore modulo XTrader: {err_xt}")
            st.stop()

    mostra_goldfinger = (conto_selezionato == "DANY_REALE")
    mostra_ombra = (conto_selezionato in ("DANY_DEMO", "BONGIOLO_DEMO", "FIORDOK_DEMO"))
    tab_goldfinger = None
    tab_ombra = None
    tab_oneshot = None

    if is_regista:
        if mostra_goldfinger:
            tabs = st.tabs(["💼 Pfoglio", "📡 Radar", "🏆 GoldTrading", "📈 Trend", "🛡️ Range", "📋 Pos. Week", "🛑 Recovery", "📊 Stat", "📄 Report", "💻 Log", "🔐 Regia"])
            tab_portafoglio, tab_radar, tab_goldfinger, tab_trend, tab_operativa, tab_posizioni, tab_restore, tab_statistiche, tab_report, tab_console, tab_autorizzazioni = tabs
        elif mostra_ombra:
            tabs = st.tabs(["💼 Pfoglio", "📡 Radar", "📈 Trend", "🛡️ Range", "🎯 OneShot", "👤 Ombra", "📋 Pos. Week", "🛑 Recovery", "📊 Stat", "📄 Report", "💻 Log", "🔐 Regia"])
            tab_portafoglio, tab_radar, tab_trend, tab_operativa, tab_oneshot, tab_ombra, tab_posizioni, tab_restore, tab_statistiche, tab_report, tab_console, tab_autorizzazioni = tabs
        else:
            tabs = st.tabs(["💼 Pfoglio", "📡 Radar", "📈 Trend", "🛡️ Range", "🎯 OneShot", "📋 Pos. Week", "🛑 Recovery", "📊 Stat", "📄 Report", "💻 Log", "🔐 Regia"])
            tab_portafoglio, tab_radar, tab_trend, tab_operativa, tab_oneshot, tab_posizioni, tab_restore, tab_statistiche, tab_report, tab_console, tab_autorizzazioni = tabs
    else:
        if mostra_goldfinger:
            tabs = st.tabs(["💼 Pfoglio", "📡 Radar", "🏆 GoldTrading", "📈 Trend", "🛡️ Range", "📄 Report"])
            tab_portafoglio, tab_radar, tab_goldfinger, tab_trend, tab_operativa, tab_report = tabs
        elif mostra_ombra:
            tabs = st.tabs(["💼 Pfoglio", "📡 Radar", "📈 Trend", "🛡️ Range", "🎯 OneShot", "👤 Ombra", "📄 Report"])
            tab_portafoglio, tab_radar, tab_trend, tab_operativa, tab_oneshot, tab_ombra, tab_report = tabs
        else:
            tabs = st.tabs(["💼 Pfoglio", "📡 Radar", "📈 Trend", "🛡️ Range", "🎯 OneShot", "📄 Report"])
            tab_portafoglio, tab_radar, tab_trend, tab_operativa, tab_oneshot, tab_report = tabs
        tab_restore = tab_posizioni = tab_console = tab_autorizzazioni = tab_statistiche = None


    target_tab_to_open = st.session_state.pop("target_tab", None)
    target_tab_js = target_tab_to_open if target_tab_to_open else ""
    components.html(f"""
        <script>
        function gestisciTabs() {{
            try {{
                const tabs = window.parent.document.querySelectorAll('div[data-testid="stTabs"] button');
                for (let t of tabs) {{
                    const txt = (t.innerText || t.textContent || "").trim();
                    if (txt.includes("Radar")) {{
                        t.style.display = "none";
                    }}
                }}
                const target = "{target_tab_js}";
                if (target) {{
                    for (let t of tabs) {{
                        const txt = (t.innerText || t.textContent || "").trim();
                        if (target === "Trend") {{
                            if (txt.includes("Trend") && !txt.includes("Sintesi") && !txt.includes("Radar")) {{
                                t.click();
                                break;
                            }}
                        }} else if (target === "Radar") {{
                            if (txt.includes("Radar")) {{
                                t.click();
                                break;
                            }}
                        }} else if (target === "Posizioni" || target === "Pos. Week") {{
                            if (txt.includes("Pos. Week") || txt.includes("Posizioni")) {{
                                t.click();
                                break;
                            }}
                        }} else if (target === "Recovery" || target === "Rec") {{
                            if (txt.includes("Recovery") || txt.includes("Rec")) {{
                                t.click();
                                break;
                            }}
                        }} else if (txt.includes(target)) {{
                            t.click();
                            break;
                        }}
                    }}
                }}
            }} catch(e) {{
                console.error("Tab handling error:", e);
            }}
        }}
        gestisciTabs();
        setTimeout(gestisciTabs, 60);
        setTimeout(gestisciTabs, 150);
        </script>
    """, height=0, width=0)

    with tab_portafoglio:
        @st.fragment(run_every=15)
        def renderizza_portafoglio():
            st.markdown("<h1 style='color: #FFD700; text-align: center;'>💼 Portafoglio IG (Live)</h1>", unsafe_allow_html=True)
            st.markdown("<p style='text-align: center;'>Visualizzazione speculare in sola lettura delle tue posizioni e ordini sui server IG.</p>", unsafe_allow_html=True)
            
            stato = leggi_stato_sistema(conto_selezionato)
            prezzi_live = stato.get("prezzi_live", {})
            if "posizioni" in stato:
                pos_data = stato.get("posizioni", [])
                ord_data = stato.get("ordini_pendenti", [])
            else:
                h = get_ig_headers(conto_selezionato)
                if not h:
                    st.error("Connessione IG mancante. Avvia il Motore per generare il token.")
                    return

                base_url = "https://api.ig.com/gateway/deal" if "_REALE" in conto_selezionato.upper() else "https://demo-api.ig.com/gateway/deal"
                
                # Fetch dati fallback
                r_pos = requests.get(f"{base_url}/positions", headers=h, timeout=8)
                pos_data = r_pos.json().get('positions', []) if r_pos.status_code == 200 else []
                
                r_ord = requests.get(f"{base_url}/workingorders", headers=h, timeout=8)
                ord_data = r_ord.json().get('workingOrders', []) if r_ord.status_code == 200 else []

            # Salvataggio in sessione per validazioni incrociate
            st.session_state.live_pos_data = pos_data
            st.session_state.live_ord_data = ord_data

            os_cfg_map, os_quotes, os_deals_acc, os_orders_acc = _get_oneshot_pfoglio_context(conto_selezionato)
            prezzi_live = {**prezzi_live, **os_quotes}
            epic_to_name = {**{v['epic']: k for k, v in CONFIG_STRUMENTI.items()}, **{ep: m["name"] for ep, m in os_cfg_map.items()}}
            cfg_strumenti_pf = {**{m["name"]: m for m in os_cfg_map.values()}, **CONFIG_STRUMENTI}
            memoria_attuale = carica_memoria(conto_selezionato)
            memoria_trend_attuale = carica_memoria_trend(conto_selezionato)

            
            # --- HELPER: Riconoscimento Ruolo Chirurgico ---
            def get_role_pos(nome_strum, dir_pos, sz_pos, param_memoria, pos_dict):
                return calcola_ruolo_posizione(nome_strum, dir_pos, sz_pos, param_memoria, pos_dict, {}, {}, pos_data, conto=conto_selezionato)

            def get_role_ord(nome_strum, dir_pos, sz_pos, param_memoria, ord_dict):
                ord_id = str(ord_dict.get("dealId") or "").strip()
                ord_ref = str(ord_dict.get("dealReference") or "").strip()
                dir_label = "LONG" if dir_pos == "BUY" else "SHORT"
                if ord_id in os_orders_acc or ord_ref.startswith("OS_") or str(ord_dict.get("epic", "")).strip() in ("IX.D.DAX.IFMM.IP", "CS.D.CFEGOLD.CEB.IP", "IX.D.SPTRD.IEB.IP"):
                    return f"<span style='color: #38bdf8; font-weight: bold;'>🎯 OneShot OCO ({dir_label})</span>"

                is_gold = (
                    nome_strum in ("Spot Gold", "ORO")
                    or "GOLD" in str(nome_strum).upper()
                    or "CFEGOLD" in str(ord_dict.get("epic", ""))
                )
                if is_gold:
                    if abs(sz_pos - 4.0) < 0.001:
                        return "<span style='color: #38bdf8;'>TP scalino</span>"
                    elif abs(sz_pos - 3.0) < 0.001:
                        return "<span style='color: #38bdf8;'>TP incremento</span>"

                s_c = float(param_memoria.get("size", 0))
                if s_c <= 0: return "-"
                stato_sys = param_memoria.get("stato", "")
                s_m = max(1.0, s_c / 2)
                s_q = max(0.1, s_c / 4)
                
                if abs(sz_pos - s_c) < 0.001: 
                    return f"Core ({dir_label})"
                elif abs(sz_pos - s_m) < 0.001:
                    if "FASE_1" in stato_sys: return "Micro"
                    if param_memoria.get("ticket2_active") and dir_pos == param_memoria.get("ticket2_dir") and not ord_dict.get('stopDistance') and not ord_dict.get('stopLevel'):
                        return "Ticket2"
                    if "SATELLIT" in stato_sys or "STANDBY" in stato_sys:
                        if "OG" in stato_sys or "OL" in stato_sys or "(OG-OL)" in stato_sys:
                            return "OverGain"
                        return "SAT1 OCO"
                    if "FASE_3" in stato_sys: return "Taglio"
                    return "SAT1 OCO" if "FASE_2" in stato_sys else "Micro"
                elif abs(sz_pos - s_q) < 0.001: 
                    return "OverLoss"
                elif abs(sz_pos - s_c * 0.15) < 0.001: 
                    return "Taglio"
                return "Ordine Manuale"

            # --- ELABORAZIONE POSIZIONI ---
            try:
                from trend_deals_manager import get_tutti_deal_trend_account
                t_deals_acc = get_tutti_deal_trend_account(conto_selezionato)
            except Exception:
                t_deals_acc = set()

            try:
                radar_pf_d, _ = carica_radar_trend_dash(conto_selezionato)
            except Exception:
                radar_pf_d = {}

            def _get_stop_params_pf(nome_s, mem_s, tf_s):
                atr_v = mem_s.get("current_atr21")
                if atr_v is None and isinstance(radar_pf_d, dict):
                    lbl_t = "H4" if ("HOUR_4" in str(tf_s) or "H4" in str(tf_s)) else ("D1" if ("DAY" in str(tf_s) or "D1" in str(tf_s)) else "H1")
                    atr_v = radar_pf_d.get(nome_s, {}).get("timeframes", {}).get(lbl_t, {}).get("atr21")
                return calcola_parametri_stop_tf(tf_s, atr_v)

            def _infer_entry_stop_kind(nome_s, tf_s, mem_s):
                rk = mem_s.get("af_entry_stop_kind")
                if rk in ("af", "gold_cap"):
                    return rk
                if int(mem_s.get("af_level", 0) or 0) > 0 or bool(mem_s.get("af_probe_active", False)):
                    return "af"
                tf_u_s = str(tf_s or "HOUR").upper()
                is_h1_s = ("HOUR" in tf_u_s or "H1" in tf_u_s) and not ("HOUR_4" in tf_u_s or "H4" in tf_u_s or "DAY" in tf_u_s or "D1" in tf_u_s or tf_u_s == "D")
                return "gold_cap" if ("gold" in str(nome_s or "").lower() and is_h1_s) else "af"

            def _calcola_sl_core_trend(dir_ig, ref_val_c, tr_sl_c, sig_act, sig_st, lbl_r, par_p, sig_buf_p, p_val, dec_c, af_entry_sl=None, kj_ref_c=None, af_entry_kind=None):
                cands_c = []
                if sig_act and sig_st is not None:
                    cands_c.append((float(sig_st), f"Stop Candela Segnale {lbl_r}: {formatta_numero(sig_st, dec_c)} (Min/Max +- {sig_buf_p} pip)"))
                elif tr_sl_c is not None:
                    cands_c.append((float(tr_sl_c), f"Trailing SL Core: {formatta_numero(tr_sl_c, dec_c)}"))
                elif ref_val_c is not None:
                    sl_v = (float(ref_val_c) - (par_p * p_val)) if dir_ig == 'BUY' else (float(ref_val_c) + (par_p * p_val))
                    cands_c.append((sl_v, f"Paracadute {lbl_r} ({lbl_r} +- {par_p} pip): {formatta_numero(sl_v, dec_c)}"))
                if af_entry_sl is not None:
                    af_f = float(af_entry_sl)
                    refs_c = [float(r) for r in (ref_val_c, kj_ref_c) if r is not None]
                    af_ok = (all(af_f <= (r + 1e-9) for r in refs_c) if dir_ig == 'BUY' else all(af_f >= (r - 1e-9) for r in refs_c))
                    if af_ok:
                        if af_entry_kind == "gold_cap":
                            cands_c.append((af_f, f"Paracadute Iniziale Cap 15p (min KJ+-5p): {formatta_numero(af_f, dec_c)}"))
                        else:
                            cands_c.append((af_f, f"Paracadute Iniziale AF ({par_p} pip): {formatta_numero(af_f, dec_c)}"))
                if not cands_c:
                    return None, ""
                return max(cands_c, key=lambda x: x[0]) if dir_ig == 'BUY' else min(cands_c, key=lambda x: x[0])

            gruppi_pos = {}
            for p in pos_data:
                epic = p['market']['epic']
                nome = epic_to_name.get(epic, epic)
                dir = p['position']['direction']
                d_id = str(p['position'].get('dealId', '')).strip()
                d_ref = str(p['position'].get('dealReference', '')).strip()
                is_p_oneshot = (d_id in os_deals_acc) or d_ref.startswith("OS_")
                is_p_trend = (not is_p_oneshot) and (d_id in t_deals_acc)
                strat = "ONESHOT" if is_p_oneshot else ("TREND" if is_p_trend else "RANGE")
                key = (nome, dir, strat)
                if key not in gruppi_pos:
                    gruppi_pos[key] = []
                gruppi_pos[key].append(p)
            
            # Intestazioni centrate e bianche
            th_tipo_pos = "<th style='text-align: center; color: white;'><u>TIPO</u></th>" if mostra_tipo else ""
            html_pos = f"<h4 style='margin-top: 20px; text-align: center;'><u>Posizioni Aperte</u></h4>\n<div class='table-responsive'>\n<table class='ig-table'>\n<thead><tr><th style='text-align: left; color: #888; padding-left: 15px;'><u>STRUMENTO</u></th><th style='text-align: center; color: white;'><u>SIZE</u></th><th style='text-align: center; color: white;'><u>APERTURA</u></th><th style='text-align: center; color: white;'><u>ULTIMO</u></th><th style='text-align: center; color: white;'><u>STOP</u></th><th style='text-align: center; color: white;'><u>LIMITE</u></th>{th_tipo_pos}<th style='text-align: center; color: white;'><u>P/L (EUR)</u></th></tr></thead>\n<tbody>\n"
            
            totale_pnl_portafoglio = 0.0
            
            # Pre-calcolo strutture per Rowspan
            master_rows = []
            def get_group_total_size(posizioni):
                return sum(float(p['position']['size']) for p in posizioni)
                
            pos_row_counts = {}
            for k, posizioni in gruppi_pos.items():
                nome_r = k[0]
                count = 1 + (len(posizioni) if len(posizioni) > 1 else 0)
                pos_row_counts[nome_r] = pos_row_counts.get(nome_r, 0) + count
                
            items_pos = sorted(gruppi_pos.items(), key=lambda item: (item[0][0], -abs(get_group_total_size(item[1]))))
            
            for i, ((nome, dir, strat), posizioni) in enumerate(items_pos):
                ep_grp = posizioni[0].get('market', {}).get('epic', '') if posizioni else ''
                c = os_cfg_map.get(ep_grp) if (strat == "ONESHOT" and ep_grp in os_cfg_map) else cfg_strumenti_pf.get(nome, {})
                dec = c.get("decimali", 2)
                mult = c.get("moltiplicatore", 1)
                valore_punto = c.get("valore_punto", 1)
                valuta = c.get("valuta", "USD")
                
                is_trend = (strat == "TREND")
                is_oneshot = (strat == "ONESHOT")
                mem_corrente = memoria_trend_attuale if is_trend else memoria_attuale

                tot_size = 0.0
                sum_level_size = 0.0
                tot_pnl_eur = 0.0
                stops = set()
                limits = set()
                ruoli_master = set()
                
                prezzo_attuale = prezzi_live.get(nome)
                rate = get_eur_rate(valuta, prezzi_live)
                
                for p in posizioni:
                    sz = float(p['position']['size'])
                    lvl = float(p['position']['level'])
                    
                    tot_size += sz
                    sum_level_size += (sz * lvl)
                    
                    if p['position'].get('stopLevel'): 
                        stops.add(round(float(p['position']['stopLevel']), dec))
                    elif p['position'].get('stopDistance'): 
                        dist = float(p['position']['stopDistance']) * mult
                        stops.add(round(lvl - dist if dir == 'BUY' else lvl + dist, dec))
                    else:
                        stops.add("NONE")
                        
                    if p['position'].get('limitLevel'): 
                        limits.add(round(float(p['position']['limitLevel']), dec))
                    elif p['position'].get('limitDistance'):
                        dist = float(p['position']['limitDistance']) * mult
                        limits.add(round(lvl + dist if dir == 'BUY' else lvl - dist, dec))
                    else:
                        limits.add("NONE")
                    
                    if prezzo_attuale:
                        pts = (prezzo_attuale - lvl)/mult if dir == 'BUY' else (lvl - prezzo_attuale)/mult
                        tot_pnl_eur += (pts * sz * valore_punto * rate)

                    if is_oneshot:
                        meta_os_p = {
                            "tipo_strategia": "ONESHOT",
                            "timeframe_hours": c.get("timeframe_hours", 2),
                            "strategy_mode": c.get("strategy_mode", "H2"),
                        }
                        ruoli_master.add(get_role_pos(nome, dir, sz, meta_os_p, p['position']))
                    else:
                        ruoli_master.add(get_role_pos(nome, dir, sz, mem_corrente.get(nome, {}), p['position']))
                
                totale_pnl_portafoglio += tot_pnl_eur
                avg_entry = sum_level_size / tot_size
                trend_color = "#FF8C00" if is_trend else "#FFD700"
                
                sign = "+" if dir == "BUY" else "-"
                size_class = "size-trend" if is_trend else ("size-buy" if dir == "BUY" else "size-sell")
                
                stop_str = ""
                lim_str = ""
                
                if is_trend:
                    kj_val = mem_corrente.get(nome, {}).get("current_kj")
                    tk_val = mem_corrente.get(nome, {}).get("current_tk")
                    if kj_val is None or tk_val is None:
                        try:
                            rt_d, _ = carica_radar_trend_dash(conto_selezionato)
                            tf_cur = mem_corrente.get(nome, {}).get("timeframe", "HOUR")
                            lbl_cur = "H4" if tf_cur == "HOUR_4" else ("D1" if tf_cur == "DAY" else "H1")
                            if rt_d and nome in rt_d:
                                tf_d = rt_d[nome].get("timeframes", {}).get(lbl_cur, {})
                                if kj_val is None: kj_val = tf_d.get("kj")
                                if tk_val is None: tk_val = tf_d.get("tk")
                        except Exception:
                            pass
                    
                    tf_m = mem_corrente.get(nome, {}).get("timeframe", "HOUR")
                    par_p_m, sig_buf_m = _get_stop_params_pf(nome, mem_corrente.get(nome, {}), tf_m)
                    core_ref_m = mem_corrente.get(nome, {}).get("core_ref_line")
                    if not core_ref_m and kj_val is not None and tk_val is not None:
                        soglia_m = 70 if ("HOUR_4" in tf_m or "H4" in tf_m) else (100 if ("DAY" in tf_m or "D1" in tf_m) else 40)
                        dist_m = abs(kj_val - tk_val) / mult
                        core_ref_m = "TK" if dist_m > (soglia_m - 1e-7) else "KJ"
                    else:
                        core_ref_m = core_ref_m or "KJ"

                    ref_core_m_val = tk_val if core_ref_m == "TK" else kj_val
                    lbl_ref_m = "TK21" if core_ref_m == "TK" else "KJ55"
                    sl_core_m, title_core_m = _calcola_sl_core_trend(
                        dir, ref_core_m_val,
                        mem_corrente.get(nome, {}).get("trailing_sl_core"),
                        mem_corrente.get(nome, {}).get("signal_candle_active", False),
                        mem_corrente.get(nome, {}).get("signal_stop_price"),
                        lbl_ref_m, par_p_m, sig_buf_m, mult, dec,
                        af_entry_sl=mem_corrente.get(nome, {}).get("af_entry_stop_price"),
                        kj_ref_c=kj_val,
                        af_entry_kind=_infer_entry_stop_kind(nome, tf_m, mem_corrente.get(nome, {})),
                    )
                    sl_master_html = ""
                    if len(posizioni) == 1 and sl_core_m is not None:
                        sl_master_html = f"<br><span class='entry-date' style='font-size: 0.72rem; color: #b0b0b0;' title='{title_core_m}'>SL: {formatta_numero(sl_core_m, dec)}</span>"

                    if core_ref_m == "TK":
                        lbl_kj = f"<br><span class='entry-date' style='font-size: 0.75rem; color: #888;'>KJ</span>{sl_master_html}"
                        lbl_tk = "<br><span class='entry-date' style='font-size: 0.75rem; color: #00BFFF; font-weight: bold;'>TK (Guida Core)</span>"
                    else:
                        lbl_kj = f"<br><span class='entry-date' style='font-size: 0.75rem; color: #FFD700; font-weight: bold;'>KJ (Guida Core)</span>{sl_master_html}"
                        lbl_tk = "<br><span class='entry-date' style='font-size: 0.75rem; color: #888;'>TK</span>"
                    if kj_val is not None:
                        stop_str = f"<span style='color: #FFD700;' title='Kijun-sen (KJ)'>{formatta_numero(kj_val, dec)}</span>{lbl_kj}"
                    else:
                        stop_str = f"-{lbl_kj}"
                        
                    if tk_val is not None:
                        lim_str = f"<span style='color: #00BFFF;' title='Tenkan-sen (TK)'>{formatta_numero(tk_val, dec)}</span>{lbl_tk}"
                    else:
                        lim_str = f"-{lbl_tk}"
                else:
                    if len(stops) > 1: stop_str = "<span class='ig-multiplo'>Multiplo</span>"
                    elif len(stops) == 1:
                        val = list(stops)[0]
                        stop_str = formatta_numero(val, dec) if val != "NONE" else ""
                    
                    if len(limits) > 1: lim_str = "<span class='ig-multiplo'>Multiplo</span>"
                    elif len(limits) == 1:
                        val = list(limits)[0]
                        lim_str = formatta_numero(val, dec) if val != "NONE" else ""
                
                pnl_class = "pnl-pos" if tot_pnl_eur >= 0 else "pnl-neg"
                pnl_str = f"{tot_pnl_eur:.0f} €"
                
                if len(posizioni) > 1:
                    ruolo_master_str = ""
                else:
                    ruolo_master_str = list(ruoli_master)[0] if ruoli_master else "-"
                
                is_last_of_instrument = True
                if i < len(items_pos) - 1:
                    next_nome = items_pos[i+1][0][0]
                    if next_nome == nome:
                        is_last_of_instrument = False
                        
                has_subrows = len(posizioni) > 1
                master_style = "border-bottom: 2px solid rgba(255,255,255,0.3);" if (is_last_of_instrument and not has_subrows) else ""
                
                is_first_of_instrument = True
                if i > 0:
                    prev_nome = items_pos[i-1][0][0]
                    if prev_nome == nome:
                        is_first_of_instrument = False
                        
                lbl_live = "<br><span class='entry-date' style='font-size: 0.75rem; color: #888;'>Live</span>" if is_trend else ""
                prezzo_str = f"<u>{formatta_numero(prezzo_attuale, dec)}</u>{lbl_live}" if prezzo_attuale else f"<u>-</u>{lbl_live}"
                if not is_first_of_instrument and not is_trend:
                    prezzo_str = ""

                trend_color = "#FF8C00" if is_trend else ("#38bdf8" if is_oneshot else None)
                color_style = f"color: {trend_color};" if trend_color else ""
                u_style = f"border-bottom: 1px solid {trend_color}; text-decoration: none;" if trend_color else ""

                stima_kj_master_html = ""
                if is_trend and mult > 0:
                    ref_core_m_val = tk_val if core_ref_m == "TK" else kj_val
                    lbl_m = f"Stima {core_ref_m}:"
                    col_lbl_m = "#00BFFF" if core_ref_m == "TK" else "#FFD700"

                    if ref_core_m_val is not None:
                        tot_pnl_est_eur = 0.0
                        s_core = float(mem_corrente.get(nome, {}).get("size", 3))
                        core_pos_list = [p for p in posizioni if abs(float(p['position']['size']) - s_core) < 0.001 or any(c.get("ticket") == p['position'].get("dealId") for c in mem_corrente.get(nome, {}).get("posizioni_core", []))]
                        
                        for p_item in posizioni:
                            sz_p = float(p_item['position']['size'])
                            lvl_p = float(p_item['position']['level'])
                            is_inc = (len(posizioni) > 1 and p_item not in core_pos_list)
                            target_px = (tk_val if (is_inc and tk_val is not None) else ref_core_m_val)
                            pts_p = (float(target_px) - lvl_p)/mult if dir == 'BUY' else (lvl_p - float(target_px))/mult
                            tot_pnl_est_eur += (pts_p * sz_p * valore_punto * rate)
                            
                        col_tot_est = "#4ade80" if tot_pnl_est_eur > 0 else ("#ff6b6b" if tot_pnl_est_eur < 0 else "#aaa")
                        sign_tot_est = "+" if tot_pnl_est_eur > 0 else ""
                        stima_kj_master_html = f"<div style='font-size: 0.75rem; margin-top: 2px;'><span style='color: {col_lbl_m};'>{lbl_m}</span> <b style='color: {col_tot_est};'>{sign_tot_est}{tot_pnl_est_eur:.0f} €</b></div>"

                if is_first_of_instrument:
                    r_span = pos_row_counts.get(nome, 1)
                    is_trend_group = is_trend or any(k_n == nome and k_s == "TREND" for (k_n, _, k_s) in gruppi_pos.keys())
                    sub_lbl_pos = ""
                    if is_trend_group:
                        is_ar_pos = bool(memoria_trend_attuale.get(nome, {}).get("auto_restart", False))
                        sub_lbl_pos = (
                            "<span style='font-size: 0.72rem; font-weight: 600; color: #00E676; margin-top: 3px; white-space: nowrap;'>Auto-Restart</span>"
                            if is_ar_pos
                            else "<span style='font-size: 0.72rem; font-weight: 600; color: #9CA3AF; margin-top: 3px; white-space: nowrap;'>Manuale</span>"
                        )
                    td_mercato = f"<td rowspan='{r_span}' class='col-mercato' style='vertical-align: middle; border-right: 1px solid rgba(255,255,255,0.05);'><div style='display: flex; align-items: center;'><span class='ig-dot'></span>{formatta_mercato_con_bandiere(nome, color=(trend_color or '#FFD700'), sub_label_html=sub_lbl_pos)}</div></td>"
                else:
                    td_mercato = ""

                if mostra_tipo:
                    if len(posizioni) > 1:
                        td_tipo_master = f"<td>{stima_kj_master_html}</td>" if is_trend else "<td></td>"
                    else:
                        td_tipo_master = f"<td><span class='{size_class}' style='font-weight: normal; {color_style}'><u style='{u_style}'>{ruolo_master_str}</u></span>{stima_kj_master_html}</td>"
                else:
                    td_tipo_master = ""
                
                # Se è posizione singola (es. solo Core, senza incrementi), ricava la data/ora di apertura da visualizzare sotto il livello (senza sottolineatura)
                data_master_str = ""
                if len(posizioni) == 1:
                    try:
                        raw_d = posizioni[0]['position'].get('createdDateUTC') or posizioni[0]['position'].get('createdDate') or ""
                        if raw_d:
                            raw_clean = raw_d.split('.')[0].replace("Z", "")
                            dt_utc = datetime.strptime(raw_clean, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
                            data_master_str = f"<br><span class='entry-date' style='font-size: 0.75rem; color: #888; text-decoration: none !important; display: inline-block;'>{dt_utc.astimezone(TZ_ITALIA).strftime('%d/%m/%y %H:%M')}</span>"
                    except Exception:
                        data_master_str = ""

                html_pos += f"<tr class='ig-row ig-master-row' style='{master_style}'>{td_mercato}<td class='{size_class}' style='{color_style}'><u style='{u_style}'>{sign}{tot_size:g}</u></td><td class='{size_class}' style='{color_style}'><u style='{u_style}'>{formatta_numero(avg_entry, dec)}</u>{data_master_str}</td><td style='color: #00E676;'>{prezzo_str}</td><td>{stop_str}</td><td>{lim_str}</td>{td_tipo_master}<td class='{pnl_class}'><u>{pnl_str}</u></td></tr>\n"
                
                if has_subrows:
                    if is_trend:
                        mem_strum = mem_corrente.get(nome, {})
                        s_core = float(mem_strum.get("size", 3))
                        core_tickets_pf = {str(c.get("ticket")).strip() for c in mem_strum.get("posizioni_core", []) if c.get("ticket")}
                        if core_tickets_pf:
                            core_positions = [p for p in posizioni if str(p['position'].get("dealId", "")).strip() in core_tickets_pf]
                        else:
                            core_positions = [p for p in posizioni if abs(float(p['position']['size']) - s_core) < 0.001]
                        other_positions = [p for p in posizioni if p not in core_positions]
                        other_positions.sort(key=lambda x: x['position'].get('createdDateUTC', ''))
                        posizioni_render = core_positions + other_positions
                    else:
                        core_positions = []
                        other_positions = []
                        posizioni_render = posizioni

                    for idx, p in enumerate(posizioni_render):
                        sz = float(p['position']['size'])
                        lvl = float(p['position']['level'])
                        
                        raw_sub_d = p['position'].get('createdDateUTC') or p['position'].get('createdDate') or ""
                        try:
                            raw_clean = raw_sub_d.split('.')[0].replace("Z", "")
                            dt_utc = datetime.strptime(raw_clean, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
                            data_str = dt_utc.astimezone(TZ_ITALIA).strftime("%d/%m/%y %H:%M")
                        except Exception:
                            data_str = ""
                        
                        s_str = ""
                        l_str = ""
                        
                        if is_trend:
                            l_str = "-"
                            is_core_subrow = (p in core_positions)
                            if is_core_subrow:
                                trailing_sl_core = mem_corrente.get(nome, {}).get("trailing_sl_core")
                                signal_active = mem_corrente.get(nome, {}).get("signal_candle_active", False)
                                signal_stop = mem_corrente.get(nome, {}).get("signal_stop_price")
                                kj_val = mem_corrente.get(nome, {}).get("current_kj")
                                tk_val = mem_corrente.get(nome, {}).get("current_tk")
                                pip_val = c.get("moltiplicatore", 0.0001)

                                tf_val = mem_corrente.get(nome, {}).get("timeframe", "HOUR")
                                tf_map = {"MINUTE_5": "M5", "MINUTE_10": "M10", "HOUR": "H1", "HOUR_4": "H4", "DAY": "D"}
                                tf_str = tf_map.get(tf_val, tf_val)
                                par_p_sub, sig_buf_sub = _get_stop_params_pf(nome, mem_corrente.get(nome, {}), tf_val)

                                core_ref_line = mem_corrente.get(nome, {}).get("core_ref_line")
                                if not core_ref_line and kj_val is not None and tk_val is not None:
                                    soglia_core = 70 if ("HOUR_4" in tf_val or "H4" in tf_val) else (100 if ("DAY" in tf_val or "D1" in tf_val) else 40)
                                    dist_core_p = abs(kj_val - tk_val) / pip_val
                                    core_ref_line = "TK" if dist_core_p > (soglia_core - 1e-7) else "KJ"
                                else:
                                    core_ref_line = core_ref_line or "KJ"

                                ref_core_val = tk_val if core_ref_line == "TK" else kj_val
                                lbl_ref = "TK21" if core_ref_line == "TK" else "KJ55"

                                sl_core, title_core = _calcola_sl_core_trend(
                                    dir, ref_core_val, trailing_sl_core, signal_active, signal_stop,
                                    lbl_ref, par_p_sub, sig_buf_sub, pip_val, dec,
                                    af_entry_sl=mem_corrente.get(nome, {}).get("af_entry_stop_price"),
                                    kj_ref_c=kj_val,
                                    af_entry_kind=_infer_entry_stop_kind(nome, tf_val, mem_corrente.get(nome, {})),
                                )
                                
                                if sl_core is not None:
                                    s_str = f"<span style='color: #b0b0b0;' title='{title_core}'>{formatta_numero(sl_core, dec)}</span>"
                                else:
                                    s_str = "-"
                                dir_str = 'LONG' if dir == 'BUY' else 'SHORT'
                                badge_tk = " <span style='color: #00BFFF; font-size: 0.70rem; border: 1px solid #00BFFF; border-radius: 3px; padding: 0 3px;'>TK</span>" if core_ref_line == "TK" else ""
                                ruolo_child = f"<span style='color: #FF8C00; font-weight: bold;'>Core ({dir_str}) <span style='color: #FFD700;'>[{tf_str}]</span>{badge_tk}</span>"
                            else:
                                incr_idx = other_positions.index(p) + 1
                                ruolo_child = f"<span style='color: #FF8C00; font-weight: bold;'>Incremento n. {incr_idx}</span>"
                                
                                mem_strum = mem_corrente.get(nome, {})
                                deal_p = p['position'].get('dealId')
                                inc_mem = next((i for i in mem_strum.get("posizioni_incr", []) if i.get("ticket") == deal_p), None)
                                inc_sl_mem = inc_mem.get("sl_price") if inc_mem else None

                                signal_tk_active = mem_strum.get("signal_candle_tk_active", False)
                                signal_tk_stop = mem_strum.get("signal_stop_price_tk")
                                trailing_sl_incr = mem_strum.get("trailing_sl_incr")
                                tk_val = mem_strum.get("current_tk")
                                pip_val = c.get("moltiplicatore", 0.0001)
                                par_p_inc, sig_buf_inc = _get_stop_params_pf(nome, mem_strum, mem_strum.get("timeframe", "HOUR"))
                                tk_paracadute = (tk_val - (par_p_inc * pip_val)) if (tk_val is not None and dir == 'BUY') else ((tk_val + (par_p_inc * pip_val)) if tk_val is not None else None)
                                candidati = []
                                if tk_paracadute is not None:
                                    candidati.append((tk_paracadute, f"Paracadute TK ({par_p_inc} pip): {formatta_numero(tk_paracadute, dec)}"))
                                if inc_sl_mem is not None:
                                    candidati.append((inc_sl_mem, "Break-Even Incremento (+1 pip)"))
                                if signal_tk_active and signal_tk_stop is not None:
                                    candidati.append((signal_tk_stop, f"Stop Candela Segnale TK (Min/Max +- {sig_buf_inc} pip): {formatta_numero(signal_tk_stop, dec)}"))
                                
                                if candidati:
                                    if dir == 'BUY':
                                        sl_display, title_info = max(candidati, key=lambda x: x[0])
                                    else:
                                        sl_display, title_info = min(candidati, key=lambda x: x[0])
                                else:
                                    sl_display = None
                                    title_info = ""
                                
                                # Uniformazione al Trailing Stop Core se più protettivo
                                trailing_sl_core = mem_strum.get("trailing_sl_core")
                                if trailing_sl_core is not None:
                                    if dir == 'SELL':  # SHORT: stop più protettivo è quello inferiore
                                        if sl_display is None or trailing_sl_core < sl_display:
                                            sl_display = trailing_sl_core
                                            title_info = "Allineato a TS Core (uscita simultanea)"
                                    elif dir == 'BUY':  # LONG: stop più protettivo è quello superiore
                                        if sl_display is None or trailing_sl_core > sl_display:
                                            sl_display = trailing_sl_core
                                            title_info = "Allineato a TS Core (uscita simultanea)"
                                
                                if sl_display is not None:
                                    s_str = f"<span style='color: #b0b0b0;' title='{title_info}'>{formatta_numero(sl_display, dec)}</span>"
                                else:
                                    s_str = "-"
                        else:
                            if p['position'].get('stopLevel'): s_str = formatta_numero(p['position']['stopLevel'], dec)
                            elif p['position'].get('stopDistance'): s_str = "Stop" 
                            
                            if p['position'].get('limitLevel'): l_str = formatta_numero(p['position']['limitLevel'], dec)
                            elif p['position'].get('limitDistance'): l_str = "Limite"
                            
                            raw_ruolo = get_role_pos(nome, dir, sz, mem_corrente.get(nome, {}), p['position'])
                            ruolo_child = raw_ruolo.replace("Add-On 1", "+1").replace("Add-On 2", "+2")
                        
                        pnl_child_eur = 0.0
                        if prezzo_attuale:
                            pts = (prezzo_attuale - lvl)/mult if dir == 'BUY' else (lvl - prezzo_attuale)/mult
                            pnl_child_eur = pts * sz * valore_punto * rate
                            
                        pnl_c_class = "pnl-pos" if pnl_child_eur >= 0 else "pnl-neg"
                        
                        is_last_subrow = (idx == len(posizioni_render) - 1)
                        subrow_style = "border-bottom: 2px solid rgba(255,255,255,0.3);" if (is_last_of_instrument and is_last_subrow) else ""
                        
                        stima_kj_child_html = ""
                        if is_trend and mult > 0:
                            if is_core_subrow:
                                target_c_val = ref_core_val
                                lbl_c = f"Stima {core_ref_line}:"
                                col_lbl_c = "#00BFFF" if core_ref_line == "TK" else "#FFD700"
                            else:
                                target_c_val = tk_val
                                lbl_c = "Stima TK:"
                                col_lbl_c = "#00BFFF"

                            if target_c_val is not None:
                                pts_kj_c = (float(target_c_val) - lvl)/mult if dir == 'BUY' else (lvl - float(target_c_val))/mult
                                pnl_kj_c = pts_kj_c * sz * valore_punto * rate
                                col_kj_c = "#4ade80" if pnl_kj_c > 0 else ("#ff6b6b" if pnl_kj_c < 0 else "#aaa")
                                sign_kj_c = "+" if pnl_kj_c > 0 else ""
                                stima_kj_child_html = f"<div style='font-size: 0.75rem; margin-top: 2px;'><span style='color: {col_lbl_c};'>{lbl_c}</span> <b style='color: {col_kj_c};'>{sign_kj_c}{pnl_kj_c:.0f} €</b></div>"

                        td_tipo_child = f"<td><span class='{size_class}' style='font-weight: normal; {color_style}'><u style='{u_style}'>{ruolo_child}</u></span>{stima_kj_child_html}</td>" if mostra_tipo else ""
                        html_pos += f"<tr class='ig-row ig-subrow' style='{subrow_style}'><td class='{size_class}' style='{color_style}'><u style='{u_style}'>{sign}{sz:g}</u></td><td class='{size_class}' style='{color_style}'><u style='{u_style}'>{formatta_numero(lvl, dec)}</u><br><span class='entry-date' style='font-size: 0.75rem; color: #888; text-decoration: none !important; display: inline-block;'>{data_str}</span></td><td></td><td>{s_str}</td><td>{l_str}</td>{td_tipo_child}<td class='{pnl_c_class}'>{pnl_child_eur:.0f} €</td></tr>\n"
            
            totale_class = "pnl-pos" if totale_pnl_portafoglio >= 0 else "pnl-neg"
            empty_tds = "<td></td><td></td><td></td><td></td><td></td><td></td>" if mostra_tipo else "<td></td><td></td><td></td><td></td><td></td>"
            html_pos += f"<tr class='ig-row' style='background-color: rgba(255,255,255,0.05); border-top: 2px solid #888;'><td class='col-mercato' style='font-weight: normal;'>Totale</td>{empty_tds}<td class='{totale_class}' style='font-size: 1rem;'>{totale_pnl_portafoglio:.0f} €</td></tr>\n</tbody></table></div>"
            
            if not pos_data: html_pos = "<h4 style='margin-top: 20px; text-align: center;'><u>Posizioni Aperte</u></h4><p style='color: #888; font-style: italic; text-align: center;'>Nessuna posizione aperta al momento.</p>"

            # --- INVESTIMENTO INIZIALE & CAPITALE TOTALE AFFIANCATI (SOPRA POSIZIONI APERTE) ---
            prefs_pf = carica_preferenze(conto_selezionato)
            val_capitale_pf = formatta_eur(stato.get('saldo', '0'))
            inv_iniziale_saved_pf = float(prefs_pf.get("investimento_iniziale", 0.0))

            def salva_inv_pf():
                key_pf = f"pf_inv_input_{conto_selezionato}"
                if key_pf in st.session_state:
                    p = carica_preferenze(conto_selezionato)
                    p["investimento_iniziale"] = float(st.session_state[key_pf])
                    salva_preferenze(conto_selezionato, p)

            _, col_inv_pf, col_cap_pf, _ = st.columns([0.8, 1.5, 1.5, 0.8], vertical_alignment="center")
            with col_inv_pf:
                st.number_input(
                    "💰 Investimento Iniziale (€)",
                    min_value=0.0,
                    value=inv_iniziale_saved_pf,
                    step=500.0,
                    format="%.2f",
                    key=f"pf_inv_input_{conto_selezionato}",
                    disabled=(not is_operativo),
                    help="Disabilitato: profilo Viewer non operativo" if not is_operativo else None,
                    on_change=salva_inv_pf
                )

            delta_html_pf = ""
            inv_attuale_pf = float(st.session_state.get(f"pf_inv_input_{conto_selezionato}", inv_iniziale_saved_pf))
            if inv_attuale_pf > 0:
                try:
                    saldo_float_pf = float(stato.get('saldo', 0.0))
                    diff_val_pf = saldo_float_pf - inv_attuale_pf
                    col_diff_pf = "#4ade80" if diff_val_pf > 0 else ("#ef4444" if diff_val_pf < 0 else "#aaa")
                    sign_diff_pf = "+" if diff_val_pf > 0 else ""
                    diff_eur_str_pf = formatta_eur(diff_val_pf)
                    diff_pct_pf = (diff_val_pf / inv_attuale_pf) * 100.0
                    sign_pct_pf = "+" if diff_pct_pf > 0 else ""
                    delta_html_pf = f"<div style='font-size: 0.78rem; font-weight: bold; color: {col_diff_pf}; margin-top: 2px;'>({sign_diff_pf}{diff_eur_str_pf} {sign_pct_pf}{diff_pct_pf:.2f}%)</div>"
                except Exception:
                    pass

            with col_cap_pf:
                st.markdown(
                    f"<div style='text-align: center; background: rgba(255, 255, 255, 0.03); border: 1px solid rgba(255, 215, 0, 0.25); border-radius: 8px; padding: 8px 12px;'>"
                    f"<div style='font-size: 0.76rem; color: #94a3b8; margin-bottom: 2px;'>Capitale Totale</div>"
                    f"<div style='font-size: 1.10rem; font-weight: 700; color: #FFD700; line-height: 1.2;'>{val_capitale_pf} €</div>"
                    f"{delta_html_pf}"
                    f"</div>",
                    unsafe_allow_html=True,
                )

            st.html(html_pos)
            
            # --- ELABORAZIONE ORDINI PENDENTI ---
            th_tipo_ord = "<th style='text-align: center; color: white;'><u>TIPO</u></th>" if mostra_tipo else ""
            html_ord = f"<h4 style='margin-top: 40px; text-align: center;'><u>Ordini di Apertura</u></h4>\n<div class='table-responsive'>\n<table class='ig-table'>\n<thead><tr><th style='text-align: left; color: #888; padding-left: 15px;'><u>STRUMENTO</u></th><th style='text-align: center; color: white;'><u>SIZE</u></th><th style='text-align: center; color: white;'><u>LIVELLO</u></th><th style='text-align: center; color: white;'><u>STOP</u></th><th style='text-align: center; color: white;'><u>LIMITE</u></th>{th_tipo_ord}</tr></thead>\n<tbody>\n"
            
            # Ordino i pendenti per nome e poi per size
            ord_data_sorted = sorted(ord_data, key=lambda x: (
                epic_to_name.get(x['marketData']['epic'], x['marketData']['epic']),
                -float(x['workingOrderData'].get('orderSize', x['workingOrderData'].get('size', 0)))
            ))
            
            # Calcolo rowspan per ordini pendenti
            ord_counts = {}
            for o in ord_data_sorted:
                epic = o['marketData']['epic']
                n = epic_to_name.get(epic, epic)
                ord_counts[n] = ord_counts.get(n, 0) + 1
            
            for i, o in enumerate(ord_data_sorted):
                epic = o['marketData']['epic']
                nome = epic_to_name.get(epic, epic)
                wo = o['workingOrderData']
                ord_id = str(wo.get('dealId') or '').strip()
                ord_ref = str(wo.get('dealReference') or '').strip()
                is_ord_os = (ord_id in os_orders_acc or ord_ref.startswith('OS_') or str(epic).strip() in ('IX.D.DAX.IFMM.IP', 'CS.D.CFEGOLD.CEB.IP', 'IX.D.SPTRD.IEB.IP'))
                c = os_cfg_map.get(epic) if (is_ord_os and epic in os_cfg_map) else cfg_strumenti_pf.get(nome, {})
                dec = c.get("decimali", 2)
                mult = c.get("moltiplicatore", 1)
                
                dir = wo['direction']
                sz = float(wo.get('orderSize', wo.get('size', 0)))
                lvl = float(wo['orderLevel'])
                
                prezzo_attuale = prezzi_live.get(nome)
                sign = "+" if dir == "BUY" else "-"
                size_class = "size-buy" if dir == "BUY" else "size-sell"
                
                s_str = ""
                if wo.get('stopDistance'): s_str = f"{int(float(wo['stopDistance']))}"
                elif wo.get('stopLevel'): s_str = formatta_numero(wo['stopLevel'], dec)
                
                l_str = ""
                if wo.get('limitDistance'): l_str = f"{int(float(wo['limitDistance']))}"
                elif wo.get('limitLevel'): l_str = formatta_numero(wo['limitLevel'], dec)
                
                ruolo_ord = get_role_ord(nome, dir, sz, memoria_attuale.get(nome, {}), {**wo, "epic": epic})
                
                is_last_of_instrument = True
                if i < len(ord_data_sorted) - 1:
                    next_epic = ord_data_sorted[i+1]['marketData']['epic']
                    next_nome = epic_to_name.get(next_epic, next_epic)
                    if next_nome == nome:
                        is_last_of_instrument = False
                        
                row_style = "border-bottom: 2px solid rgba(255,255,255,0.3);" if is_last_of_instrument else ""
                
                is_first_of_instrument_ord = (i == 0 or epic_to_name.get(ord_data_sorted[i-1]['marketData']['epic'], ord_data_sorted[i-1]['marketData']['epic']) != nome)
                
                if is_first_of_instrument_ord:
                    r_span = ord_counts.get(nome, 1)
                    td_mercato_ord = f"<td rowspan='{r_span}' class='col-mercato' style='vertical-align: middle; border-right: 1px solid rgba(255,255,255,0.05);'><div style='display: flex; align-items: center;'><span class='ig-dot'></span>{formatta_mercato_con_bandiere(nome)}</div></td>"
                else:
                    td_mercato_ord = ""
                
                td_tipo_ord = f"<td><span class='{size_class}' style='font-weight: normal;'>{ruolo_ord}</span></td>" if mostra_tipo else ""
                html_ord += f"<tr class='ig-row' style='{row_style}'>{td_mercato_ord}<td class='{size_class}'>{sign}{sz:g}</td><td class='{size_class}'>{formatta_numero(lvl, dec)}</td><td>{s_str}</td><td>{l_str}</td>{td_tipo_ord}</tr>\n"
                
            html_ord += "</tbody></table></div>"
            
            if not ord_data: html_ord = "<h4 style='margin-top: 40px; text-align: center;'><u>Ordini di Apertura</u></h4><p style='color: #888; font-style: italic; text-align: center;'>Nessun ordine pendente al momento.</p>"

            st.html(html_ord)
            
        renderizza_portafoglio()

    with tab_radar:
        @st.fragment(run_every=15)
        def renderizza_tab_radar():
            renderizza_schermata_radar(conto_selezionato)
        renderizza_tab_radar()

    if tab_trend is not None:
        with tab_trend:
            @st.fragment(run_every=15)
            def renderizza_dati_trend():
                memoria_attuale = carica_memoria_trend(conto_selezionato) 
                stato = leggi_stato_sistema(conto_selezionato)
                prezzi_bid_ask = stato.get("prezzi_bid_ask", {})
            
                col_titolo_main, col_btn_restart = st.columns([4, 1.4])
                with col_titolo_main:
                    st.markdown("<h1 style='color: #00BFFF; margin-top: -15px; white-space: nowrap;'>📈 Dashboard Trend (KJ55 / TK21)</h1>", unsafe_allow_html=True)
                with col_btn_restart:
                    st.write("") 
                    help_rst = "Disabilitato: profilo Viewer non operativo" if not is_operativo else f"Riavvia il pod/motore dedicato esclusivamente al conto {conto_selezionato}"
                    if st.button(f"🚀 Riavvia {conto_selezionato}", help=help_rst, width="stretch", key=f"RESTART_TREND_{conto_selezionato}", disabled=(not is_operativo)):
                        if not is_operativo:
                            st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                            st.rerun()
                        with st.spinner(f"Riavvio motore {conto_selezionato} in corso..."):
                            ok, msg = riavvia_deployment_motore(conto_selezionato)
                            if ok:
                                st.success(f"✅ {msg}")
                                time.sleep(1.5)
                            else:
                                st.error(f"❌ {msg}")
                        st.rerun()

                st.markdown("---")

                if is_rollover_active():
                    msg_ora_roll_main = "21:58 - 00:15" if now_it().weekday() == 6 else "22:45 - 00:15"
                    st.warning(f"🌙 **PAUSA ROLLOVER IN CORSO ({msg_ora_roll_main})**: operatività regolare a partire dalle 00:15.")
                elif is_weekend_active():
                    st.info("🏖️ **MERCATI CHIUSI (WEEKEND)**: Avvii Trend e ordini a mercato sospesi fino all'apertura di domenica sera.")





                radar_data, _ = carica_radar_trend_dash(conto_selezionato)

                _AF_RESET_FIELDS = {
                    "af_level": 0, "af_box_low": None, "af_box_high": None,
                    "af_box_kj_ref": None, "af_flat_candles": 0,
                    "af_escape_candles": 0,
                    "af_probe_active": False, "af_entry_stop_price": None,
                }
                _TREND_REF_RESET_FIELDS = {
                    "core_ref_line": "KJ",
                    "core_ref_value": None,
                    "signal_candle_active": False,
                    "signal_stop_price": None,
                    "signal_candle_tk_active": False,
                    "signal_stop_price_tk": None,
                    "core_candles_elapsed": 0,
                }

                def _cb_annulla_trigger(c_sel, n_strum):
                    st.session_state[f"trig_px_{c_sel}_{n_strum}"] = ""
                    st.session_state[f"trig_tipo_{c_sel}_{n_strum}"] = "STOP"

                def _cb_toggle_flag_trend(c_sel, n_strum, s_key, m_key, default_v=True):
                    new_val = bool(st.session_state.get(s_key, default_v))
                    mem_fresh = carica_memoria_trend(c_sel)
                    entry = mem_fresh.get(n_strum)
                    if not isinstance(entry, dict):
                        entry = {}
                        mem_fresh[n_strum] = entry
                    entry[m_key] = new_val
                    if m_key == "auto_restart" and not new_val and entry.get("stato", "FLAT") == "FLAT":
                        entry.update(_AF_RESET_FIELDS)
                    salva_memoria_trend(c_sel, mem_fresh)

                def _cb_toggle_incrementi_trend(c_sel, n_strum):
                    _cb_toggle_flag_trend(c_sel, n_strum, f"inc_att_{c_sel}_{n_strum}", "incrementi_attivi", True)

                def crea_riquadro_trend(nome, def_body=10, def_size=None, def_size_max=None, def_scala=None):
                    with st.container(border=True):
                        if def_size is None: def_size = 4
                        if def_size_max is None: def_size_max = 10
                        if def_scala is None: def_scala = 2

                        dati_salvati = memoria_attuale.get(nome, {})
                        stato_corrente = dati_salvati.get("stato", "FLAT")
                        stato_attivo = dati_salvati.get("attivo", False)
                        direzione = dati_salvati.get("direzione", "")
                        
                        tf_val = dati_salvati.get("timeframe", "HOUR")
                        size_val = dati_salvati.get("size", def_size)
                        size_max_val = dati_salvati.get("size_max", def_size_max)
                        scala_val = dati_salvati.get("scala", def_scala)
                        auto_restart = bool(dati_salvati.get("auto_restart", False))
                        incrementi_attivi = bool(dati_salvati.get("incrementi_attivi", True))
                        tipo_strategia = dati_salvati.get("tipo_strategia", "TREND")
                        
                        tf_map = {"HOUR": "H1", "HOUR_4": "H4", "DAY": "D1"}
                        tf_selected = st.session_state.get(f"tf_{conto_selezionato}_{nome}", tf_val)
                        tf_badge = tf_map.get(tf_selected, "H1")
                        
                        bid = prezzi_bid_ask.get(nome, {}).get("bid", "-")
                        ask = prezzi_bid_ask.get(nome, {}).get("ask", "-")
                        px_ref = bid if isinstance(bid, (int, float)) else (ask if isinstance(ask, (int, float)) else None)
                        
                        # Allineamento dinamico Kijun (KJ55), Tenkan (TK21) e ATR(21) con Radar Trend per il timeframe selezionato
                        current_kj = None
                        current_tk = None
                        tp_calc_trend = None
                        atr21_badge = None
                        if radar_data and nome in radar_data:
                            tf_info = radar_data[nome].get("timeframes", {}).get(tf_badge, {})
                            current_kj = tf_info.get("kj")
                            current_tk = tf_info.get("tk")
                            tp_calc_trend = tf_info.get("tp")
                            atr21_badge = tf_info.get("atr21")
                        
                        if current_kj is None or current_tk is None or tp_calc_trend is None or atr21_badge is None:
                            candele_loc = carica_candele_locali_dash(conto_selezionato, nome, tf_selected, px_live=px_ref)
                            if current_kj is None:
                                current_kj = calcola_kj55_da_candele_dash(candele_loc, periods=55)
                            if current_tk is None:
                                current_tk = calcola_kj55_da_candele_dash(candele_loc, periods=21)
                            if tp_calc_trend is None or atr21_badge is None:
                                atr_tf = calcola_atr_da_candele_dash(candele_loc, periods=21)
                                mult_s = CONFIG_STRUMENTI.get(nome, {}).get("moltiplicatore", 0.0001)
                                if atr_tf is not None and mult_s:
                                    if atr21_badge is None:
                                        atr21_badge = round(atr_tf / mult_s, 1)
                                    if tp_calc_trend is None:
                                        tp_calc_trend = max(40, int(round((atr_tf / mult_s) / 10.0) * 10))
                                elif tp_calc_trend is None:
                                    tp_calc_trend = 40
                        par_p_card, sig_p_card = calcola_parametri_stop_tf(tf_selected, atr21_badge)

                        col_titolo, col_salva = st.columns([4, 1], vertical_alignment="center")
                        with col_titolo:
                            col_chk1, col_chk2 = st.columns(2)
                            with col_chk1:
                                auto_restart = st.checkbox(
                                    "Auto-Restart",
                                    value=auto_restart,
                                    key=f"auto_{conto_selezionato}_{nome}",
                                    on_change=_cb_toggle_flag_trend,
                                    args=(conto_selezionato, nome, f"auto_{conto_selezionato}_{nome}", "auto_restart", False),
                                    disabled=(not is_operativo),
                                    help="Riavvio automatico alla chiusura candela dopo uno stop, con protezione Anti-Frullo integrata (Liv.1 Sonda 25% -> Liv.2 Box Breakout)."
                                )
                            with col_chk2:
                                incrementi_attivi = st.checkbox(
                                    "Incrementi",
                                    value=incrementi_attivi,
                                    key=f"inc_att_{conto_selezionato}_{nome}",
                                    on_change=_cb_toggle_incrementi_trend,
                                    args=(conto_selezionato, nome),
                                    disabled=(not is_operativo),
                                    help="Se attivo, apre nuovi incrementi secondo Scala e Size Max. Se disattivo, gestisce fino a chiusura solo eventuali incrementi già aperti."
                                )
                            
                            locked_tp = dati_salvati.get("tp", tp_calc_trend) if stato_attivo else tp_calc_trend
                            is_trig_attivo = dati_salvati.get("trigger_start_attivo", False)
                            badge = "🟢 <b>[ Attivo ]</b>" if stato_attivo else ("🟡 <b>[ Trigger In Attesa ]</b>" if is_trig_attivo else "🔴 <b>[ Spento ]</b>")
                            tp_badge_str = f" <span style='color: #FFD700; font-size: 0.82rem; font-weight: bold; margin-left: 6px;'>(TP={locked_tp})</span>"
                            extra_bandiere_str = f"(TP Live: {tp_calc_trend})"
                            titolo_html = formatta_titolo_con_bandiere_orizzontale(nome, badge + tp_badge_str, extra_bandiere=extra_bandiere_str)
                            st.markdown(titolo_html, unsafe_allow_html=True)
                            
                            px_live = None
                            try:
                                if bid != "-" and ask != "-":
                                    px_live = (float(bid) + float(ask)) / 2.0
                            except Exception:
                                pass

                            dec = CONFIG_STRUMENTI.get(nome, {}).get("decimali", 2)
                            kj_str = f"{current_kj:.{dec}f}" if current_kj is not None else "-"
                            tk_str = f"{current_tk:.{dec}f}" if current_tk is not None else "-"
                            st.markdown(f"<div style='font-size: 0.8rem; color: #aaa; margin-top:-10px; margin-bottom: 2px;'>Bid: {bid} | Ask: {ask}</div>", unsafe_allow_html=True)
                            st.markdown(f"<div style='font-size: 0.82rem; margin-bottom: 4px;'><b style='color: #FFD700;'>🟡 Kijun ({tf_badge}):</b> <span style='color: #FFFF00; font-weight: 500;'>{kj_str}</span> &nbsp;|&nbsp; <b style='color: #00BFFF;'>🔵 Tenkan ({tf_badge}):</b> <span style='color: #00BFFF;'>{tk_str}</span></div>", unsafe_allow_html=True)
                            if current_kj is not None and px_live is not None:
                                symb_comp = "&gt;" if px_live > current_kj else ("&lt;" if px_live < current_kj else "=")
                                dir_comp = "LONG" if px_live > current_kj else ("SHORT" if px_live < current_kj else "NEUTRO")
                                st.markdown(f"<div style='font-size: 0.82rem; color: #FFA500; margin-bottom: 4px; white-space: nowrap;'>🟡 <b>Prezzo Live ({px_live:.{dec}f}) {symb_comp} Kijun ({current_kj:.{dec}f}): Direzione {dir_comp}</b></div>", unsafe_allow_html=True)
                            is_gold_h1_card = ("gold" in nome.lower() and tf_badge == "H1")
                            par_note_card = f"{par_p_card}p (Cap 15p / min KJ+5p)" if is_gold_h1_card else f"{par_p_card}p"
                            st.markdown(f"<div style='font-size: 0.71rem; color: #38bdf8; margin-bottom: 6px; white-space: nowrap;'>🛡️ <b>Gestione Core {tf_badge}:</b> Paracadute {par_note_card} &amp; Segnale {sig_p_card}p (Core libera da TS)</div>", unsafe_allow_html=True)
                            af_lvl_ui = int(dati_salvati.get("af_level", 0) or 0)
                            af_prb_ui = bool(dati_salvati.get("af_probe_active", False))
                            af_esl_ui = dati_salvati.get("af_entry_stop_price") if stato_corrente in ("LONG", "SHORT") else None
                            af_kind_ui = dati_salvati.get("af_entry_stop_kind") or ("af" if (af_lvl_ui > 0 or af_prb_ui) else ("gold_cap" if is_gold_h1_card else "af"))
                            if af_esl_ui is not None and current_kj is not None and stato_corrente in ("LONG", "SHORT"):
                                if (stato_corrente == "LONG" and float(af_esl_ui) > (float(current_kj) + 1e-9)) or (stato_corrente == "SHORT" and float(af_esl_ui) < (float(current_kj) - 1e-9)):
                                    af_esl_ui = None
                            af_flat_ui = int(dati_salvati.get("af_flat_candles", 0) or 0)
                            af_esc_ui = int(dati_salvati.get("af_escape_candles", 0) or 0)
                            tf_u_ui = str(tf_selected or "HOUR").upper()
                            max_flat_ui = 5 if ("DAY" in tf_u_ui or tf_u_ui == "D1") else (12 if ("HOUR_4" in tf_u_ui or tf_u_ui == "H4") else 24)
                            if (auto_restart and af_lvl_ui > 0) or af_prb_ui:
                                af_parts_ui = []
                                esc_s = f" | 🚀 Fuga: {af_esc_ui}/2" if af_esc_ui > 0 else ""
                                if af_prb_ui:
                                    af_parts_ui.append("🔎 Sonda 25% in attesa conferma")
                                elif af_lvl_ui == 1:
                                    af_parts_ui.append(f"🔎 Liv.1 Sonda 25% pronta | ⏱️ {af_flat_ui}/{max_flat_ui} candele{esc_s}")
                                elif af_lvl_ui == 2:
                                    blo = dati_salvati.get("af_box_low")
                                    bhi = dati_salvati.get("af_box_high")
                                    rng_s = f" [{float(blo):.{dec}f} - {float(bhi):.{dec}f}]" if (blo is not None and bhi is not None) else ""
                                    af_parts_ui.append(f"📦 Liv.2 Box Breakout{rng_s} | ⏱️ {af_flat_ui}/{max_flat_ui} candele{esc_s}")
                                if af_esl_ui is not None:
                                    sl_lbl_ui = "SL Cap 15p" if af_kind_ui == "gold_cap" else "SL Iniziale"
                                    af_parts_ui.append(f"{sl_lbl_ui}: {float(af_esl_ui):.{dec}f}")
                                st.markdown(f"<div style='font-size: 0.74rem; color: #FBBF24; margin-bottom: 4px;'>🛡️ <b>Anti-Frullo:</b> {' | '.join(af_parts_ui)}</div>", unsafe_allow_html=True)
                            elif af_esl_ui is not None:
                                cap_title_ui = "Cap Iniziale Gold H1" if af_kind_ui == "gold_cap" else "Paracadute Iniziale"
                                cap_desc_ui = " (Max 15p / min KJ+-5p)" if af_kind_ui == "gold_cap" else ""
                                st.markdown(f"<div style='font-size: 0.74rem; color: #38bdf8; margin-bottom: 4px;'>🛡️ <b>{cap_title_ui}:</b> SL a {float(af_esl_ui):.{dec}f}{cap_desc_ui}</div>", unsafe_allow_html=True)
                            
                        # Lettura campo Prezzo Trigger e modalità STOP / LIMIT
                        trig_val_saved = dati_salvati.get("trigger_start_prezzo")
                        trig_default = f"{float(trig_val_saved):.{dec}f}" if (trig_val_saved is not None and trig_val_saved != "" and float(trig_val_saved) > 0) else ""
                        trig_tipo_saved = str(dati_salvati.get("trigger_start_tipo", "STOP") or "STOP").upper()
                        if trig_tipo_saved not in ("STOP", "LIMIT"):
                            trig_tipo_saved = "STOP"

                        trig_placeholder = "Livello..."
                        c_r1, c_r2, c_r3, c_r4 = st.columns([0.9, 0.9, 1.15, 0.9])
                        with c_r1:
                            tf_map = {"HOUR": "H1", "HOUR_4": "H4", "DAY": "D1"}
                            tf_keys = list(tf_map.keys())
                            idx = tf_keys.index(tf_val) if tf_val in tf_keys else 0
                            st.selectbox("Timeframe", tf_keys, index=idx, format_func=lambda x: tf_map[x], key=f"tf_{conto_selezionato}_{nome}", disabled=(not is_operativo))
                        with c_r2:
                            st.number_input("Entry Size", value=int(size_val), min_value=1, step=1, format="%d", key=f"sz_{conto_selezionato}_{nome}", disabled=(not is_operativo))
                        with c_r3:
                            trig_input_str = st.text_input("Prezzo Trigger", value=trig_default, placeholder=trig_placeholder, key=f"trig_px_{conto_selezionato}_{nome}", help="Livello di ingresso live intracandela (rispettando KJ55). Vuoto = avvio immediato.", disabled=(not is_operativo))
                        with c_r4:
                            trig_tipo_sel = st.selectbox(
                                "Tipo",
                                ["STOP", "LIMIT"],
                                index=(1 if trig_tipo_saved == "LIMIT" else 0),
                                key=f"trig_tipo_{conto_selezionato}_{nome}",
                                disabled=(not is_operativo),
                                help="STOP: breakout oltre il livello (BUY sopra live, SELL sotto live). LIMIT: rimbalzo/ritracciamento (BUY sotto live, SELL sopra live).",
                            )

                        # Parsing dinamico input trigger
                        trig_input_clean = str(trig_input_str or "").strip().replace(",", ".")
                        has_trigger_input = False
                        trig_px_val = None
                        try:
                            if trig_input_clean:
                                trig_px_val = float(trig_input_clean)
                                if trig_px_val > 0:
                                    has_trigger_input = True
                        except Exception:
                            has_trigger_input = False

                        with col_salva:
                            help_save_t = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                            if st.button("💾 Salva", key=f"SAVE_T_{conto_selezionato}_{nome}", width="stretch", disabled=(not is_operativo), help=help_save_t):
                                if not is_operativo:
                                    st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                    st.rerun()
                                new_tf_save = st.session_state.get(f"tf_{conto_selezionato}_{nome}", tf_val)
                                kj_save, tk_save = current_kj, current_tk
                                if new_tf_save != tf_val:
                                    tf_badge_save = tf_map.get(new_tf_save, new_tf_save)
                                    tf_info_s = (radar_data.get(nome, {}) or {}).get("timeframes", {}).get(tf_badge_save, {}) if radar_data else {}
                                    kj_save = tf_info_s.get("kj")
                                    tk_save = tf_info_s.get("tk")
                                    if kj_save is None or tk_save is None:
                                        c_new_tf = carica_candele_locali_dash(conto_selezionato, nome, new_tf_save, px_live=px_ref)
                                        if kj_save is None:
                                            kj_save = calcola_kj55_da_candele_dash(c_new_tf, periods=55)
                                        if tk_save is None:
                                            tk_save = calcola_kj55_da_candele_dash(c_new_tf, periods=21)
                                up_save = {
                                    **dati_salvati,
                                    "timeframe": new_tf_save,
                                    "size": st.session_state.get(f"sz_{conto_selezionato}_{nome}", size_val),
                                    "size_max": st.session_state.get(f"szm_{conto_selezionato}_{nome}", size_max_val),
                                    "scala": st.session_state.get(f"sc_{conto_selezionato}_{nome}", scala_val),
                                    "auto_restart": bool(auto_restart),
                                    "incrementi_attivi": bool(incrementi_attivi),
                                    "current_kj": kj_save,
                                    "current_tk": tk_save
                                }
                                if (not auto_restart and stato_corrente == "FLAT") or (new_tf_save != tf_val):
                                    up_save.update(_AF_RESET_FIELDS)
                                if stato_corrente == "FLAT":
                                    up_save.update(_TREND_REF_RESET_FIELDS)
                                if has_trigger_input:
                                    up_save["trigger_start_prezzo"] = trig_px_val
                                    up_save["trigger_start_tipo"] = trig_tipo_sel
                                elif not is_trig_attivo:
                                    up_save["trigger_start_prezzo"] = None
                                    up_save["trigger_start_tipo"] = None
                                memoria_attuale[nome] = up_save
                                salva_memoria_trend(conto_selezionato, memoria_attuale)
                                st.rerun()
                        
                        c_r3_sub, c_r4_sub = st.columns(2)
                        with c_r3_sub:
                            st.number_input("Size Max", value=int(size_max_val), min_value=1, step=1, format="%d", key=f"szm_{conto_selezionato}_{nome}", disabled=(not is_operativo))
                        with c_r4_sub:
                            st.number_input("Scala", value=int(scala_val), min_value=1, step=1, format="%d", key=f"sc_{conto_selezionato}_{nome}", help="Size di ciascun incremento", disabled=(not is_operativo))
                        if not incrementi_attivi:
                            st.caption("⏸️ Nuovi incrementi disattivati (eventuali incrementi già aperti restano gestiti fino a chiusura).")
                        
                        err_key = f"err_trend_{conto_selezionato}_{nome}"
                        if err_key in st.session_state and st.session_state[err_key]:
                            st.error(st.session_state[err_key])

                        msg_err_trend = dati_salvati.get("msg_manuale") or ("Errore avvio Trend" if dati_salvati.get("errore_avvio") else "")
                        if msg_err_trend and not stato_attivo and not is_trig_attivo:
                            st.error(f"🛑 **Allarme/Blocco Rilevato:** {msg_err_trend}")
                            help_rst_err_t = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                            if st.button("🗑️ RICONOSCI & RESETTA ALLARME", key=f"RST_ERR_T_{conto_selezionato}_{nome}", width="stretch", disabled=(not is_operativo), help=help_rst_err_t):
                                if not is_operativo:
                                    st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                    st.rerun()
                                memoria_attuale[nome] = {**dati_salvati, "msg_manuale": "", "errore_avvio": False}
                                salva_memoria_trend(conto_selezionato, memoria_attuale)
                                st.session_state[err_key] = ""
                                st.rerun()

                        is_roll = is_rollover_active()
                        is_wkd = is_weekend_active()
                        msg_ora_roll = "21:58 - 00:15" if now_it().weekday() == 6 else "22:45 - 00:15"

                        is_kj_long_bloccato = (current_kj is not None and px_live is not None and px_live < current_kj)
                        is_kj_short_bloccato = (current_kj is not None and px_live is not None and px_live > current_kj)
                        is_long_bloccato = is_kj_long_bloccato or is_roll or is_wkd
                        is_short_bloccato = is_kj_short_bloccato or is_roll or is_wkd

                        if not stato_attivo and not dati_salvati.get("da_chiudere_a_riapertura", False):
                            if is_trig_attivo:
                                # Visualizzazione TRIGGER ATTIVO con pulsante di annullamento
                                tr_p_att = float(dati_salvati.get("trigger_start_prezzo", 0.0) or 0.0)
                                tr_d_att = dati_salvati.get("trigger_start_direzione", "")
                                tr_tipo_att = str(dati_salvati.get("trigger_start_tipo", "STOP") or "STOP").upper()
                                if tr_tipo_att not in ("STOP", "LIMIT"):
                                    tr_tipo_att = "STOP"
                                tr_tf_raw = dati_salvati.get("trigger_start_tf", tf_val)
                                tr_tf_lbl = tf_map.get(tr_tf_raw, "H1")
                                is_ge = ((tr_d_att == "LONG" and tr_tipo_att == "STOP") or (tr_d_att == "SHORT" and tr_tipo_att == "LIMIT"))
                                comp_sym = "&gt;=" if is_ge else "&lt;="
                                side_lbl = "BUY" if tr_d_att == "LONG" else "SELL"
                                st.markdown(
                                    f"<div style='background: rgba(234, 179, 8, 0.12); border: 1px solid #eab308; border-radius: 6px; padding: 10px; margin-bottom: 8px;'>"
                                    f"<b style='color: #fde047;'>🎯 {side_lbl} {tr_tipo_att} LIVE ATTIVO ({tr_tf_lbl})</b><br>"
                                    f"<span style='font-size: 0.85rem; color: #fef08a;'>In attesa che il prezzo live batta: <b>Prezzo {comp_sym} {tr_p_att:.{dec}f}</b> (con controllo Kijun). Esecuzione immediata a mercato al tocco.</span>"
                                    f"</div>",
                                    unsafe_allow_html=True
                                )
                                help_can_trig = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                                if st.button(f"❌ ANNULLA TRIGGER {nome}", key=f"CAN_TRIG_{conto_selezionato}_{nome}", on_click=_cb_annulla_trigger, args=(conto_selezionato, nome), width="stretch", disabled=(not is_operativo), help=help_can_trig):
                                    if not is_operativo:
                                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                        st.rerun()
                                    memoria_attuale[nome] = {
                                        **dati_salvati,
                                        "trigger_start_attivo": False,
                                        "trigger_start_prezzo": None,
                                        "trigger_start_direzione": None,
                                        "trigger_start_tipo": None,
                                        "trigger_start_tf": None,
                                        "stato": "FLAT",
                                        "direzione": "",
                                        "msg_manuale": ""
                                    }
                                    salva_memoria_trend(conto_selezionato, memoria_attuale)
                                    st.session_state.target_tab = "Trend"
                                    st.rerun()
                            elif is_roll and not has_trigger_input:
                                st.warning("🌙 Avvio disabilitato fino alle 00:15.")
                            elif is_wkd:
                                st.info("🏖️ **Mercati Chiusi (Weekend):** Avvio disabilitato fino alla riapertura.")
                            elif current_kj is not None and px_live is not None:
                                if has_trigger_input:
                                    ok_l_ban, _ = valida_armamento_trigger_trend("LONG", trig_tipo_sel, trig_px_val, px_live, kj_val=current_kj)
                                    ok_s_ban, _ = valida_armamento_trigger_trend("SHORT", trig_tipo_sel, trig_px_val, px_live, kj_val=current_kj)
                                    if ok_l_ban or ok_s_ban:
                                        op_sym = "&gt;=" if trig_px_val >= px_live else "&lt;="
                                        st.markdown(f"<div style='font-size: 0.82rem; color: #38bdf8; margin-bottom: 6px; white-space: nowrap;'>🎯 <b>Trigger {trig_tipo_sel} pronto a {trig_px_val:.{dec}f} (esecuzione live al tocco {op_sym} {trig_px_val:.{dec}f}, {tf_badge})</b></div>", unsafe_allow_html=True)
                                    else:
                                        st.markdown(f"<div style='font-size: 0.82rem; color: #f59e0b; margin-bottom: 6px; white-space: nowrap;'>⚠️ <b>Livello {trig_tipo_sel} ({trig_px_val:.{dec}f}) non valido rispetto a Live ({px_live:.{dec}f}) / KJ55 ({current_kj:.{dec}f})</b></div>", unsafe_allow_html=True)
                                elif is_kj_short_bloccato:
                                    st.markdown(f"<div style='font-size: 0.82rem; color: #FFA500; margin-bottom: 6px; white-space: nowrap;'>🟡 <b>Prezzo Live ({px_live:.{dec}f}) &gt; Kijun ({current_kj:.{dec}f}): Direzione LONG</b></div>", unsafe_allow_html=True)
                                elif is_kj_long_bloccato:
                                    st.markdown(f"<div style='font-size: 0.82rem; color: #FFA500; margin-bottom: 6px; white-space: nowrap;'>🟡 <b>Prezzo Live ({px_live:.{dec}f}) &lt; Kijun ({current_kj:.{dec}f}): Direzione SHORT</b></div>", unsafe_allow_html=True)

                            if not is_trig_attivo:
                                def _arma_o_avvia_trend(dir_req: str, is_kj_blk: bool):
                                    if not is_operativo:
                                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                        st.rerun()
                                    tf_sel = st.session_state.get(f"tf_{conto_selezionato}_{nome}", tf_val)
                                    tf_lbl_sel = tf_map.get(tf_sel, "H1")
                                    side_txt = "Buy" if dir_req == "LONG" else "Sell"
                                    base_mem = {
                                        **dati_salvati,
                                        "timeframe": tf_sel,
                                        "size": st.session_state.get(f"sz_{conto_selezionato}_{nome}", size_val),
                                        "size_max": st.session_state.get(f"szm_{conto_selezionato}_{nome}", size_max_val),
                                        "scala": st.session_state.get(f"sc_{conto_selezionato}_{nome}", scala_val),
                                        "auto_restart": bool(auto_restart),
                                        "incrementi_attivi": bool(incrementi_attivi),
                                        **_AF_RESET_FIELDS,
                                        **_TREND_REF_RESET_FIELDS,
                                        "comando_reset": False,
                                        "direzione": dir_req,
                                        "tipo_strategia": "TREND",
                                        "da_chiudere_a_riapertura": False,
                                        "posizioni_core": [],
                                        "posizioni_incr": [],
                                        "trailing_sl_core": None,
                                        "trailing_sl_incr": None,
                                    }
                                    if has_trigger_input:
                                        ok_arm, reason_arm = valida_armamento_trigger_trend(dir_req, trig_tipo_sel, trig_px_val, px_live, kj_val=current_kj)
                                        if not ok_arm:
                                            st.session_state[err_key] = f"🛑 {reason_arm}"
                                            st.rerun()
                                        st.session_state[err_key] = ""
                                        ora_n = now_it().strftime("%d/%m %H:%M:%S")
                                        lbl_ev = f"🎯 {side_txt.upper()} {trig_tipo_sel} @ {trig_px_val:.{dec}f} ({tf_lbl_sel})"
                                        memoria_attuale[nome] = {
                                            **base_mem,
                                            "attivo": False,
                                            "stato": "TRIGGER_ATTESA",
                                            "needs_manual_start": False,
                                            "trigger_start_attivo": True,
                                            "trigger_start_prezzo": trig_px_val,
                                            "trigger_start_direzione": dir_req,
                                            "trigger_start_tipo": trig_tipo_sel,
                                            "trigger_start_tf": tf_sel,
                                            "msg_manuale": lbl_ev,
                                            "storico_wip_trend": dati_salvati.get("storico_wip_trend", []) + [f"[{ora_n}] {lbl_ev}"],
                                        }
                                    else:
                                        if is_wkd:
                                            st.session_state[err_key] = "🛑 BLOCCATO: Impossibile avviare durante il Weekend (mercati chiusi). Riprova domenica dopo le 23:00."
                                            st.rerun()
                                        if is_roll:
                                            st.session_state[err_key] = "🛑 Avvio disabilitato fino alle 00:15."
                                            st.rerun()
                                        if is_kj_blk:
                                            cond_txt = "sotto la Kijun" if dir_req == "LONG" else "sopra la Kijun"
                                            req_txt = "sopra la Kijun" if dir_req == "LONG" else "sotto la Kijun"
                                            st.session_state[err_key] = f"🛑 BLOCCO KIJUN: Impossibile avviare {dir_req}! Il prezzo Live ({px_live:.{dec}f}) si trova {cond_txt} ({current_kj:.{dec}f}). Per andare {dir_req} il prezzo deve trovarsi {req_txt}."
                                            st.rerun()
                                        st.session_state[err_key] = ""
                                        memoria_attuale[nome] = {
                                            **base_mem,
                                            "attivo": True,
                                            "stato": "FLAT",
                                            "needs_manual_start": True,
                                            "trigger_start_attivo": False,
                                            "trigger_start_prezzo": None,
                                            "trigger_start_direzione": None,
                                            "trigger_start_tipo": None,
                                            "trigger_start_tf": None,
                                            "msg_manuale": "",
                                            "storico_wip_trend": [],
                                        }
                                    salva_memoria_trend(conto_selezionato, memoria_attuale)
                                    st.session_state.target_tab = "Trend"
                                    st.rerun()

                                c_btn1, c_btn2 = st.columns(2)
                                with c_btn1:
                                    if not is_operativo:
                                        help_l, dis_l = "Disabilitato: profilo Viewer non operativo.", True
                                    elif has_trigger_input:
                                        ok_l, reason_l = valida_armamento_trigger_trend("LONG", trig_tipo_sel, trig_px_val, px_live, kj_val=current_kj)
                                        if not ok_l:
                                            help_l, dis_l = reason_l, True
                                        else:
                                            cmp_l = "<=" if trig_tipo_sel == "LIMIT" else ">="
                                            help_l, dis_l = f"Programma BUY {trig_tipo_sel} live ({tf_badge}) al tocco Prezzo {cmp_l} {trig_px_val:.{dec}f} con Prezzo >= Kijun", False
                                    elif is_wkd:
                                        help_l, dis_l = "Bloccato durante il Weekend (mercati chiusi)", True
                                    elif is_roll:
                                        help_l, dis_l = "Avvio disabilitato fino alle 00:15.", True
                                    elif is_kj_long_bloccato:
                                        help_l, dis_l = f"Bloccato: Live ({px_live:.{dec}f}) < KJ ({current_kj:.{dec}f})", True
                                    else:
                                        help_l, dis_l = None, False

                                    btn_l_label = f"🎯 BUY {trig_tipo_sel}" if has_trigger_input else "🚀 AVVIA LONG"
                                    if st.button(btn_l_label, key=f"TL_{conto_selezionato}_{nome}", width="stretch", disabled=dis_l, help=help_l):
                                        _arma_o_avvia_trend("LONG", is_kj_long_bloccato)

                                with c_btn2:
                                    if not is_operativo:
                                        help_s, dis_s = "Disabilitato: profilo Viewer non operativo.", True
                                    elif has_trigger_input:
                                        ok_s, reason_s = valida_armamento_trigger_trend("SHORT", trig_tipo_sel, trig_px_val, px_live, kj_val=current_kj)
                                        if not ok_s:
                                            help_s, dis_s = reason_s, True
                                        else:
                                            cmp_s = ">=" if trig_tipo_sel == "LIMIT" else "<="
                                            help_s, dis_s = f"Programma SELL {trig_tipo_sel} live ({tf_badge}) al tocco Prezzo {cmp_s} {trig_px_val:.{dec}f} con Prezzo <= Kijun", False
                                    elif is_wkd:
                                        help_s, dis_s = "Bloccato durante il Weekend (mercati chiusi)", True
                                    elif is_roll:
                                        help_s, dis_s = "Avvio disabilitato fino alle 00:15.", True
                                    elif is_kj_short_bloccato:
                                        help_s, dis_s = f"Bloccato: Live ({px_live:.{dec}f}) > KJ ({current_kj:.{dec}f})", True
                                    else:
                                        help_s, dis_s = None, False

                                    btn_s_label = f"🎯 SELL {trig_tipo_sel}" if has_trigger_input else "🚀 AVVIA SHORT"
                                    if st.button(btn_s_label, key=f"TS_{conto_selezionato}_{nome}", width="stretch", disabled=dis_s, help=help_s):
                                        _arma_o_avvia_trend("SHORT", is_kj_short_bloccato)

                                dis_sync_t_btn = not is_operativo
                                help_sync_t_btn = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                                if st.button("⚖️ AVVIO MULTICONTO (Trend + Range)", key=f"SYNC_TREND_BTN_{conto_selezionato}_{nome}", use_container_width=True, disabled=dis_sync_t_btn, help=help_sync_t_btn):
                                    if not is_operativo:
                                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                        st.rerun()
                                    st.session_state[f"sync_trend_open_{nome}"] = True
                                    st.rerun()
                                
                                if st.session_state.get(f"sync_trend_open_{nome}", False):
                                    dialog_sync_start_trend(conto_selezionato, nome)
                        else:
                            c_stop, c_info = st.columns([1, 3], vertical_alignment="center")
                            with c_stop:
                                is_stop_dis = is_roll or is_wkd or (not is_operativo)
                                stop_help = "Disabilitato: profilo Viewer non operativo" if not is_operativo else ("Chiusura/STOP disabilitato fino alle 00:15." if is_roll else ("Chiusura/STOP disabilitato nel Weekend." if is_wkd else None))
                                if st.button("⏹️ STOP", key=f"TSTOP_{conto_selezionato}_{nome}", width="stretch", disabled=is_stop_dis, help=stop_help):
                                    if not is_operativo:
                                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                        st.rerun()
                                    if is_roll:
                                        st.session_state[err_key] = "🛑 Chiusura/STOP disabilitato fino alle 00:15."
                                        st.rerun()
                                    if is_wkd:
                                        st.session_state[err_key] = "🛑 Chiusura/STOP disabilitato durante il Weekend."
                                        st.rerun()
                                    st.session_state[err_key] = ""
                                    ora_str = now_it().strftime("%d/%m %H:%M:%S")
                                    ok_ig, msg_ig, closed_items = chiudi_posizioni_trend_su_ig(conto_selezionato, nome)
                                    storico = dati_salvati.get("storico_wip_trend", [])
                                    if ok_ig:
                                        pos_c_mem = dati_salvati.get("posizioni_core", [])
                                        pos_i_mem = dati_salvati.get("posizioni_incr", [])
                                        dec_it = CONFIG_STRUMENTI.get(nome, {}).get("decimali", 2)
                                        
                                        def _invia_ntfy_stop_trend(titolo_t: str, msg_t: str) -> None:
                                            try:
                                                env_p_t = os.path.join(conto_selezionato, ".env")
                                                if not os.path.exists(env_p_t):
                                                    env_p_t = ".env"
                                                topic_t = dotenv_values(env_p_t).get("NTFY_TOPIC")
                                                if not topic_t:
                                                    return
                                                try:
                                                    from Sistema.notifiche_manager import invia_notifica as invia_notifica_centralizzata
                                                    invia_notifica_centralizzata(
                                                        topic=topic_t,
                                                        titolo=titolo_t,
                                                        messaggio=msg_t,
                                                        tags="octagonal_sign",
                                                        prioritario=True,
                                                        prefisso_conto=conto_selezionato,
                                                    )
                                                except Exception:
                                                    t_now = now_it().strftime("%H:%M:%S")
                                                    requests.post(
                                                        f"https://ntfy.sh/{topic_t}",
                                                        data=f"[{t_now}] {msg_t}".encode("utf-8"),
                                                        headers={"Title": f"[{conto_selezionato}] {titolo_t}".encode("utf-8"), "Tags": "octagonal_sign"},
                                                        timeout=5,
                                                    )
                                            except Exception:
                                                pass

                                        tf_lbl_t = tf_map.get(dati_salvati.get("timeframe", "HOUR"), dati_salvati.get("timeframe", "H1"))
                                        if isinstance(closed_items, list) and closed_items:
                                            for it in closed_items:
                                                sz_it = it.get("size", 1)
                                                sz_int = int(sz_it) if sz_it == int(sz_it) else sz_it
                                                px_c = it.get("close_level", 0.0)
                                                px_c_f = float(px_c or 0.0)
                                                px_str = f" @ {px_c_f:.{dec_it}f}" if px_c_f > 0 else ""
                                                pnl_it = float(it.get("pnl_eur", 0.0) or 0.0)
                                                sign_p = "+" if pnl_it >= 0 else ""
                                                
                                                is_core = True
                                                if pos_c_mem and pos_i_mem:
                                                    core_sz = float(pos_c_mem[0].get("size", 1))
                                                    if abs(float(sz_it) - core_sz) > 1e-4:
                                                        is_core = False
                                                elif not pos_c_mem and pos_i_mem:
                                                    is_core = False
                                                
                                                label_tipo = "Core " if is_core else "Incr. "
                                                msg_stop = f"[{ora_str}] 🛑 STOP MANUALE {label_tipo}{px_str} [PnL: {sign_p}{pnl_it:.0f} €]"
                                                storico.append(msg_stop)
                                                try:
                                                    from trend_trades_manager import salva_trade_chiuso_trend
                                                    salva_trade_chiuso_trend(
                                                        conto=conto_selezionato,
                                                        trade_dict={
                                                            "time_close": now_it().strftime("%Y-%m-%d %H:%M:%S"),
                                                            "instrument": nome,
                                                            "direction": it.get("direction", "BUY" if direzione == "LONG" else "SELL"),
                                                            "contracts": float(sz_it),
                                                            "open_price": float(it.get("open_level", 0.0) or 0.0),
                                                            "close_price": px_c_f,
                                                            "pnl_eur": round(pnl_it, 2),
                                                            "deal_id": it.get("deal_id", "--"),
                                                            "reason": f"STOP MANUALE {label_tipo}".strip()
                                                        }
                                                    )
                                                except Exception:
                                                    pass
                                                scrivi_console_log(f"[{nome}] 🛑 STOP MANUALE: Chiusa posizione {label_tipo}{px_str} [PnL: {sign_p}{pnl_it:.0f} €]", conto=conto_selezionato)
                                                _invia_ntfy_stop_trend(
                                                    f"🛑 STOP MANUALE TREND: {nome} {tf_lbl_t}",
                                                    f"[{nome}] STOP MANUALE {label_tipo}({sz_int}c){px_str} [PnL: {sign_p}{pnl_it:.0f} €] ➡️ FLAT",
                                                )
                                        else:
                                            msg_stop = f"[{ora_str}] 🛑 STOP: Spento e chiuso su IG ({msg_ig})"
                                            storico.append(msg_stop)
                                            scrivi_console_log(f"[{nome}] 🛑 STOP MANUALE: Spento e chiuso su IG ({msg_ig})", conto=conto_selezionato)
                                            _invia_ntfy_stop_trend(
                                                f"🛑 STOP MANUALE TREND: {nome} {tf_lbl_t}",
                                                f"[{nome}] STOP MANUALE: Spento e chiuso su IG ({msg_ig}) ➡️ FLAT",
                                            )
                                        memoria_attuale[nome] = {
                                            **dati_salvati, 
                                            "attivo": False,
                                            "stato": "FLAT",
                                            "direzione": "",
                                            "posizioni_core": [],
                                            "posizioni_incr": [],
                                            "trailing_sl_core": None,
                                            "trailing_sl_incr": None,
                                            "needs_manual_start": False,
                                            "da_chiudere_a_riapertura": False,
                                            "storico_wip_trend": storico[-30:],
                                            "msg_manuale": "",
                                            **_AF_RESET_FIELDS,
                                            **_TREND_REF_RESET_FIELDS
                                        }
                                    else:
                                        storico.append(f"[{ora_str}] ⚠️ STOP Rifiutato su IG ({msg_ig}). Posizione in attesa di riapertura.")
                                        memoria_attuale[nome] = {
                                            **dati_salvati, 
                                            "attivo": False,
                                            "stato": "IN_ATTESA_CHIUSURA",
                                            "da_chiudere_a_riapertura": True,
                                            "needs_manual_start": False,
                                            "storico_wip_trend": storico[-30:],
                                            "msg_manuale": f"⚠️ Chiusura IG rifiutata ({msg_ig}). La posizione verrà liquidata automaticamente alla riapertura del mercato."
                                        }
                                    salva_memoria_trend(conto_selezionato, memoria_attuale)
                                    st.rerun()
                            with c_info:
                                tf_display = tf_map.get(tf_val, tf_val)
                                pos_c = dati_salvati.get("posizioni_core", [])
                                pos_i = dati_salvati.get("posizioni_incr", [])
                                if is_roll:
                                    st.warning(f"🌙 STOP disabilitato fino alle 00:15 | {direzione} ({tf_display})")
                                elif dati_salvati.get("da_chiudere_a_riapertura") or stato_corrente == "IN_ATTESA_CHIUSURA":
                                    st.error(f"🔴 STOP RICHIESTO (Mercato Sospeso/Chiuso) | Posizione {direzione} in attesa liquidazione")
                                elif direzione in ("LONG", "SHORT") and (pos_c or pos_i):
                                    st.success(f"🟢 ATTIVO TREND ({direzione}) | ({tf_display})")
                                elif dati_salvati.get("needs_manual_start", False):
                                    if is_roll:
                                        st.warning(f"🌙 IN ATTESA FINE ROLLOVER (00:15) | ({direzione})")
                                    elif is_wkd:
                                        st.warning(f"🏖️ IN ATTESA WEEKEND | ({direzione})")
                                    else:
                                        st.info(f"🚀 AVVIO IN CORSO ({direzione})...")
                                else:
                                    auto_suffix = " - AUTO" if auto_restart else ""
                                    st.warning(f"⏳ FLAT | ({tf_display}){auto_suffix}")
                        


                tutti_strumenti = ["AUD/NZD", "CAD/JPY", "CHF/JPY", "EUR/JPY", "GBP/JPY", "GBP/USD", "USD/CAD", "USD/CHF", "USD/JPY", "Spot Gold", "US 500 Cash"]
                for i in range(0, len(tutti_strumenti), 2):
                    c1, c2 = st.columns(2)
                    with c1:
                        crea_riquadro_trend(tutti_strumenti[i])
                    with c2:
                        if i + 1 < len(tutti_strumenti):
                            crea_riquadro_trend(tutti_strumenti[i+1])


            @st.fragment(run_every=15)
            def renderizza_sintesi_trend():
                memoria = carica_memoria_trend(conto_selezionato)
                stato_sys = leggi_stato_sistema(conto_selezionato)
                prezzi_live = stato_sys.get("prezzi_live", {})
            
                tutti_strumenti = ["AUD/NZD", "CAD/JPY", "CHF/JPY", "EUR/JPY", "GBP/JPY", "GBP/USD", "USD/CAD", "USD/CHF", "USD/JPY", "Spot Gold", "US 500 Cash"]
                strumenti_ordinati = sorted(tutti_strumenti, key=lambda x: (not memoria.get(x, {}).get("attivo", False), x))
            
                st.html("""
                <div style='display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 10px; margin-top: -15px; margin-bottom: 20px;'>
                    <div><h3 style='margin: 0; font-size: 1.6rem;'>📈 Sintesi Tnd</h3></div>
                </div>
                """)
            
                with st.container(border=True):
                    c1, c2, c3, c4 = st.columns([1.5, 3.5, 1.8, 3.2])
                    c1.markdown("<div style='color: #888; font-size: 0.85rem; font-weight: 700; text-transform: uppercase; margin-top: 5px; margin-bottom: -5px;'>Strumento</div>", unsafe_allow_html=True)
                    c2.markdown("<div style='color: #888; font-size: 0.85rem; font-weight: 700; text-transform: uppercase; margin-top: 5px; margin-bottom: -5px;'>Stato Trend</div>", unsafe_allow_html=True)
                    c3.markdown("<div style='color: #888; font-size: 0.85rem; font-weight: 700; text-transform: uppercase; margin-top: 5px; margin-bottom: -5px;'>LIVE</div>", unsafe_allow_html=True)
                    c4.markdown("<div style='color: #888; font-size: 0.85rem; font-weight: 700; text-transform: uppercase; margin-top: 5px; margin-bottom: -5px;'>Ultimo Evento</div>", unsafe_allow_html=True)
                    st.markdown("<hr style='margin-top: 15px; margin-bottom: 15px; border-top: 1px solid rgba(255, 255, 255, 0.1);'>", unsafe_allow_html=True)
                
                    for nome in strumenti_ordinati:
                        dati = memoria.get(nome, {})
                        stato = dati.get("stato", "FLAT")
                        is_attivo = dati.get("attivo", False)
                        dir_t = dati.get("direzione", "")
                        tf = dati.get("timeframe", "HOUR")
                        sz = dati.get("size", 1)
                        storico = dati.get("storico_wip_trend", [])
                        prezzo = prezzi_live.get(nome, "In aggiornamento...")
                    
                        posizioni_core = dati.get("posizioni_core", [])
                        posizioni_incr = dati.get("posizioni_incr", [])
                    
                        core_count = len(posizioni_core)
                        core_sz_tot = sum(float(c_p.get("size", 0) or 0) for c_p in posizioni_core)
                        core_entry = (sum(float(c_p.get("entry", 0) or 0) * float(c_p.get("size", 0) or 0) for c_p in posizioni_core) / core_sz_tot) if (core_count > 0 and core_sz_tot > 0) else 0
                    
                        incr_count = len(posizioni_incr)
                        incr_avg = sum(p.get("entry", 0) for p in posizioni_incr) / incr_count if incr_count > 0 else 0
                    
                        tipo_strat = dati.get("tipo_strategia", "TREND")
                    
                        # Colore e stile del pulsante Strumento WIP
                        if dati.get("trigger_start_attivo"):
                            bg_color_t = "#b45309" # Ambra per trigger armato
                            text_color_t = "white"
                        elif is_attivo and tipo_strat == "TREND":
                            if dir_t == "LONG":
                                bg_color_t = "#198754" # Verde
                            elif dir_t == "SHORT":
                                bg_color_t = "#dc3545" # Rosso
                            else:
                                bg_color_t = "#00BFFF" # Azzurro
                            text_color_t = "white"
                        elif is_attivo and tipo_strat == "RANGE":
                            bg_color_t = "#17a2b8"
                            text_color_t = "white"
                        else:
                            bg_color_t = "#495057"
                            text_color_t = "white"
                        
                        totale_wip_t = 0.0
                        if storico:
                            for riga in storico:
                                match = re.search(r"\[PnL:\s*([+-]?\d+(?:[\.,]\d+)?)\s*€\]", riga)
                                if match:
                                    totale_wip_t += float(match.group(1).replace(",", "."))
                    
                        segno_t = "+" if totale_wip_t > 0 else ""
                        col_tot_t = "#4ade80" if totale_wip_t > 0 else ("#ff6b6b" if totale_wip_t < 0 else "#aaa")
                        valore_tot_t_str = f"{segno_t}{totale_wip_t:.0f} €"
                    
                        # Calcolo PnL Live Core + Incrementi (derivante da Pfoglio)
                        c_conf = CONFIG_STRUMENTI.get(nome, {})
                        c_mult = c_conf.get("moltiplicatore", 1)
                        c_valore_punto = c_conf.get("valore_punto", 1)
                        c_valuta = c_conf.get("valuta", "USD")
                        c_rate = get_eur_rate(c_valuta, prezzi_live)
                        c_epic = c_conf.get("epic")
                    
                        pnl_live_trend = 0.0
                        has_live_pos = False
                    
                        pos_live_all = st.session_state.get("live_pos_data", [])
                        if pos_live_all and c_epic:
                            for p in pos_live_all:
                                if p.get('market', {}).get('epic') == c_epic:
                                    sz_p = float(p.get('position', {}).get('size', 0))
                                    lvl_p = float(p.get('position', {}).get('level', 0))
                                    dir_p = p.get('position', {}).get('direction')
                                    if isinstance(prezzo, (int, float)):
                                        pts = (prezzo - lvl_p)/c_mult if dir_p == 'BUY' else (lvl_p - prezzo)/c_mult
                                        pnl_live_trend += (pts * sz_p * c_valore_punto * c_rate)
                                        has_live_pos = True
                                    
                        if not has_live_pos and isinstance(prezzo, (int, float)):
                            for cp in posizioni_core:
                                sz_p = float(cp.get("size", 0))
                                lvl_p = float(cp.get("entry", 0))
                                dir_p = cp.get("direction", dir_t)
                                pts = (prezzo - lvl_p)/c_mult if dir_p == 'LONG' else (lvl_p - prezzo)/c_mult
                                pnl_live_trend += (pts * sz_p * c_valore_punto * c_rate)
                                has_live_pos = True
                            for ip in posizioni_incr:
                                sz_p = float(ip.get("size", 0))
                                lvl_p = float(ip.get("entry", 0))
                                dir_p = ip.get("direction", dir_t)
                                pts = (prezzo - lvl_p)/c_mult if dir_p == 'LONG' else (lvl_p - prezzo)/c_mult
                                pnl_live_trend += (pts * sz_p * c_valore_punto * c_rate)
                                has_live_pos = True
                            
                        if has_live_pos:
                            segno_live = "+" if pnl_live_trend > 0 else ""
                            # Verde erba (#00E676) o Rosso salmone (#FA8072)
                            col_live = "#00E676" if pnl_live_trend >= 0 else "#FA8072"
                            valore_live_str = f"{segno_live}{pnl_live_trend:.0f} €"
                        else:
                            col_live = "#888888"
                            valore_live_str = "0 €"
                    
                        html_tot_wip_t = f"""<div style='font-size: 0.70rem; color: #bbb; margin-top: 0px; margin-bottom: 3px; padding-left: 2px; line-height: 1.15; white-space: nowrap;'>
    <div>Live: <b style='color: {col_live};'>{valore_live_str}</b></div>
    <div>Totale: <b style='color: {col_tot_t};'>{valore_tot_t_str}</b></div>
    </div>"""

                        marker_class_t = f"btn-trend-{nome.replace('/', '').replace(' ', '')}"
                        css_marker_t = f"""<style>
                        div[data-testid="stHorizontalBlock"]:has(.{marker_class_t}) {{
                            margin-bottom: -15px !important;
                        }}
                        div[data-testid="stColumn"]:has(.{marker_class_t}) {{
                            margin-top: -22px !important;
                        }}
                        div[data-testid="stColumn"]:has(.{marker_class_t}) div[data-testid="stButton"] > button {{
                            background-color: {bg_color_t} !important; border-color: {bg_color_t} !important; color: {text_color_t} !important;
                        }}
                        </style>"""

                        c1, c2, c3, c4 = st.columns([1.5, 3.5, 1.8, 3.2], vertical_alignment="center")
                        with c1:
                            st.markdown(f"<span class='{marker_class_t}'></span>{css_marker_t}", unsafe_allow_html=True)
                            st.markdown(html_tot_wip_t, unsafe_allow_html=True)
                            if st.button(nome, key=f"wip_trend_{conto_selezionato}_{nome}", type="primary", use_container_width=True):
                                mostra_diario_wip_trend(nome, storico, conto=conto_selezionato)
                    
                        if is_attivo and tipo_strat == "TREND":
                            tf_map = {"MINUTE_5": "M5", "MINUTE_10": "M10", "HOUR": "H1", "HOUR_4": "H4", "DAY": "D"}
                            tf_display = tf_map.get(tf, tf)
                            if dir_t in ("LONG", "SHORT") and core_count > 0:
                                color = "#198754" if dir_t == "LONG" else "#dc3545"
                                bg_c = "rgba(40,167,69,0.15)" if dir_t == "LONG" else "rgba(220,53,69,0.15)"
                                dec = CONFIG_STRUMENTI.get(nome, {}).get("decimali", 5)
                                core_sz_val = core_sz_tot if core_sz_tot > 0 else sz
                                ora_core_str = ""
                                core_tick = posizioni_core[0].get("ticket")
                                if pos_live_all and c_epic:
                                    for p in pos_live_all:
                                        if p.get('market', {}).get('epic') == c_epic:
                                            p_deal = p.get('position', {}).get('dealId')
                                            if (core_tick and p_deal == core_tick) or not core_tick:
                                                raw_d = p.get('position', {}).get('createdDateUTC') or p.get('position', {}).get('createdDate') or ""
                                                if raw_d:
                                                    try:
                                                        clean_d = raw_d.split('.')[0].replace("Z", "")
                                                        dt_u = datetime.strptime(clean_d, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
                                                        ora_core_str = f" ({dt_u.astimezone(TZ_ITALIA).strftime('%d/%m %H:%M')})"
                                                    except Exception:
                                                        pass
                                                break
                                str_core = f"Core: {core_sz_val:g}@{core_entry:.{dec}f}{ora_core_str}" + (" [Sonda]" if dati.get("af_probe_active") else "")
                                inc_att_synth = dati.get("incrementi_attivi", True)
                                if incr_count > 0:
                                    str_incr = f" | Incr: {incr_count} @ {incr_avg:.{dec}f}" + ("" if inc_att_synth else " (Nuovi OFF)")
                                else:
                                    str_incr = " | Incr: 0" if inc_att_synth else " | Incr: OFF"
                                c2.markdown(
                                    f"<div style='font-size: 0.72rem; color: #ccc; margin-top: 0px; margin-bottom: 3px; line-height: 1.15; white-space: nowrap;'>"
                                    f"<span style='color: #eee; font-weight: 600;'>{str_core}</span><span style='color: #aaa;'>{str_incr}</span>"
                                    f"</div>"
                                    f"<div style='display: flex; align-items: center;'>"
                                    f"<span style='background-color: {bg_c}; color: {color}; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 0.85rem; white-space: nowrap;'>⚡ {dir_t} ({tf_display})</span>"
                                    f"</div>",
                                    unsafe_allow_html=True
                                )
                            elif dati.get("needs_manual_start", False):
                                if is_rollover_active():
                                    c2.markdown(f"<div style='display: flex; align-items: center; gap: 8px;'><span style='background-color: rgba(255,152,0,0.15); color: #ff9800; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 0.85rem; white-space: nowrap;'>🌙 IN ATTESA ROLLOVER ({dir_t})</span><span style='color:#bbb; font-size:0.8rem; white-space: nowrap;'>Attesa fine Rollover 00:15...</span></div>", unsafe_allow_html=True)
                                elif is_weekend_active():
                                    c2.markdown(f"<div style='display: flex; align-items: center; gap: 8px;'><span style='background-color: rgba(255,152,0,0.15); color: #ff9800; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 0.85rem; white-space: nowrap;'>🏖️ IN ATTESA WEEKEND ({dir_t})</span><span style='color:#bbb; font-size:0.8rem; white-space: nowrap;'>Mercati chiusi...</span></div>", unsafe_allow_html=True)
                                else:
                                    c2.markdown(f"<div style='display: flex; align-items: center; gap: 8px;'><span style='background-color: rgba(13,110,253,0.15); color: #0d6efd; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 0.85rem; white-space: nowrap;'>🚀 AVVIO ({dir_t})</span><span style='color:#bbb; font-size:0.8rem; white-space: nowrap;'>Esecuzione a mercato...</span></div>", unsafe_allow_html=True)
                            else:
                                auto_tag_s = " - AUTO" if dati.get("auto_restart", False) else ""
                                c2.markdown(f"<div style='display: flex; align-items: center; gap: 8px;'><span style='background-color: rgba(255,193,7,0.15); color: #ffc107; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 0.85rem; white-space: nowrap;'>⏳ FLAT ({tf_display}){auto_tag_s}</span></div>", unsafe_allow_html=True)
                        elif is_attivo and tipo_strat == "RANGE":
                            c2.markdown("<span style='background-color: rgba(23, 162, 184, 0.1); color: #17a2b8; padding: 4px 8px; border-radius: 4px; font-weight: bold;'>🛡️ IN RANGE</span>", unsafe_allow_html=True)
                        else:
                            if dati.get("trigger_start_attivo"):
                                tr_p_s = float(dati.get("trigger_start_prezzo", 0.0) or 0.0)
                                tr_d_s = dati.get("trigger_start_direzione", "")
                                tr_tipo_s = str(dati.get("trigger_start_tipo", "STOP") or "STOP").upper()
                                if tr_tipo_s not in ("STOP", "LIMIT"):
                                    tr_tipo_s = "STOP"
                                side_s = "BUY" if tr_d_s == "LONG" else "SELL"
                                tf_raw_s = dati.get("trigger_start_tf", tf)
                                tf_map_s = {"MINUTE_5": "M5", "MINUTE_10": "M10", "HOUR": "H1", "HOUR_4": "H4", "DAY": "D"}
                                tf_lbl_s = tf_map_s.get(tf_raw_s, tf_raw_s)
                                dec_s = CONFIG_STRUMENTI.get(nome, {}).get("decimali", 5)
                                c2.markdown(f"<div style='display: flex; align-items: center; gap: 8px;'><span style='background-color: rgba(234, 179, 8, 0.15); color: #fde047; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 0.85rem; white-space: nowrap;'>🎯 {side_s} {tr_tipo_s} ({tf_lbl_s})</span><span style='color:#fef08a; font-size:0.8rem; white-space: nowrap;'>Attesa @ {tr_p_s:.{dec_s}f}</span></div>", unsafe_allow_html=True)
                            else:
                                c2.markdown("<span style='background-color: rgba(108,117,125,0.1); color: #adb5bd; padding: 4px 8px; border-radius: 4px; font-weight: bold;'>⏸️ SPENTO</span>", unsafe_allow_html=True)
                        
                        c3.markdown(f"<div style='height: 32px; display: flex; align-items: center;'><span style='display: inline-block; min-width: 80px; width: auto; white-space: nowrap; text-align: center; font-family: monospace; font-size: 1.1rem; color: #FFD700; letter-spacing: 0.5px; border: 1px solid rgba(255, 215, 0, 0.5); padding: 3px 8px; border-radius: 5px; background-color: rgba(255, 215, 0, 0.08);'>{prezzo}</span></div>", unsafe_allow_html=True)
                    
                        ultimo_evento_raw = storico[-1] if storico else "Nessun evento registrato in questo ciclo."
                        ultimo_evento = formatta_ultimo_evento_sintesi(ultimo_evento_raw, dati, nome)
                        c4.markdown(f"<div style='font-size: 0.85rem; color: white; line-height: 1.3; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden;'>{ultimo_evento}</div>", unsafe_allow_html=True)
                        st.markdown("<div style='margin-bottom: 12px;'></div>", unsafe_allow_html=True)



            @st.fragment(run_every=15)
            def renderizza_sintesi_operazioni_trend():
                from trend_trades_manager import carica_trades_trend, azzera_trades_trend, TUTTI_STRUMENTI_TREND
                trades = carica_trades_trend(conto_selezionato)

                st.html("""
                <div style='display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 10px; margin-top: -15px; margin-bottom: 20px;'>
                    <div><h3 style='margin: 0; font-size: 1.6rem;'>📜 Sintesi Operazioni Trend</h3></div>
                </div>
                """)

                # Stili CSS per KPI e tabella
                st.html("""
                <style>
                .kpi-card-trend {
                    background: #111827; border: 1px solid #1f2937; border-radius: 8px; padding: 12px; text-align: center;
                }
                .kpi-title-trend { font-size: 0.75rem; color: #94a3b8; font-weight: 600; text-transform: uppercase; margin-bottom: 4px; }
                .kpi-val-trend { font-size: 1.45rem; font-weight: 700; }
                .kpi-sub-trend { font-size: 0.70rem; margin-top: 3px; }
                .table-dark-trend {
                    width: 100%; border-collapse: collapse; font-size: 0.78rem;
                }
                .table-dark-trend th { background-color: #1e293b; color: #94a3b8; padding: 6px 8px; text-align: left; font-size: 0.72rem; }
                .table-dark-trend td { padding: 6px 8px; border-bottom: 1px solid #334155; }
                </style>
                """)

                tot_pnl = sum(float(t.get("pnl_eur", 0.0) or 0.0) for t in trades)
                tot_trades = len(trades)
                n_win = len([t for t in trades if float(t.get("pnl_eur", 0.0) or 0.0) > 0])
                n_loss = len([t for t in trades if float(t.get("pnl_eur", 0.0) or 0.0) < 0])
                wr = (n_win / tot_trades * 100.0) if tot_trades > 0 else 0.0
                pnl_medio = (tot_pnl / tot_trades) if tot_trades > 0 else 0.0

                col_tot = "#22c55e" if tot_pnl > 0 else ("#ef4444" if tot_pnl < 0 else "#94a3b8")
                sign_tot = "+" if tot_pnl > 0 else ""
                col_avg = "#22c55e" if pnl_medio > 0 else ("#ef4444" if pnl_medio < 0 else "#94a3b8")
                sign_avg = "+" if pnl_medio > 0 else ""

                k1, k2, k3, k4 = st.columns(4)
                with k1:
                    st.markdown(f"""
                    <div class='kpi-card-trend'>
                        <div class='kpi-title-trend'>P&L Totale Chiuso Trend</div>
                        <div class='kpi-val-trend' style='color: {col_tot};'>{sign_tot}{tot_pnl:,.2f} €</div>
                        <div class='kpi-sub-trend' style='color: #cbd5e1;'>Somma operazioni chiuse</div>
                    </div>
                    """, unsafe_allow_html=True)
                with k2:
                    st.markdown(f"""
                    <div class='kpi-card-trend'>
                        <div class='kpi-title-trend'>Operazioni Chiuse</div>
                        <div class='kpi-val-trend' style='color: #f8fafc;'>{tot_trades}</div>
                        <div class='kpi-sub-trend' style='color: #94a3b8;'>Storico totale registrato</div>
                    </div>
                    """, unsafe_allow_html=True)
                with k3:
                    st.markdown(f"""
                    <div class='kpi-card-trend'>
                        <div class='kpi-title-trend'>Win Rate</div>
                        <div class='kpi-val-trend' style='color: {'#22c55e' if wr >= 50 else '#ef4444'};'>{wr:.1f}%</div>
                        <div class='kpi-sub-trend' style='color: #94a3b8;'>🟢 {n_win} W | 🔴 {n_loss} L</div>
                    </div>
                    """, unsafe_allow_html=True)
                with k4:
                    st.markdown(f"""
                    <div class='kpi-card-trend'>
                        <div class='kpi-title-trend'>P&L Medio per Trade</div>
                        <div class='kpi-val-trend' style='color: {col_avg};'>{sign_avg}{pnl_medio:,.2f} €</div>
                        <div class='kpi-sub-trend' style='color: #94a3b8;'>Media per operazione</div>
                    </div>
                    """, unsafe_allow_html=True)

                st.markdown("<div style='margin-bottom: 14px;'></div>", unsafe_allow_html=True)

                def _badge_strumento(strum):
                    s = str(strum).upper()
                    if "GOLD" in s:
                        return f"<span style='color: #FFD700; font-weight: 700;'>🪙 {strum}</span>"
                    elif "US 500" in s or "SPTRD" in s or "US500" in s:
                        return f"<span style='color: #38bdf8; font-weight: 700;'>📈 {strum}</span>"
                    elif "CHF/JPY" in s or "CHFJPY" in s:
                        return f"<span style='color: #c084fc; font-weight: 700;'>🇯🇵 {strum}</span>"
                    elif any(k in s for k in ("GBP/JPY", "EUR/JPY", "CAD/JPY", "USD/JPY")):
                        return f"<span style='color: #c084fc; font-weight: 700;'>🇯🇵 {strum}</span>"
                    elif "GBP/USD" in s:
                        return f"<span style='color: #60a5fa; font-weight: 700;'>🇬🇧 {strum}</span>"
                    elif "AUD/NZD" in s:
                        return f"<span style='color: #34d399; font-weight: 700;'>🇦🇺 {strum}</span>"
                    else:
                        return f"<span style='color: #94a3b8; font-weight: 700;'>📈 {strum}</span>"

                def _render_trades_table_trend(trade_list, empty_msg):
                    if not trade_list:
                        st.info(empty_msg)
                        return

                    # Raggruppa i giorni per alternare arancione e azzurro a giorni alterni
                    unique_days = []
                    for t in trade_list:
                        tc = str(t.get("time_close", "")).strip()
                        day = tc.split(" ")[0] if " " in tc else (tc[:10] if len(tc) >= 10 else tc)
                        if day and day != "--" and day not in unique_days:
                            unique_days.append(day)
                    day_color_map = {day: ("#fb923c" if idx % 2 == 0 else "#38bdf8") for idx, day in enumerate(unique_days)}

                    rows = []
                    for t in trade_list:
                        tc = str(t.get("time_close", "--")).strip()
                        day = tc.split(" ")[0] if " " in tc else (tc[:10] if len(tc) >= 10 else tc)
                        date_color = day_color_map.get(day, "#38bdf8")

                        pnl = float(t.get("pnl_eur", 0.0) or 0.0)
                        col_p = "#22c55e" if pnl > 0 else ("#ef4444" if pnl < 0 else "#94a3b8")
                        sign = "+" if pnl > 0 else ""
                        direction = str(t.get("direction", "--")).upper()
                        d_col = "#22c55e" if direction in ("LONG", "BUY") else ("#ef4444" if direction in ("SHORT", "SELL") else "#94a3b8")
                        inst_name = t.get("instrument", "--")
                        inst_badge = _badge_strumento(inst_name)
                        dec = CONFIG_STRUMENTI.get(inst_name, {}).get("decimali", 2)

                        op_px = float(t.get("open_price", 0.0) or 0.0)
                        cl_px = float(t.get("close_price", 0.0) or 0.0)
                        op_str = f"{op_px:.{dec}f}" if op_px > 0 else "--"
                        cl_str = f"{cl_px:.{dec}f}" if cl_px > 0 else "--"

                        c_val = float(t.get("contracts", 1.0))
                        c_str = f"{int(c_val)}c" if c_val.is_integer() else f"{c_val:g}c"

                        rows.append(
                            f"<tr>"
                            f"<td style='white-space: nowrap; color: {date_color}; font-weight: 600;'>{tc}</td>"
                            f"<td style='white-space: nowrap;'>{inst_badge}</td>"
                            f"<td style='text-align: center; color: {d_col}; font-weight: 700;'>{direction}</td>"
                            f"<td style='text-align: center;'>{c_str}</td>"
                            f"<td style='text-align: right;'>{op_str}</td>"
                            f"<td style='text-align: right;'>{cl_str}</td>"
                            f"<td style='text-align: right; color: {col_p}; font-weight: 700;'>{sign}{pnl:,.2f} €</td>"
                            f"<td style='color: #cbd5e1; font-size: 0.72rem;'>{t.get('reason', '--')}</td>"
                            f"</tr>"
                        )

                    st.markdown(f"""
                    <table class='table-dark-trend'>
                        <thead>
                            <tr>
                                <th>Data/Ora Chiusura</th>
                                <th>Strumento</th>
                                <th style='text-align: center;'>Direzione</th>
                                <th style='text-align: center;'>Contratti</th>
                                <th style='text-align: right;'>Open</th>
                                <th style='text-align: right;'>Close</th>
                                <th style='text-align: right;'>P&L Netto</th>
                                <th>Motivo Uscita</th>
                            </tr>
                        </thead>
                        <tbody>{''.join(rows)}</tbody>
                    </table>
                    """, unsafe_allow_html=True)

                strum_con_trade = []
                for s in TUTTI_STRUMENTI_TREND:
                    n_strum = len([t for t in trades if t.get("instrument") == s])
                    if n_strum > 0:
                        strum_con_trade.append(s)

                tab_titles = [f"📜 Tutti i Trade ({len(trades)})"]
                for s in strum_con_trade:
                    n_s = len([t for t in trades if t.get("instrument") == s])
                    tab_titles.append(f"{s} ({n_s})")

                if tab_titles:
                    sub_tabs = st.tabs(tab_titles)
                    with sub_tabs[0]:
                        _render_trades_table_trend(trades, "Nessuna operazione registrata in Trend.")
                    for idx, s in enumerate(strum_con_trade):
                        with sub_tabs[idx + 1]:
                            t_filtered = [t for t in trades if t.get("instrument") == s]
                            _render_trades_table_trend(t_filtered, f"Nessuna operazione registrata per {s}.")

                with st.expander("⚙️ Gestione Archivio Operazioni Trend"):
                    help_clear_trades = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                    if st.button("🗑️ Azzera Archivio Operazioni Trend", key=f"btn_clear_trend_trades_{conto_selezionato}", disabled=(not is_operativo), help=help_clear_trades):
                        if not is_operativo:
                            st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                            st.rerun()
                        azzera_trades_trend(conto_selezionato)
                        st.success("Archivio operazioni Trend azzerato!")
                        st.rerun()

            sub_tnd_op, sub_tnd_sin_strum, sub_tnd_sin_op = st.tabs(["⚡ Operatività", "📋 Sintesi Strumenti", "📜 Sintesi Operazioni"])
            with sub_tnd_op:
                renderizza_dati_trend()
            with sub_tnd_sin_strum:
                renderizza_sintesi_trend()
            with sub_tnd_sin_op:
                renderizza_sintesi_operazioni_trend()

    if tab_operativa is not None:
        with tab_operativa:

            @st.fragment(run_every=15)
            def renderizza_dati_live():
                memoria_attuale = carica_memoria(conto_selezionato) 
                stato = leggi_stato_sistema(conto_selezionato)
                distanze_minime = stato.get("distanze_minime", {})
                prezzi_live = stato.get("prezzi_live", {})
                prezzi_bid_ask = stato.get("prezzi_bid_ask", {})
            
                col_titolo_main, col_btn_restart = st.columns([4, 1.4])
                with col_titolo_main:
                    st.markdown("<h1 style='color: #FFD700; margin-top: -15px; white-space: nowrap;'>⚙️ Dashboard Trading Range</h1>", unsafe_allow_html=True)
                with col_btn_restart:
                    st.write("") 
                    help_rst = "Disabilitato: profilo Viewer non operativo" if not is_operativo else f"Riavvia il pod/motore dedicato esclusivamente al conto {conto_selezionato}"
                    if st.button(f"🚀 Riavvia {conto_selezionato}", help=help_rst, width="stretch", key=f"RESTART_{conto_selezionato}", disabled=(not is_operativo)):
                        if not is_operativo:
                            st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                            st.rerun()
                        with st.spinner(f"Riavvio motore {conto_selezionato} in corso..."):
                            ok, msg = riavvia_deployment_motore(conto_selezionato)
                            if ok:
                                st.success(f"✅ {msg}")
                                time.sleep(1.5)
                            else:
                                st.error(f"❌ {msg}")
                        st.rerun()

                try:
                    dd_num_op = float(stato.get('drawdown', '0'))
                    dd_col_op = "#09ab3b" if dd_num_op > 0 else ("#ef4444" if dd_num_op < 0 else "white")
                except:
                    dd_col_op = "white"

                with st.container(border=True):
                    c_bal1, c_bal2, c_bal3, c_bal4 = st.columns(4)
                    c_bal1.markdown(f"<div style='font-size: 0.9rem; color: #aaa; font-weight: 600; margin-bottom: -5px;'>CAPITALE TOTALE</div><div style='font-size: 1.4rem; font-weight: bold; color: #FFD700;'>{formatta_eur(stato.get('saldo', '0'))} EUR</div>", unsafe_allow_html=True)
                    c_bal2.markdown(f"<div style='font-size: 0.9rem; color: #aaa; font-weight: 600; margin-bottom: -5px;'>CAPITALE DISPONIBILE</div><div style='font-size: 1.4rem; font-weight: bold; color: #4ade80;'>{formatta_eur(stato.get('disponibile', '0'))} EUR</div>", unsafe_allow_html=True)
                    c_bal3.markdown(f"<div style='font-size: 0.9rem; color: #aaa; font-weight: 600; margin-bottom: -5px;'>MARGINE UTILIZZATO</div><div style='font-size: 1.4rem; font-weight: bold; color: #ef4444;'>{formatta_eur(stato.get('margine', '0'))} EUR</div>", unsafe_allow_html=True)
                    c_bal4.markdown(f"<div style='font-size: 0.9rem; color: #aaa; font-weight: 600; margin-bottom: -5px;'>DRAWDOWN (P/L)</div><div style='font-size: 1.4rem; font-weight: bold; color: {dd_col_op};'>{formatta_eur(stato.get('drawdown', '0'))} EUR</div>", unsafe_allow_html=True)
                    if stato.get('messaggio'):
                        st.caption(stato.get('messaggio', ''))

                st.markdown("---")

                def crea_riquadro_strumento(nome, tipo, tp_default, opp_default, dts_default, size_default=4):
                    with st.container(border=True):
                        dati_salvati = memoria_attuale.get(nome, {})
                        tipo_strategia = dati_salvati.get("tipo_strategia", "RANGE")
                        if tipo_strategia == "TREND":
                            stato_corrente = "IN_ATTESA"
                            stato_attivo = False
                            direzione = ""
                        else:
                            stato_corrente = dati_salvati.get("stato", "IN_ATTESA")
                            stato_attivo = dati_salvati.get("attivo", False)
                            direzione = dati_salvati.get("direzione", "")
                        modalita_manuale = dati_salvati.get("modalita_manuale", False)
                        is_sospeso_wk = dati_salvati.get("sospeso_weekend", False) and stato_attivo
                        is_sosp_rollover = dati_salvati.get("sospeso_rollover", False) and stato_attivo
                        msg_weekend = dati_salvati.get("msg_weekend", "")
                        msg_manuale = dati_salvati.get("msg_manuale", "")
                        errore_avvio, errore_ripristino = dati_salvati.get("errore_avvio", False), dati_salvati.get("errore_ripristino", False)
                        stato_corrente_disp = stato_corrente.replace("OverGain", "OG").replace("OverLoss", "OL")
                    
                        if not stato_attivo:
                            has_custom = dati_salvati.get("custom_override", False)
                            if has_custom and dati_salvati.get("tp") and dati_salvati.get("tp") >= 80:
                                tp_val = dati_salvati.get("tp")
                                opp_val = dati_salvati.get("opp", int(round(tp_val / 4.0)))
                                dts_val = dati_salvati.get("dts", int(round(tp_val / 8.0)))
                            else:
                                tp_val = tp_default
                                opp_val = opp_default
                                dts_val = dts_default
                        else:
                            tp_val = dati_salvati.get("tp", tp_default)
                            opp_val = dati_salvati.get("opp", opp_default)
                            dts_val = dati_salvati.get("dts", dts_default)

                        min_impostato = min(opp_val, dts_val, tp_val / 4)
                        min_richiesto_ig = distanze_minime.get(nome, 0)
                        is_distanza_pericolosa = min_richiesto_ig > 0 and min_impostato <= min_richiesto_ig

                        col_titolo, col_salva, col_pulisci = st.columns([2.7, 0.9, 1.2], vertical_alignment="center")
                        with col_titolo:
                            badge = "🟢 <b>[ Auto ]</b>" if not modalita_manuale else "🟠 <b>[ Manuale ]</b>"
                            titolo_html = formatta_titolo_con_bandiere_orizzontale(nome, badge)
                            st.markdown(titolo_html, unsafe_allow_html=True)
                            prezzi_ba = prezzi_bid_ask.get(nome, {})
                            bid_ask_str = f"Bid: <span style='color:#ff4b4b;'>{prezzi_ba.get('bid', '-')}</span> | Ask: <span style='color:#09ab3b;'>{prezzi_ba.get('ask', '-')}</span>" if prezzi_ba else "<span style='color: #666;'>In aggiornamento...</span>"
                            st.markdown(f"<div style='font-size: 0.8rem; color: #888; margin-top: -2px; margin-bottom: 5px;'>{tipo} &nbsp;•&nbsp; {bid_ask_str}</div>", unsafe_allow_html=True)
                        
                        with col_salva:
                            help_save_range = "Disabilitato: profilo Viewer non operativo" if not is_operativo else "Conferma e salva TP, OPP, DTS e Size"
                            if st.button("💾 Salva", key=f"SAVE_{conto_selezionato}_{nome}", help=help_save_range, disabled=(not is_operativo), width="stretch"):
                                memoria_attuale[nome] = {
                                    **dati_salvati, 
                                    "tp": st.session_state.get(f"{conto_selezionato}_{nome}_tp", tp_val), 
                                    "opp": st.session_state.get(f"{conto_selezionato}_{nome}_opp", opp_val), 
                                    "dts": st.session_state.get(f"{conto_selezionato}_{nome}_dts", dts_val), 
                                    "size": st.session_state.get(f"{conto_selezionato}_{nome}_size", dati_salvati.get("size", size_default)),
                                    "custom_override": True,
                                    "errore_avvio": False, "errore_ripristino": False, "msg_manuale": ""
                                }
                                salva_memoria(conto_selezionato, memoria_attuale)
                                st.rerun() 
                            
                        with col_pulisci:
                            help_cln = "Disabilitato: profilo Viewer non operativo" if not is_operativo else "Forza pulizia su IG e resetta a zero"
                            if st.button("🧹 Pulisci DB", key=f"CLN_{conto_selezionato}_{nome}", help=help_cln, width="stretch", disabled=(not is_operativo)):
                                if not is_operativo:
                                    st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                    st.rerun()
                                memoria_attuale[nome] = {**dati_salvati, "comando_reset": True, "custom_override": False, "errore_avvio": False, "errore_ripristino": False, "msg_manuale": ""}
                                salva_memoria(conto_selezionato, memoria_attuale)
                                st.rerun()
                    
                        if errore_avvio: st.error("🛑 **AVVIO BLOCCATO:** IG ha rifiutato la griglia.")
                        elif errore_ripristino: st.error("🛑 **RIPRISTINO BLOCCATO:** 4 tentativi falliti. Passaggio in **MANUALE**.")
                        elif is_distanza_pericolosa: st.markdown(f"<div style='background-color: rgba(239, 68, 68, 0.15); border-left: 3px solid #ef4444; padding: 8px 12px; border-radius: 4px; font-size: 0.82rem; color: #fca5a5; margin-bottom: 15px;'>⚠️ <b>ATTENZIONE:</b> Stop Minimo IG: <b>{min_richiesto_ig} pt</b>. Impostato: <b>{min_impostato} pt</b>.</div>", unsafe_allow_html=True)
                        else: st.caption(f"📏 Distanza richiesta da IG: **{min_richiesto_ig} pt** | Minimo Griglia: **{min_impostato} pt**")
                    
                        candele_d1 = carica_candele_locali_dash(conto_selezionato, nome, "DAY")
                        atr_d1_val = calcola_atr_da_candele_dash(candele_d1, periods=21)
                        if atr_d1_val is not None:
                            mult_r = CONFIG_STRUMENTI.get(nome, {}).get("moltiplicatore", 0.0001)
                            atr_d1_pips = int(round(atr_d1_val / mult_r))
                            unita_r = "pt" if nome in ["Spot Gold", "US 500 Cash"] else "pip"
                            st.markdown(f"<div style='font-size: 0.82rem; color: #888; margin-top: 1px; margin-bottom: 3px;'>📊 <span style='color: #FFA500; font-weight: 600;'>ATR(21) Live: {atr_d1_pips} {unita_r}</span> ➡️ <span style='color: #FFA500; font-weight: 600;'>TP Live: {tp_default}</span> (OPP: {opp_default} | DTS: {dts_default})</div>", unsafe_allow_html=True)

                        margine_u = CONFIG_STRUMENTI.get(nome, {}).get("margine_unitario", "N/D")
                        if margine_u != "N/D":
                            st.caption(f"🛡️ Margine (Size=1): **{margine_u}€**")

                        if msg_weekend: st.error(f"🛑 {msg_weekend}")
                        if msg_manuale: st.error(msg_manuale)
                    
                        alert_falso = dati_salvati.get("alert_falso_allarme")
                        if alert_falso:
                            st.error(f"🛑 **{alert_falso}**")
                            if st.button("✅ OK, Ho capito", key=f"ACK_{conto_selezionato}_{nome}", disabled=(not is_operativo)):
                                memoria_attuale[nome] = {**dati_salvati, "alert_falso_allarme": ""}
                                salva_memoria(conto_selezionato, memoria_attuale)
                                st.rerun()
                    
                        c_in1, c_in2 = st.columns(2)
                        with c_in1: tp = st.number_input("TP", value=int(tp_val), min_value=80, step=20, format="%d", key=f"{conto_selezionato}_{nome}_tp", disabled=(not is_operativo))
                        with c_in2: opp = st.number_input("OPP", value=int(opp_val), min_value=1, step=5, format="%d", key=f"{conto_selezionato}_{nome}_opp", disabled=(not is_operativo))
                        
                        c_in3, c_in4 = st.columns(2)
                        with c_in3: dts = st.number_input("DTS", value=int(dts_val), min_value=1, step=5, format="%d", key=f"{conto_selezionato}_{nome}_dts", disabled=(not is_operativo))
                        with c_in4: size = st.number_input("Size", value=int(dati_salvati.get("size", size_default)), min_value=1, step=1, format="%d", key=f"{conto_selezionato}_{nome}_size", disabled=(not is_operativo))
                    
                        if is_sospeso_wk:
                            st.warning("🌴 **MACCHINA IN SOSPENSIONE WEEKEND.** Le funzioni generali sono bloccate per proteggere la memoria. Clicca Riprendi per sbloccare la console e piazzare i Satelliti.")
                            help_wk_r = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                            if st.button("▶️ RIPRENDI", key=f"WK_{conto_selezionato}_{nome}", width="stretch", disabled=(not is_operativo), help=help_wk_r):
                                if not is_operativo:
                                    st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                    st.rerun()
                                memoria_attuale[nome] = {**dati_salvati, "comando_riprendi": True, "comando_weekend": False, "msg_weekend": "", "tp": tp, "opp": opp, "dts": dts, "size": size, "errore_avvio": False, "errore_ripristino": False, "msg_manuale": ""}
                                salva_memoria(conto_selezionato, memoria_attuale)
                                st.rerun()
                        elif modalita_manuale:
                            st.warning("⚠️ STRUMENTO IN MANUALE. Gestiscilo su IG.")
                            col_m1, col_m2 = st.columns(2, vertical_alignment="center")
                            with col_m1:
                                help_riatt = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                                if st.button("🛰️ RIATTIVA AUTO (Fase 2)", key=f"RIATT_{conto_selezionato}_{nome}", width="stretch", disabled=(not is_operativo), help=help_riatt):
                                    if not is_operativo:
                                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                        st.rerun()
                                    memoria_attuale[nome] = {**dati_salvati, "comando_riattiva_fase2": True, "msg_manuale": "", "sospeso_weekend": False}
                                    salva_memoria(conto_selezionato, memoria_attuale)
                                    st.rerun()
                            with col_m2:
                                help_res = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                                if st.button("🔄 Restart Fase 1", key=f"RES_{conto_selezionato}_{nome}", width="stretch", disabled=(not is_operativo), help=help_res):
                                    if not is_operativo:
                                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                        st.rerun()
                                    memoria_attuale[nome] = {"attivo": False, "direzione": "", "tp": tp, "opp": opp, "dts": dts, "size": size, "stato": "IN_ATTESA", "modalita_manuale": False, "comando_manuale": False, "errore_avvio": False, "errore_ripristino": False, "msg_manuale": ""}
                                    salva_memoria(conto_selezionato, memoria_attuale)
                                    st.rerun()
                        elif not stato_attivo:
                            msg_err = dati_salvati.get("msg_manuale") or ("Errore avvio" if dati_salvati.get("errore_avvio") else ("Errore ripristino" if dati_salvati.get("errore_ripristino") else ""))
                            if msg_err:
                                st.error(f"🛑 **Allarme/Sospensione Rilevata:** {msg_err}")
                                help_rst_err = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                                if st.button("🗑️ RICONOSCI & RESETTA ALLARME", key=f"RST_ERR_{conto_selezionato}_{nome}", width="stretch", disabled=(not is_operativo), help=help_rst_err):
                                    if not is_operativo:
                                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                        st.rerun()
                                    memoria_attuale[nome] = {**dati_salvati, "msg_manuale": "", "errore_avvio": False, "errore_ripristino": False, "alert_falso_allarme": False}
                                    salva_memoria(conto_selezionato, memoria_attuale)
                                    st.rerun()
                            is_roll_r = is_rollover_active()
                            is_wkd_r = is_weekend_active()

                            if is_roll_r:
                                st.warning("🌙 Avvio disabilitato fino alle 00:15.")
                            elif is_wkd_r:
                                st.info("🏖️ **Mercati Chiusi (Weekend):** Avvio disabilitato fino alla riapertura.")

                            dis_btn_range = is_roll_r or is_wkd_r or (not is_operativo)
                            help_range = "Disabilitato: profilo Viewer non operativo." if not is_operativo else ("Avvio disabilitato fino alle 00:15." if is_roll_r else ("Avvio disabilitato durante il Weekend (mercati chiusi)." if is_wkd_r else None))

                            col_l, col_s = st.columns(2)
                            with col_l:
                                if st.button("🚀AVVIA LONG", key=f"L_{conto_selezionato}_{nome}", width="stretch", disabled=dis_btn_range, help=help_range):
                                    if not is_operativo:
                                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                        st.rerun()
                                    if is_roll_r:
                                        st.error("🛑 Avvio disabilitato fino alle 00:15.")
                                        st.rerun()
                                    if is_wkd_r:
                                        st.error("🛑 Avvio disabilitato durante il Weekend.")
                                        st.rerun()
                                    memoria_attuale[nome] = {"attivo": True, "direzione": "LONG", "tp": tp, "opp": opp, "dts": dts, "size": size, "stato": "IN_ATTESA", "storico_wip": [], "errore_avvio": False, "errore_ripristino": False, "comando_manuale": False, "msg_manuale": "", "tipo_strategia": "RANGE"}
                                    salva_memoria(conto_selezionato, memoria_attuale)
                                    st.rerun()
                            with col_s:
                                if st.button("🚀AVVIA SHORT", key=f"S_{conto_selezionato}_{nome}", width="stretch", disabled=dis_btn_range, help=help_range):
                                    if not is_operativo:
                                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                        st.rerun()
                                    if is_roll_r:
                                        st.error("🛑 Avvio disabilitato fino alle 00:15.")
                                        st.rerun()
                                    if is_wkd_r:
                                        st.error("🛑 Avvio disabilitato durante il Weekend.")
                                        st.rerun()
                                    memoria_attuale[nome] = {"attivo": True, "direzione": "SHORT", "tp": tp, "opp": opp, "dts": dts, "size": size, "stato": "IN_ATTESA", "storico_wip": [], "errore_avvio": False, "errore_ripristino": False, "comando_manuale": False, "msg_manuale": "", "tipo_strategia": "RANGE"}
                                    salva_memoria(conto_selezionato, memoria_attuale)
                                    st.rerun()
                            if st.button("⚖️ AVVIO SINCRONO MULTICONTO", key=f"SYNC_BTN_{conto_selezionato}_{nome}", use_container_width=True, disabled=dis_btn_range, help=help_range):
                                if not is_operativo:
                                    st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                    st.rerun()
                                st.session_state[f"sync_open_{nome}"] = True
                                st.rerun()
                            
                            if st.session_state.get(f"sync_open_{nome}", False):
                                dialog_sync_start(conto_selezionato, nome)
                        else:
                            c_stop, c_man, c_wk, c_sync = st.columns([1.7, 2.3, 2.3, 1.7], vertical_alignment="center")
                            with c_stop:
                                help_stop_r = "Disabilitato: profilo Viewer non operativo" if not is_operativo else "Chiude tutto e resetta a zero"
                                if st.button("⏹️ STOP", key=f"STOP_{conto_selezionato}_{nome}", help=help_stop_r, disabled=(not is_operativo), width="stretch"):
                                    if not is_operativo:
                                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                        st.rerun()
                                    pl = prezzi_live.get(nome, "")
                                    vecchio_wip = dati_salvati.get("storico_wip", [])
                                    vecchio_wip.append(f"[{now_it().strftime('%d/%m %H:%M:%S')}] 🛑 Tasto STOP premuto. Macchinetta spenta.")
                                    memoria_attuale[nome] = {**dati_salvati, "attivo": False, "direzione": "", "stato": "IN_ATTESA", "kill_switch": True, "sospeso_weekend": False, "tp": tp, "opp": opp, "dts": dts, "size": size, "storico_wip": vecchio_wip, "errore_avvio": False, "errore_ripristino": False, "comando_manuale": False, "msg_manuale": "", "tipo_strategia": "RANGE"}
                                    salva_memoria(conto_selezionato, memoria_attuale)
                                    st.rerun()
                            with c_man:
                                if st.button("👤 MANUALE", key=f"MAN_{conto_selezionato}_{nome}", width="stretch", disabled=(not is_operativo), help="Disabilitato: profilo Viewer non operativo" if not is_operativo else None):
                                    if not is_operativo:
                                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                        st.rerun()
                                    memoria_attuale[nome] = {**dati_salvati, "comando_manuale": True, "errore_avvio": False, "errore_ripristino": False, "msg_manuale": ""}
                                    salva_memoria(conto_selezionato, memoria_attuale)
                                    st.rerun()
                            with c_wk:
                                if "FASE_2" in stato_corrente:
                                    if st.button("🌴 WEEKEND", key=f"WK_{conto_selezionato}_{nome}", width="stretch", disabled=(not is_operativo), help="Disabilitato: profilo Viewer non operativo" if not is_operativo else None):
                                        if not is_operativo:
                                            st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                            st.rerun()
                                        memoria_attuale[nome] = {**dati_salvati, "comando_weekend": True, "msg_weekend": "", "tp": tp, "opp": opp, "dts": dts, "size": size, "errore_avvio": False, "errore_ripristino": False, "msg_manuale": ""}
                                        salva_memoria(conto_selezionato, memoria_attuale)
                                        st.rerun()
                                elif is_sosp_rollover:
                                    st.warning("🌙 ROLLOVER")
                                else:
                                    st.success("✔️ OK")
                            with c_sync:
                                help_sync_r = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                                if st.button("🔄 SYNC", key=f"SYNC_{conto_selezionato}_{nome}", width="stretch", disabled=(not is_operativo), help=help_sync_r):
                                    dialog_sync(conto_selezionato, nome)

                        if not modalita_manuale:
                            if stato_attivo:
                                if is_sospeso_wk: st.warning(f"🌴 IN PAUSA WEEKEND ({direzione}) | In attesa di ripresa")
                                elif is_sosp_rollover: st.warning(f"🌙 IN PAUSA ROLLOVER ({direzione}) | In attesa delle 00:15")
                                elif stato_corrente == "FASE_2_STANDBY": st.markdown("<div style='background-color: #FFD700; color: #000000; padding: 10px; border-radius: 6px; font-weight: bold; margin-bottom: 1rem;'>⏳ IN ATTESA DI RIENTRO | Motore in Stand-By</div>", unsafe_allow_html=True)
                                else: st.success(f"🟢 ATTIVO ({direzione}) | Motore: {stato_corrente_disp}")
                            else: st.error(f"🔴 SPENTO | Motore: {stato_corrente_disp}")

                tutti_strumenti = ["AUD/NZD", "CAD/JPY", "CHF/JPY", "EUR/JPY", "GBP/JPY", "GBP/USD", "USD/CAD", "USD/CHF", "USD/JPY", "Spot Gold", "US 500 Cash"]
                for i in range(0, len(tutti_strumenti), 2):
                    c1, c2 = st.columns(2)
                    with c1:
                        def_r1 = calcola_default_range_da_atr_dash(conto_selezionato, tutti_strumenti[i])
                        crea_riquadro_strumento(tutti_strumenti[i], "Asset" if tutti_strumenti[i] in ["Spot Gold", "US 500 Cash"] else "Forex Mini", *def_r1, 4)
                    with c2:
                        if i + 1 < len(tutti_strumenti):
                            def_r2 = calcola_default_range_da_atr_dash(conto_selezionato, tutti_strumenti[i+1])
                            crea_riquadro_strumento(tutti_strumenti[i+1], "Asset" if tutti_strumenti[i+1] in ["Spot Gold", "US 500 Cash"] else "Forex Mini", *def_r2, 4)


            @st.fragment(run_every=15)
            def renderizza_sintesi():
                memoria = carica_memoria(conto_selezionato)
                stato_sys = leggi_stato_sistema(conto_selezionato)
                prezzi_live = stato_sys.get("prezzi_live", {})
            
                motore_attivo = False
                path_stato = os.path.join(conto_selezionato, STATO_SISTEMA)
                if os.path.exists(path_stato):
                    if (time.time() - os.path.getmtime(path_stato)) < TIMEOUT_STATO_SISTEMA_SEC: motore_attivo = True
            
                badge_motore = "🟢 Connesso" if motore_attivo else "🔴 Offline"
                saldo_val = formatta_eur(stato_sys.get('saldo', '0'))
                dd_val = formatta_eur(stato_sys.get('drawdown', '0'))
            
                try:
                    color_dd = "#ff4b4b" if float(stato_sys.get('drawdown', '0')) < 0 else ("#09ab3b" if float(stato_sys.get('drawdown', '0')) > 0 else "inherit")
                except: color_dd = "inherit"

                ultima_operazione_testo = ""
                path_storico = os.path.join(conto_selezionato, "storico_operazioni.csv")
                try:
                    if os.path.exists(path_storico):
                        with open(path_storico, "r", encoding="utf-8") as f:
                            last_line = None
                            for riga in f:
                                if riga.strip(): last_line = riga
                            if last_line and not last_line.startswith("Data,"):
                                parti = last_line.strip().split(",")
                                if len(parti) >= 4:
                                    dt, strum, fase, pnl = parti[0], parti[1], parti[2], float(parti[3])
                                    try:
                                        dt_obj = datetime.strptime(dt, "%Y-%m-%d %H:%M:%S")
                                        dt_fmt = dt_obj.strftime("%d/%m %H:%M")
                                    except:
                                        dt_fmt = dt
                                    segno = "+" if pnl > 0 else ""
                                    col_pnl = "#09ab3b" if pnl > 0 else "#ff4b4b"
                                    ultima_operazione_testo = f"<div style='font-size: 1rem; color: #FFD700; margin-top: 5px; font-weight: 500;'>⏱️ Ultima Op: <b>{strum}</b> - {fase} ({dt_fmt}) | <span style='color:{col_pnl}; font-weight:bold;'>{segno}{pnl:.0f} €</span></div>"
                except Exception:
                    pass

                st.html(f"""
                <div style='display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 10px; margin-top: -15px; margin-bottom: 20px;'>
                    <div>
                        <h3 style='margin: 0; font-size: 1.6rem;'>📋 Sintesi Trading Range</h3>
                        {ultima_operazione_testo}
                    </div>
                    <div style='font-size: 1.05rem; font-weight: 500; display: flex; gap: 20px; align-items: center;'>
                        <span><span style='color: #888;'>Saldo:</span> {saldo_val} €</span>
                        <span><span style='color: #888;'>P/L:</span> <span style='color: {color_dd};'>{dd_val} €</span></span>
                    </div>
                </div>
                """)
            
                with st.container(border=True):
                    c1, c2, c3, c4 = st.columns([1.5, 3.5, 1.8, 3.2])
                    c1.markdown("<div style='color: #888; font-size: 0.85rem; font-weight: 700; text-transform: uppercase; margin-top: 5px; margin-bottom: -5px;'>Strumento (WIP)</div>", unsafe_allow_html=True)
                    c2.markdown("<div style='color: #888; font-size: 0.85rem; font-weight: 700; text-transform: uppercase; margin-top: 5px; margin-bottom: -5px;'>Fase Attuale</div>", unsafe_allow_html=True)
                    c3.markdown("<div style='color: #888; font-size: 0.85rem; font-weight: 700; text-transform: uppercase; margin-top: 5px; margin-bottom: -5px;'>LIVE</div>", unsafe_allow_html=True)
                    c4.markdown("<div style='color: #888; font-size: 0.85rem; font-weight: 700; text-transform: uppercase; margin-top: 5px; margin-bottom: -5px;'>Ultimo Evento</div>", unsafe_allow_html=True)
                    st.markdown("<hr style='margin-top: 15px; margin-bottom: 15px; border-top: 1px solid rgba(255, 255, 255, 0.1);'>", unsafe_allow_html=True)
                
                    tutti_strumenti = ["AUD/NZD", "CAD/JPY", "CHF/JPY", "EUR/JPY", "GBP/JPY", "GBP/USD", "USD/CAD", "USD/CHF", "USD/JPY", "Spot Gold", "US 500 Cash"]
                    strumenti_ordinati = sorted(tutti_strumenti, key=lambda x: (not memoria.get(x, {}).get("attivo", False), x))
                
                    for nome in strumenti_ordinati:
                        dati = memoria.get(nome, {})
                        tipo_strategia = dati.get("tipo_strategia", "RANGE")
                        if tipo_strategia == "TREND":
                            stato = "IN_ATTESA"
                            is_attivo = False
                        else:
                            stato = dati.get("stato", "IN_ATTESA")
                            is_attivo = dati.get("attivo", False)
                        storico = dati.get("storico_wip", [])
                        prezzo = prezzi_live.get(nome, "In aggiornamento...")
                        spia = ""
                        stato_display = stato.replace("OverGain", "OG").replace("OverLoss", "OL")
                    
                        if is_attivo and isinstance(prezzo, (int, float)):
                            mult = 1 if nome in ["Spot Gold", "US 500 Cash", "Ethereum"] else (0.01 if "JPY" in nome else 0.0001)
                            if stato == "FASE_1 + Micro":
                                dir_core = dati.get("direzione")
                                base = dati.get("prezzo_base")
                                tp = dati.get("tp", 50)
                                if dir_core and base is not None:
                                    stato_display = f"FASE_1 + Micro ({'SHORT' if dir_core == 'LONG' else 'LONG'})"
                                    spia = " 🟢" if (prezzo < base + (tp/4)*mult if dir_core == 'LONG' else prezzo > base - (tp/4)*mult) else " 🔴"
                            elif stato == "FASE_2_TICKET1":
                                t_dir, t_entry = dati.get("ticket1_dir"), dati.get("ticket1_entry", dati.get("ticket1_base")) 
                                if t_dir and t_entry is not None:
                                    spia = " 🟢" if (prezzo > t_entry if t_dir == "BUY" else prezzo < t_entry) else " 🔴"
                            elif stato in ["FASE_2_SATELLITE_OG", "FASE_2_SATELLITE_OL"]:
                                s_dir, s_base = dati.get("sat_dir"), dati.get("sat_price")
                                if s_dir and s_base is not None:
                                    spia = " 🟢" if (prezzo > s_base if s_dir == "BUY" else prezzo < s_base) else " 🔴"
                            elif stato == "FASE_3 + Ultima":
                                f3_dir, f3_base = dati.get("fase3_dir"), dati.get("fase3_current_base")
                                if f3_dir and f3_base is not None:
                                    spia = " 🟢" if (prezzo < f3_base + (dati.get("tp", 50)/4)*mult if f3_dir == "BUY" else prezzo > f3_base - (dati.get("tp", 50)/4)*mult) else " 🔴"
                            elif stato == "FASE_2_SATELLITI":
                                pos_live = st.session_state.get("live_pos_data", [])
                                c = CONFIG_STRUMENTI.get(nome, {})
                                if c and c.get("epic"):
                                    s_core = float(dati.get("size", 4))
                                    s_mezzo = max(1.0, s_core / 2)
                                    t_epic = c.get("epic")
                                    for p in pos_live:
                                        if p['market']['epic'] == t_epic and float(p['position']['size']) == s_mezzo:
                                            p_dir = p['position']['direction']
                                            p_level = float(p['position']['level'])
                                            spia = " 🟢" if (prezzo > p_level if p_dir == "BUY" else prezzo < p_level) else " 🔴"
                                            break
                    
                        if dati.get("ticket2_active"):
                            stato_display += " [+ Ticket2]"

                        if is_attivo:
                            if tipo_strategia == "TREND":
                                stato_visivo = f"<span style='background-color: rgba(0, 191, 255, 0.15); color: #00BFFF; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 0.82rem;'>📈 IN TREND</span>"
                            else:
                                stato_visivo = f"<span style='background-color: rgba(40, 167, 69, 0.15); color: #09ab3b; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 0.82rem;'>⚡ ATTIVA ({stato_display}{spia})</span>"
                                if stato == "FASE_2_STANDBY":
                                    stato_visivo = f"<span style='background-color: #FFD700; color: #000000; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 0.82rem;'>⏳ STANDBY (Attesa Rientro)</span>"
                        else:
                            if stato == "MANUALE":
                                stato_visivo = f"<span style='background-color: rgba(220, 53, 69, 0.15); color: #ff4b4b; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 0.82rem;'>⚠️ MANUALE</span>"
                            else:
                                stato_visivo = f"<span style='background-color: rgba(108, 117, 125, 0.15); color: #adb5bd; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 0.82rem;'>⏸️ IN ATTESA</span>"
                    
                        has_anomalia = bool(dati.get("alert_falso_allarme") or dati.get("errore_avvio") or dati.get("errore_ripristino") or dati.get("msg_manuale"))
                    
                        if has_anomalia:
                            bg_color = "#FFC107" # Giallo
                            text_color = "black"
                        elif is_attivo and tipo_strategia == "RANGE":
                            bg_color = "#198754" # Verde
                            text_color = "white"
                        elif is_attivo and tipo_strategia == "TREND":
                            bg_color = "#00BFFF" # Azzurro
                            text_color = "white"
                        else:
                            bg_color = "#495057" # Grigio scuro
                            text_color = "white"
                        
                        if not is_attivo or stato == "IN_ATTESA":
                            html_tot_wip = "<div style='font-size: 0.71rem; color: #888; margin-top: 0px; margin-bottom: -10px; padding-left: 2px; line-height: 1.1; white-space: nowrap;'>Totale: <b style='color: #888;'>WIP</b></div>"
                        else:
                            totale_wip = 0.0
                            if storico:
                                for riga in storico:
                                    match = re.search(r"\[Parziale:\s*([+-]?\d+(?:[\.,]\d+)?)\s*€\]", riga)
                                    if match:
                                        totale_wip += float(match.group(1).replace(",", "."))
                        
                            segno_wip = "+" if totale_wip > 0 else ""
                            col_tot_wip = "#4ade80" if totale_wip > 0 else ("#ff6b6b" if totale_wip < 0 else "#aaa")
                            valore_tot_str = f"{segno_wip}{totale_wip:.2f} €".replace(".", ",")
                            html_tot_wip = f"<div style='font-size: 0.71rem; color: #bbb; margin-top: 0px; margin-bottom: -10px; padding-left: 2px; line-height: 1.1; white-space: nowrap;'>Totale: <b style='color: {col_tot_wip};'>{valore_tot_str}</b></div>"

                        marker_class = f"btn-marker-{nome.replace('/', '').replace(' ', '')}"
                        css_marker = f"""<style>
                        div[data-testid="stHorizontalBlock"]:has(.{marker_class}) {{
                            margin-bottom: -15px !important;
                        }}
                        div[data-testid="stColumn"]:has(.{marker_class}) div[data-testid="stButton"] > button {{
                            background-color: {bg_color} !important; border-color: {bg_color} !important; color: {text_color} !important;
                        }}
                        </style>"""
                    
                        c1, c2, c3, c4 = st.columns([1.5, 3.5, 1.8, 3.2], vertical_alignment="center")
                        with c1:
                            st.markdown(f"<span class='{marker_class}'></span>{css_marker}", unsafe_allow_html=True)
                            st.markdown(html_tot_wip, unsafe_allow_html=True)
                            if st.button(nome, key=f"wip_{conto_selezionato}_{nome}", type="primary", use_container_width=True):
                                mostra_diario_wip(nome, storico, conto=conto_selezionato)
                    
                        c2.markdown(f"<div style='height: 32px; display: flex; align-items: center;'>{stato_visivo}</div>", unsafe_allow_html=True)
                    
                        if has_anomalia:
                            btn_label = "🚨 Visto Emergenza" if (dati.get("errore_avvio") or dati.get("errore_ripristino") or (dati.get("msg_manuale") and ("Fallit" in str(dati.get("msg_manuale")) or "Emergenza" in str(dati.get("msg_manuale")) or "Rifiuto" in str(dati.get("msg_manuale"))))) else "👁️ Visto Anomalia"
                            if c2.button(btn_label, key=f"ack_all_{conto_selezionato}_{nome}"):
                                p = carica_memoria(conto_selezionato)
                                if nome in p:
                                    p[nome].pop("alert_falso_allarme", None)
                                    p[nome]["errore_ripristino"] = False
                                    p[nome]["errore_avvio"] = False
                                    p[nome]["msg_manuale"] = ""
                                    salva_memoria(conto_selezionato, p)
                                    st.rerun()
                            
                        c3.markdown(f"<div style='height: 32px; display: flex; align-items: center;'><span style='display: inline-block; min-width: 80px; width: auto; white-space: nowrap; text-align: center; font-family: monospace; font-size: 1.1rem; color: #FFD700; letter-spacing: 0.5px; border: 1px solid rgba(255, 215, 0, 0.5); padding: 3px 8px; border-radius: 5px; background-color: rgba(255, 215, 0, 0.08);'>{prezzo}</span></div>", unsafe_allow_html=True)
                        ultimo_evento_raw = storico[-1] if storico else "Nessun evento registrato in questo ciclo."
                        ultimo_evento = formatta_ultimo_evento_sintesi(ultimo_evento_raw, dati, nome)
                        c4.markdown(f"<div style='font-size: 0.85rem; color: white; line-height: 1.3; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden;'>{ultimo_evento}</div>", unsafe_allow_html=True)
                        st.markdown("<div style='margin-bottom: 12px;'></div>", unsafe_allow_html=True)
                    


            sub_rng_op, sub_rng_sin = st.tabs(["⚡ Operatività", "📋 Sintesi"])
            with sub_rng_op:
                renderizza_dati_live()
            with sub_rng_sin:
                renderizza_sintesi()


    if tab_goldfinger is not None:
        with tab_goldfinger:
            sub_gf, sub_gr = st.tabs(["🏆 Goldfinger", "⚡ Goldrush"])
            with sub_gf:
                try:
                    import goldfinger_tab
                    goldfinger_tab.renderizza_tab_goldfinger(conto=conto_selezionato)
                except Exception as e_gf:
                    st.error(f"Errore caricamento Goldfinger: {e_gf}")
            with sub_gr:
                try:
                    import goldrush_tab
                    goldrush_tab.renderizza_tab_goldrush(conto=conto_selezionato)
                except Exception as e_gr:
                    st.error(f"Errore caricamento Goldrush: {e_gr}")

    if tab_oneshot is not None:
        with tab_oneshot:
            try:
                import oneshot_tab
                oneshot_tab.renderizza_tab_oneshot(conto_selezionato, is_operativo=is_operativo)
            except Exception as e_os:
                st.error(f"Errore caricamento OneShot: {e_os}")

    if tab_ombra is not None:
        with tab_ombra:
            @st.fragment(run_every=15)
            def renderizza_tab_ombra():
                from macchinetta_trend.ombra_manager import (
                    CONTI_OMBRA_ABILITATI,
                    carica_ombra,
                    salva_ombra,
                    crea_operazione_ombra,
                    aggiorna_operazione_ombra,
                    chiudi_ombra_su_storico,
                    elimina_operazione_attiva_ombra,
                    azzera_database_ombra,
                    elimina_storico_ombra,
                    calcola_pnl_eur_ombra,
                    calcola_pnl_storico_pfoglio,
                    calcola_margine_ombra,
                    calcola_tk_kj_locali_ombra,
                )

                if conto_selezionato not in CONTI_OMBRA_ABILITATI:
                    st.warning("La sezione Ombra è disponibile esclusivamente sui conti DEMO.")
                    return

                st.markdown("<h2 style='text-align: center; color: #C084FC;'>👤 Gestione Trend Ombra (Demo Isolata)</h2>", unsafe_allow_html=True)
                st.markdown(
                    f"<p style='text-align: center; color: #9CA3AF; font-size: 0.88rem;'>"
                    f"Conto attivo: <b>{conto_selezionato}</b> — Simulazione live Trend (KJ55 / TK21) senza interazioni IG.</p>",
                    unsafe_allow_html=True,
                )

                stato_sys = leggi_stato_sistema(conto_selezionato) or {}
                prezzi_live = stato_sys.get("prezzi_live", {})
                ombra_data = carica_ombra(conto_selezionato)
                attive = ombra_data.get("attive", {})
                chiuse = ombra_data.get("chiuse", [])

                # Calcolo KPI complessivi Ombra (solo interni alla scheda)
                tot_margine_ombra = 0.0
                tot_pnl_live_ombra = 0.0
                dettagli_attive = {}

                for oid, camp in attive.items():
                    nome = camp.get("nome", "")
                    live_px = prezzi_live.get(nome)
                    ref_px = float(live_px) if live_px is not None else float(camp.get("entry_price", 0) or 0)
                    direz = camp.get("direzione", "LONG")
                    sz_core = float(camp.get("size", 0) or 0)
                    entry_core = float(camp.get("entry_price", 0) or 0)

                    pnl_core_eur = calcola_pnl_eur_ombra(
                        nome, direz, entry_core, ref_px, sz_core,
                        prezzi_live, CONFIG_STRUMENTI, get_eur_rate
                    )

                    pnl_inc_float = 0.0
                    incr_rows = []
                    for inc in camp.get("posizioni_incr", []):
                        inc_entry = float(inc.get("entry", 0) or 0)
                        inc_sz = float(inc.get("size", 0) or 0)
                        inc_dir = inc.get("direction", direz)
                        inc_pnl = calcola_pnl_eur_ombra(
                            nome, inc_dir, inc_entry, ref_px, inc_sz,
                            prezzi_live, CONFIG_STRUMENTI, get_eur_rate
                        )
                        pnl_inc_float += inc_pnl
                        incr_rows.append({**inc, "pnl_eur": inc_pnl})

                    pnl_inc_real = float(camp.get("pnl_realizzato_inc_eur", 0) or 0)
                    pnl_tot_live_camp = round(pnl_core_eur + pnl_inc_float, 2)
                    pnl_tot_camp = round(pnl_core_eur + pnl_inc_float + pnl_inc_real, 2)
                    marg_camp = calcola_margine_ombra(camp, CONFIG_STRUMENTI)

                    tot_margine_ombra += marg_camp
                    tot_pnl_live_ombra += pnl_tot_live_camp

                    dettagli_attive[oid] = {
                        "live_px": live_px,
                        "ref_px": ref_px,
                        "pnl_core_eur": round(pnl_core_eur, 2),
                        "pnl_inc_float_eur": round(pnl_inc_float, 2),
                        "pnl_inc_real_eur": round(pnl_inc_real, 2),
                        "pnl_tot_eur": pnl_tot_camp,
                        "margine_eur": round(marg_camp, 2),
                        "incr_rows": incr_rows,
                    }

                tot_pnl_storico_chiuse = calcola_pnl_storico_pfoglio(chiuse)
                tot_pnl_inc_realizzate_attive = sum(float(det.get("pnl_inc_real_eur", 0) or 0) for det in dettagli_attive.values())
                tot_pnl_cumulato = round(tot_pnl_storico_chiuse + tot_pnl_inc_realizzate_attive, 2)

                sub_om_pf, sub_om_ins, sub_om_mod, sub_om_del, sub_om_reset, sub_om_hist = st.tabs([
                    "💼 Pfoglio", "➕ Inserimento", "✏️ Modifica", "🗑️ Cancella", "🧨 Azzera Database", "📜 Storico"
                ])

                with sub_om_pf:
                    tot_pnl_totale_ombra = round(tot_pnl_live_ombra + tot_pnl_cumulato, 2)
                    col_kpi_live = "#00E676" if tot_pnl_live_ombra > 0 else ("#FA8072" if tot_pnl_live_ombra < 0 else "#9CA3AF")
                    col_kpi_cumulato = "#00E676" if tot_pnl_cumulato > 0 else ("#FA8072" if tot_pnl_cumulato < 0 else "#9CA3AF")
                    col_kpi_totale = "#00E676" if tot_pnl_totale_ombra > 0 else ("#FA8072" if tot_pnl_totale_ombra < 0 else "#9CA3AF")

                    k1, k2, k3, k4, k5 = st.columns(5)
                    with k1:
                        st.markdown(
                            f"<div style='text-align:center;'>"
                            f"<div style='font-size:0.74rem; color:#9CA3AF; margin-bottom:2px;'>👤 Campagne Ombra Attive</div>"
                            f"<div style='font-size:1.15rem; font-weight:600; color:#fff;'>{len(attive)}</div>"
                            f"</div>",
                            unsafe_allow_html=True,
                        )
                    with k2:
                        st.markdown(
                            f"<div style='text-align:center;'>"
                            f"<div style='font-size:0.74rem; color:#9CA3AF; margin-bottom:2px;'>🏦 Margine Ombra Utilizzato</div>"
                            f"<div style='font-size:1.15rem; font-weight:600; color:#FFD700;'>{formatta_eur(tot_margine_ombra)} €</div>"
                            f"</div>",
                            unsafe_allow_html=True,
                        )
                    with k3:
                        st.markdown(
                            f"<div style='text-align:center;'>"
                            f"<div style='font-size:0.74rem; color:#9CA3AF; margin-bottom:2px;'>💹 P/L Live</div>"
                            f"<div style='font-size:1.15rem; font-weight:600; color:{col_kpi_live};'>{'+' if tot_pnl_live_ombra > 0 else ''}{formatta_eur(tot_pnl_live_ombra)} €</div>"
                            f"</div>",
                            unsafe_allow_html=True,
                        )
                    with k4:
                        st.markdown(
                            f"<div style='text-align:center;'>"
                            f"<div style='font-size:0.74rem; color:#9CA3AF; margin-bottom:2px;'>📜 P/L Cumulato</div>"
                            f"<div style='font-size:1.15rem; font-weight:600; color:{col_kpi_cumulato};'>{'+' if tot_pnl_cumulato > 0 else ''}{formatta_eur(tot_pnl_cumulato)} €</div>"
                            f"</div>",
                            unsafe_allow_html=True,
                        )
                    with k5:
                        st.markdown(
                            f"<div style='text-align:center;'>"
                            f"<div style='font-size:0.74rem; color:#9CA3AF; margin-bottom:2px;'>💰 P/L Totale</div>"
                            f"<div style='font-size:1.15rem; font-weight:600; color:{col_kpi_totale};'>{'+' if tot_pnl_totale_ombra > 0 else ''}{formatta_eur(tot_pnl_totale_ombra)} €</div>"
                            f"</div>",
                            unsafe_allow_html=True,
                        )

                    st.markdown("<hr style='margin-top:6px; margin-bottom:10px; border-top:1px solid rgba(255,255,255,0.12);'>", unsafe_allow_html=True)

                    # Tabella riassuntiva compatta per righe e colonne delle Campagne Ombra Attive
                    if not attive:
                        st.info("Nessuna operazione Ombra attiva al momento su questo conto Demo.")
                    else:
                        try:
                            radar_om_d, _ = carica_radar_trend_dash(conto_selezionato)
                        except Exception:
                            radar_om_d = {}
                        st.markdown("<div style='margin-top: 8px;'></div>", unsafe_allow_html=True)
                        ch1, ch2, ch3, ch4, ch5, ch6, ch7, ch8 = st.columns(
                            [1.8, 1.2, 1.2, 1.2, 1.2, 1.7, 1.5, 1.2], vertical_alignment="center"
                        )
                        with ch1: st.markdown("<b style='color:#888; font-size:0.76rem;'>STRUMENTO / TF</b>", unsafe_allow_html=True)
                        with ch2: st.markdown("<b style='color:#888; font-size:0.76rem;'>DATA / ORA</b>", unsafe_allow_html=True)
                        with ch3: st.markdown("<b style='color:#888; font-size:0.76rem;'>DIR / SIZE</b>", unsafe_allow_html=True)
                        with ch4: st.markdown("<b style='color:#888; font-size:0.76rem;'>APERTURA</b>", unsafe_allow_html=True)
                        with ch5: st.markdown("<b style='color:#888; font-size:0.76rem;'>ULTIMO</b>", unsafe_allow_html=True)
                        with ch6: st.markdown("<b style='color:#888; font-size:0.76rem;'>KJ55 / TK21</b>", unsafe_allow_html=True)
                        with ch7: st.markdown("<b style='color:#888; font-size:0.76rem;'>P/L TOTALE</b>", unsafe_allow_html=True)
                        with ch8: st.markdown("<b style='color:#888; font-size:0.76rem; text-align:center;'>AZIONI</b>", unsafe_allow_html=True)
                        st.markdown("<hr style='margin-top:3px; margin-bottom:8px; border-top:1px solid rgba(255,255,255,0.12);'>", unsafe_allow_html=True)

                        for oid, camp in attive.items():
                            nome = camp.get("nome", "")
                            tf_val = camp.get("timeframe", "HOUR")
                            tf_lbl = "H1" if tf_val == "HOUR" else ("H4" if tf_val == "HOUR_4" else "D1")
                            direz = camp.get("direzione", "LONG")
                            dec = CONFIG_STRUMENTI.get(nome, {}).get("decimali", 2)
                            entry_core = float(camp.get("entry_price", 0) or 0)
                            sz_core = float(camp.get("size", 0) or 0)
                            data_in = str(camp.get("data_inizio", "-") or "-").strip()
                            parti_dt = data_in.split()
                            data_riga1 = parti_dt[0] if parti_dt else "-"
                            if len(data_riga1) == 10 and data_riga1[4] == "-" and data_riga1[7] == "-":
                                data_riga1 = f"{data_riga1[8:10]}/{data_riga1[5:7]}/{data_riga1[0:4]}"
                            ora_riga2 = " ".join(parti_dt[1:]) if len(parti_dt) > 1 else ""
                            if ora_riga2 and ":" not in ora_riga2 and ora_riga2.isdigit():
                                ora_riga2 = f"{int(ora_riga2):02d}:00"

                            det = dettagli_attive[oid]
                            live_px = det["live_px"]
                            pnl_core = det["pnl_core_eur"]
                            pnl_inc_fl = det["pnl_inc_float_eur"]
                            pnl_inc_rl = det["pnl_inc_real_eur"]
                            pnl_inc_tot = round(pnl_inc_fl + pnl_inc_rl, 2)
                            pnl_tot = det["pnl_tot_eur"]
                            marg_c = det["margine_eur"]
                            incr_rows = det["incr_rows"]

                            inc_sizes = [f"{float(r.get('size', 0)):g}" for r in incr_rows if float(r.get("size", 0) or 0) > 0]
                            size_expr = "+".join([f"{sz_core:g}"] + inc_sizes)

                            tk_v = camp.get("current_tk")
                            kj_v = camp.get("current_kj")
                            if tk_v is None or kj_v is None:
                                tk_loc, kj_loc = calcola_tk_kj_locali_ombra(conto_selezionato, nome, tf_val)
                                if tk_loc is not None and kj_loc is not None:
                                    tk_v, kj_v = tk_loc, kj_loc
                                    camp["current_tk"] = tk_v
                                    camp["current_kj"] = kj_v
                                    salva_ombra(conto_selezionato, ombra_data)

                            tk_str = f"{float(tk_v):.{dec}f}" if tk_v is not None else "N/D"
                            kj_str = f"{float(kj_v):.{dec}f}" if kj_v is not None else "N/D"
                            live_str = f"{float(live_px):.{dec}f}" if live_px is not None else "N/D"

                            dir_col = "#4ade80" if direz == "LONG" else "#FA8072"
                            dir_tag = "🟢 LONG" if direz == "LONG" else "🔴 SHORT"
                            entry_col = "#4ade80" if direz == "LONG" else "#FA8072"
                            tot_col = "#4ade80" if pnl_tot > 0 else ("#ff6b6b" if pnl_tot < 0 else "#aaa")
                            ora_lbl = f"Ore: {ora_riga2}" if ora_riga2 else "Ore: —"

                            core_ref_o = camp.get("core_ref_line", "KJ")
                            lbl_sig_core = "TK" if core_ref_o == "TK" else "KJ"
                            sig_badge = ""
                            if camp.get("signal_candle_active") and camp.get("signal_stop_price") is not None:
                                sig_badge = f"<div style='font-size:0.70rem; color:#FBBF24;'>🔔 Stop {lbl_sig_core}: {float(camp['signal_stop_price']):.{dec}f}</div>"
                            elif camp.get("signal_candle_tk_active") and camp.get("signal_stop_price_tk") is not None:
                                sig_badge = f"<div style='font-size:0.70rem; color:#FBBF24;'>🔔 Stop TK Incr: {float(camp['signal_stop_price_tk']):.{dec}f}</div>"
                            else:
                                ref_om_val = tk_v if (core_ref_o == "TK" and tk_v is not None) else kj_v
                                if ref_om_val is not None:
                                    atr_om_v = radar_om_d.get(nome, {}).get("timeframes", {}).get(tf_lbl, {}).get("atr21") if isinstance(radar_om_d, dict) else None
                                    par_om_p, _ = calcola_parametri_stop_tf(tf_val, atr_om_v)
                                    mult_om = CONFIG_STRUMENTI.get(nome, {}).get("moltiplicatore", 0.0001)
                                    sl_om_v = (float(ref_om_val) - (par_om_p * mult_om)) if direz == "LONG" else (float(ref_om_val) + (par_om_p * mult_om))
                                    sl_om_title = f"Paracadute {lbl_sig_core} ({par_om_p} pip)"
                                    af_om_sl = camp.get("af_entry_stop_price")
                                    if af_om_sl is not None:
                                        af_om_f = float(af_om_sl)
                                        if (direz == "LONG" and af_om_f > sl_om_v and (kj_v is None or af_om_f <= float(kj_v) + 1e-9)) or (
                                            direz == "SHORT" and af_om_f < sl_om_v and (kj_v is None or af_om_f >= float(kj_v) - 1e-9)
                                        ):
                                            sl_om_v = af_om_f
                                            sl_om_title = "Paracadute Iniziale Cap 15p (min KJ+-5p)"
                                    sig_badge = f"<div style='font-size:0.70rem; color:#9CA3AF;' title='{sl_om_title}'>🛡️ SL {lbl_sig_core}: {sl_om_v:.{dec}f}</div>"

                            incr_chiusi = list(camp.get("incrementi_chiusi", []))
                            sub_pnl_html = ""
                            if incr_rows or pnl_inc_rl != 0 or incr_chiusi:
                                parti_sub = []
                                c_sub_col = "#00E676" if pnl_core > 0 else ("#FA8072" if pnl_core < 0 else "#9CA3AF")
                                parti_sub.append(f"Core: <span style='color:{c_sub_col}; font-weight:normal;'>{'+' if pnl_core > 0 else ''}{formatta_eur(pnl_core)} €</span>")
                                if incr_rows:
                                    i_sub_col = "#00E676" if pnl_inc_fl > 0 else ("#FA8072" if pnl_inc_fl < 0 else "#9CA3AF")
                                    parti_sub.append(f"Incr: <span style='color:{i_sub_col}; font-weight:normal;'>{'+' if pnl_inc_fl > 0 else ''}{formatta_eur(pnl_inc_fl)} €</span>")
                                if pnl_inc_rl != 0 or incr_chiusi:
                                    r_sub_col = "#00E676" if pnl_inc_rl > 0 else ("#FA8072" if pnl_inc_rl < 0 else "#9CA3AF")
                                    parti_sub.append(f"Chiusi ({len(incr_chiusi)}): <span style='color:{r_sub_col}; font-weight:normal;'>{'+' if pnl_inc_rl > 0 else ''}{formatta_eur(pnl_inc_rl)} €</span>")
                                sub_pnl_html = f"<div style='font-size:0.72rem; color:#9CA3AF; font-weight:normal;'>{' | '.join(parti_sub)}</div>"

                            with st.container(border=True):
                                rc1, rc2, rc3, rc4, rc5, rc6, rc7, rc8 = st.columns(
                                    [1.8, 1.2, 1.2, 1.2, 1.2, 1.7, 1.5, 1.2], vertical_alignment="center"
                                )
                                with rc1:
                                    st.markdown(
                                        f"<div style='font-size:0.95rem; font-weight:bold; color:#FFD700;'>{nome} <span style='color:#C084FC; font-size:0.80rem;'>[{tf_lbl}]</span></div>"
                                        f"<div style='font-size:0.78rem; color:#9CA3AF;'>Margine: <span style='color:#00E676; font-weight:600;'>{formatta_eur(marg_c)} €</span></div>",
                                        unsafe_allow_html=True,
                                    )
                                with rc2:
                                    st.markdown(
                                        f"<div style='font-size:0.84rem; color:#ddd; font-weight:600;'>{data_riga1}</div>"
                                        f"<div style='font-size:0.78rem; color:#9CA3AF;'>{ora_lbl}</div>",
                                        unsafe_allow_html=True,
                                    )
                                with rc3:
                                    st.markdown(
                                        f"<div style='color:{dir_col}; font-size:0.82rem; font-weight:bold;'>{dir_tag}</div>"
                                        f"<div style='font-size:0.84rem; color:#eee; font-weight:600;'>Size = {size_expr}</div>",
                                        unsafe_allow_html=True,
                                    )
                                with rc4:
                                    st.markdown(
                                        f"<div style='font-family:monospace; font-size:0.95rem; color:{entry_col}; font-weight:bold;'>{entry_core:.{dec}f}</div>",
                                        unsafe_allow_html=True,
                                    )
                                with rc5:
                                    st.markdown(
                                        f"<div style='font-family:monospace; font-size:0.98rem; color:#9CA3AF; font-weight:bold;'>{live_str}</div>",
                                        unsafe_allow_html=True,
                                    )
                                with rc6:
                                    st.markdown(
                                        f"<div style='font-family:monospace; font-size:0.84rem; color:#FFD700; font-weight:bold;'>KJ: {kj_str}</div>"
                                        f"<div style='font-family:monospace; font-size:0.84rem; color:#00BFFF; font-weight:bold;'>TK: {tk_str}</div>"
                                        f"{sig_badge}",
                                        unsafe_allow_html=True,
                                    )
                                with rc7:
                                    st.markdown(
                                        f"<div style='font-size:1.05rem; font-weight:bold; color:{tot_col};'>{'+' if pnl_tot > 0 else ''}{formatta_eur(pnl_tot)} €</div>"
                                        f"{sub_pnl_html}",
                                        unsafe_allow_html=True,
                                    )
                                with rc8:
                                    b_det, b_cls = st.columns(2)
                                    with b_det:
                                        with st.popover("📋", use_container_width=True):
                                            st.markdown(f"**{nome} [{tf_lbl}] • {oid}**")
                                            if incr_rows:
                                                st.markdown(f"**Incrementi Aperti ({len(incr_rows)}):**")
                                                for r in incr_rows:
                                                    be_s = "BE ✅" if r.get("be_active") else ""
                                                    sl_s = f"SL {float(r['sl_price']):.{dec}f}" if r.get("sl_price") is not None else ""
                                                    st.caption(
                                                        f"• {r.get('size', 0):g}c @ {float(r.get('entry', 0)):.{dec}f} | "
                                                        f"{'+' if r['pnl_eur'] > 0 else ''}{formatta_eur(r['pnl_eur'])} € {be_s} {sl_s}"
                                                    )
                                            if incr_chiusi or pnl_inc_rl != 0:
                                                r_tot_s = f"{'+' if pnl_inc_rl > 0 else ''}{formatta_eur(pnl_inc_rl)} €"
                                                st.markdown(f"**Incrementi Chiusi ({len(incr_chiusi)}) — Tot: {r_tot_s}:**")
                                                for rc_i in reversed(incr_chiusi[-10:]):
                                                    p_en = rc_i.get("entry")
                                                    p_cl = rc_i.get("close")
                                                    px_rng = f"{float(p_en):.{dec}f} -> " if p_en is not None else "@ "
                                                    px_rng += f"{float(p_cl):.{dec}f}" if p_cl is not None else "-"
                                                    p_rc = float(rc_i.get("pnl_eur", 0) or 0)
                                                    st.caption(
                                                        f"• {rc_i.get('size', 0):g}c {px_rng} | "
                                                        f"{'+' if p_rc > 0 else ''}{formatta_eur(p_rc)} € ({rc_i.get('motivo', '')})"
                                                    )
                                            st.markdown("**Ultimi Eventi:**")
                                            for r_log in reversed(camp.get("storico", [])[-10:]):
                                                st.text(r_log)
                                    with b_cls:
                                        if is_operativo:
                                            with st.popover("❌", use_container_width=True):
                                                st.markdown(f"Chiudere Ombra **{nome}** ({sz_core:g}c)?")
                                                if st.button("Conferma", key=f"om_close_{conto_selezionato}_{oid}", type="primary", use_container_width=True):
                                                    chiudi_ombra_su_storico(
                                                        conto=conto_selezionato,
                                                        oid=oid,
                                                        close_price=det["ref_px"],
                                                        motivo="Chiusura Manuale Ombra",
                                                        prezzi_live=prezzi_live,
                                                        config_strumenti=CONFIG_STRUMENTI,
                                                        get_eur_rate_fn=get_eur_rate,
                                                    )
                                                    st.rerun()
                                        else:
                                            st.button("❌", key=f"om_dis_{conto_selezionato}_{oid}", disabled=True, use_container_width=True)



                with sub_om_ins:
                    # Modulo inserimento nuova operazione Core Ombra
                    with st.expander("➕ Inserisci Nuova Posizione Core Ombra", expanded=True):
                        strumenti_disp = list(CONFIG_STRUMENTI.keys())
                        tf_mappa = {"H1": "HOUR", "H4": "HOUR_4", "Daily": "DAY"}

                        c_f1, c_f2, c_f3 = st.columns(3)
                        with c_f1:
                            sel_strum = st.selectbox("Strumento", strumenti_disp, key=f"om_strum_{conto_selezionato}")
                        with c_f2:
                            sel_tf_lbl = st.selectbox("Timeframe", ["H1", "H4", "Daily"], key=f"om_tf_{conto_selezionato}")
                        with c_f3:
                            sel_dir = st.selectbox("Direzione", ["LONG", "SHORT"], key=f"om_dir_{conto_selezionato}")

                        c_f4, c_f5, c_f6 = st.columns(3)
                        with c_f4:
                            val_size = st.number_input("Size Core", min_value=0.1, max_value=50.0, value=4.0, step=0.5, format="%.2f", key=f"om_size_{conto_selezionato}")
                        with c_f5:
                            val_prezzo_str = st.text_input("Prezzo Ingresso Core", value="", placeholder="Es. 1.0850 oppure 2650.5", key=f"om_px_{conto_selezionato}")
                        with c_f6:
                            d_col1, d_col2 = st.columns([1.4, 1.0])
                            with d_col1:
                                val_data = st.date_input("Data Inizio", value=now_it().date(), format="DD/MM/YYYY", key=f"om_data_{conto_selezionato}")
                            with d_col2:
                                val_ora = st.text_input("Ora (rif.)", value="09:00", key=f"om_ora_{conto_selezionato}")

                        c_f7, c_f8, c_f9 = st.columns([1, 1, 2])
                        with c_f7:
                            val_size_max = st.number_input("Size Max Trend", min_value=1.0, max_value=100.0, value=10.0, step=1.0, format="%.1f", key=f"om_smax_{conto_selezionato}")
                        with c_f8:
                            val_scala = st.number_input("Scala Incr.", min_value=1, max_value=10, value=2, step=1, key=f"om_scala_{conto_selezionato}")
                        with c_f9:
                            st.markdown("<div style='height: 26px;'></div>", unsafe_allow_html=True)
                            btn_avvia_ombra = st.button(
                                "👤 Avvia Operazione Ombra",
                                type="primary",
                                use_container_width=True,
                                disabled=(not is_operativo),
                                key=f"om_btn_avvia_{conto_selezionato}",
                            )

                        if btn_avvia_ombra:
                            px_clean = str(val_prezzo_str or "").replace(",", ".").strip()
                            try:
                                px_num = float(px_clean)
                            except ValueError:
                                px_num = 0.0

                            if px_num <= 0:
                                st.error("Inserisci un Prezzo Ingresso Core numerico valido (> 0).")
                            else:
                                data_rif = f"{val_data.strftime('%Y-%m-%d')} {str(val_ora or '').strip()}".strip()
                                new_oid, om_meta = crea_operazione_ombra(
                                    conto=conto_selezionato,
                                    nome=sel_strum,
                                    timeframe=tf_mappa[sel_tf_lbl],
                                    direzione=sel_dir,
                                    size=float(val_size),
                                    entry_price=px_num,
                                    data_inizio_str=data_rif,
                                    size_max=float(val_size_max),
                                    scala=int(val_scala),
                                    min_body=10,
                                    prezzi_live=prezzi_live,
                                    config_strumenti=CONFIG_STRUMENTI,
                                    get_eur_rate_fn=get_eur_rate,
                                    ricostruisci_storico=True,
                                    return_meta=True,
                                )
                                if om_meta.get("core_stopped"):
                                    dec_st = CONFIG_STRUMENTI.get(sel_strum, {}).get("decimali", 2)
                                    st_px = om_meta.get("core_stop_price")
                                    st_px_s = f"{float(st_px):.{dec_st}f}" if st_px is not None else "-"
                                    st.warning(
                                        f"⚠️ Simulazione dal {data_rif}: la Core {sel_strum} ({sel_tf_lbl}) avrebbe già preso stop "
                                        f"({om_meta.get('core_stop_reason')}) il {om_meta.get('core_stop_snap')} @ {st_px_s}. Operazione non avviata."
                                    )
                                else:
                                    extra_m = ""
                                    if om_meta.get("replayed_candles", 0) > 0:
                                        extra_m = f" | Ricostruiti: {om_meta.get('open_inc', 0)} Incr in corso, {om_meta.get('closed_inc', 0)} chiusi (Cumulato: {om_meta.get('realized_eur', 0):+.2f} €)"
                                    st.success(f"Operazione Ombra {sel_strum} ({sel_tf_lbl}) {sel_dir} @ {px_num} avviata su {conto_selezionato}{extra_m}.")
                                    st.rerun()

                tf_mappa_om = {"H1": "HOUR", "H4": "HOUR_4", "Daily": "DAY"}
                tf_rev_om = {"HOUR": "H1", "HOUR_4": "H4", "DAY": "Daily"}
                oid_list_om = list(attive.keys())

                def _fmt_oid_ombra(oid_k):
                    c_k = attive.get(oid_k, {})
                    tf_l = tf_rev_om.get(c_k.get("timeframe", "HOUR"), "H1")
                    d_k = c_k.get("direzione", "LONG")
                    sz_k = float(c_k.get("size", 0) or 0)
                    px_k = float(c_k.get("entry_price", 0) or 0)
                    dec_k = CONFIG_STRUMENTI.get(c_k.get("nome", ""), {}).get("decimali", 2)
                    dt_k = str(c_k.get("data_inizio", "") or "")
                    return f"{c_k.get('nome', '')} [{tf_l}] {d_k} ({sz_k:g}c) @ {px_k:.{dec_k}f} | {dt_k}"

                with sub_om_mod:
                    st.markdown("#### ✏️ Modifica Operazione Ombra in Corso")
                    if not attive:
                        st.info("Nessuna operazione Ombra attiva al momento su questo conto Demo.")
                    else:
                        strumenti_disp_m = list(CONFIG_STRUMENTI.keys())
                        tf_mappa_m = tf_mappa_om
                        tf_rev_m = tf_rev_om
                        oid_list = oid_list_om

                        sel_oid_mod = st.selectbox(
                            "Seleziona operazione Ombra in corso",
                            oid_list,
                            format_func=_fmt_oid_ombra,
                            key=f"om_mod_sel_{conto_selezionato}",
                        )
                        camp_sel = attive.get(sel_oid_mod, {})

                        sync_key = f"om_mod_sync_{conto_selezionato}"
                        sig_sel = (sel_oid_mod, camp_sel.get("modified_ts") or camp_sel.get("created_ts"))
                        if st.session_state.get(sync_key) != sig_sel:
                            st.session_state[sync_key] = sig_sel
                            st.session_state[f"om_mod_strum_{conto_selezionato}"] = (
                                camp_sel.get("nome", strumenti_disp_m[0])
                                if camp_sel.get("nome") in strumenti_disp_m
                                else strumenti_disp_m[0]
                            )
                            st.session_state[f"om_mod_tf_{conto_selezionato}"] = tf_rev_m.get(camp_sel.get("timeframe", "HOUR"), "H1")
                            st.session_state[f"om_mod_dir_{conto_selezionato}"] = camp_sel.get("direzione", "LONG")
                            st.session_state[f"om_mod_size_{conto_selezionato}"] = float(camp_sel.get("size", 4.0) or 4.0)
                            st.session_state[f"om_mod_px_{conto_selezionato}"] = str(camp_sel.get("entry_price", ""))
                            st.session_state[f"om_mod_smax_{conto_selezionato}"] = float(camp_sel.get("size_max", 10.0) or 10.0)
                            st.session_state[f"om_mod_scala_{conto_selezionato}"] = int(camp_sel.get("scala", 2) or 2)
                            dt_parts = str(camp_sel.get("data_inizio", "") or "").split()
                            d_parsed = now_it().date()
                            o_parsed = "09:00"
                            if dt_parts:
                                try:
                                    d_parsed = datetime.strptime(dt_parts[0], "%Y-%m-%d").date()
                                except Exception:
                                    pass
                                if len(dt_parts) > 1:
                                    o_parsed = dt_parts[1]
                            st.session_state[f"om_mod_data_{conto_selezionato}"] = d_parsed
                            st.session_state[f"om_mod_ora_{conto_selezionato}"] = o_parsed

                        m1, m2, m3 = st.columns(3)
                        with m1:
                            mod_strum = st.selectbox("Strumento", strumenti_disp_m, key=f"om_mod_strum_{conto_selezionato}", disabled=(not is_operativo))
                        with m2:
                            mod_tf_lbl = st.selectbox("Timeframe", ["H1", "H4", "Daily"], key=f"om_mod_tf_{conto_selezionato}", disabled=(not is_operativo))
                        with m3:
                            mod_dir = st.selectbox("Direzione", ["LONG", "SHORT"], key=f"om_mod_dir_{conto_selezionato}", disabled=(not is_operativo))

                        m4, m5, m6 = st.columns(3)
                        with m4:
                            mod_size = st.number_input("Size Core", min_value=0.1, max_value=50.0, step=0.5, format="%.2f", key=f"om_mod_size_{conto_selezionato}", disabled=(not is_operativo))
                        with m5:
                            mod_px_str = st.text_input("Prezzo Ingresso Core", key=f"om_mod_px_{conto_selezionato}", disabled=(not is_operativo))
                        with m6:
                            md_col1, md_col2 = st.columns([1.4, 1.0])
                            with md_col1:
                                mod_data = st.date_input("Data Inizio", format="DD/MM/YYYY", key=f"om_mod_data_{conto_selezionato}", disabled=(not is_operativo))
                            with md_col2:
                                mod_ora = st.text_input("Ora (rif.)", key=f"om_mod_ora_{conto_selezionato}", disabled=(not is_operativo))

                        m7, m8, m9 = st.columns([1, 1, 2])
                        with m7:
                            mod_smax = st.number_input("Size Max Trend", min_value=1.0, max_value=100.0, step=1.0, format="%.1f", key=f"om_mod_smax_{conto_selezionato}", disabled=(not is_operativo))
                        with m8:
                            mod_scala = st.number_input("Scala Incr.", min_value=1, max_value=10, step=1, key=f"om_mod_scala_{conto_selezionato}", disabled=(not is_operativo))
                        with m9:
                            st.markdown("<div style='height: 26px;'></div>", unsafe_allow_html=True)
                            btn_salva_mod = st.button(
                                "💾 Salva Modifiche e Ricalcola",
                                type="primary",
                                use_container_width=True,
                                disabled=(not is_operativo),
                                key=f"om_btn_salva_mod_{conto_selezionato}",
                            )

                        if btn_salva_mod:
                            px_clean_m = str(mod_px_str or "").replace(",", ".").strip()
                            try:
                                px_num_m = float(px_clean_m)
                            except ValueError:
                                px_num_m = 0.0
                            if px_num_m <= 0:
                                st.error("Inserisci un Prezzo Ingresso Core numerico valido (> 0).")
                            else:
                                data_rif_m = f"{mod_data.strftime('%Y-%m-%d')} {str(mod_ora or '').strip()}".strip()
                                ok_upd, om_meta_m = aggiorna_operazione_ombra(
                                    conto=conto_selezionato,
                                    oid=sel_oid_mod,
                                    nome=mod_strum,
                                    timeframe=tf_mappa_m[mod_tf_lbl],
                                    direzione=mod_dir,
                                    size=float(mod_size),
                                    entry_price=px_num_m,
                                    data_inizio_str=data_rif_m,
                                    size_max=float(mod_smax),
                                    scala=int(mod_scala),
                                    min_body=10,
                                    prezzi_live=prezzi_live,
                                    config_strumenti=CONFIG_STRUMENTI,
                                    get_eur_rate_fn=get_eur_rate,
                                    ricostruisci_storico=True,
                                    return_meta=True,
                                )
                                if om_meta_m.get("core_stopped"):
                                    dec_st = CONFIG_STRUMENTI.get(mod_strum, {}).get("decimali", 2)
                                    st_px = om_meta_m.get("core_stop_price")
                                    st_px_s = f"{float(st_px):.{dec_st}f}" if st_px is not None else "-"
                                    st.warning(
                                        f"⚠️ Simulazione dal {data_rif_m}: la Core {mod_strum} ({mod_tf_lbl}) avrebbe già preso stop "
                                        f"({om_meta_m.get('core_stop_reason')}) il {om_meta_m.get('core_stop_snap')} @ {st_px_s}. Modifica non applicata."
                                    )
                                elif ok_upd:
                                    extra_mm = ""
                                    if om_meta_m.get("replayed_candles", 0) > 0:
                                        extra_mm = f" | Ricostruiti: {om_meta_m.get('open_inc', 0)} Incr in corso, {om_meta_m.get('closed_inc', 0)} chiusi (Cumulato: {om_meta_m.get('realized_eur', 0):+.2f} €)"
                                    st.success(f"Operazione Ombra aggiornata e ricalcolata: {mod_strum} ({mod_tf_lbl}) {mod_dir} @ {px_num_m}{extra_mm}.")
                                    st.rerun()
                                else:
                                    st.error("Operazione non più trovata tra le attive.")

                with sub_om_del:
                    st.markdown("#### 🗑️ Cancella Operazione Ombra in Corso")
                    if not attive:
                        st.info("Nessuna operazione Ombra attiva al momento su questo conto Demo.")
                    else:
                        sel_oid_del = st.selectbox(
                            "Seleziona operazione Ombra da cancellare",
                            oid_list_om,
                            format_func=_fmt_oid_ombra,
                            key=f"om_del_sel_{conto_selezionato}",
                        )
                        st.caption("Elimina definitivamente l'operazione in corso (doppione o prova) senza registrare alcun P/L nello storico.")

                        conf_key_del = f"om_del_confirm_{conto_selezionato}"
                        if st.session_state.get(conf_key_del) != sel_oid_del:
                            if st.button(
                                "🗑️ Cancella",
                                key=f"om_btn_del_{conto_selezionato}",
                                disabled=(not is_operativo),
                                type="primary",
                            ):
                                st.session_state[conf_key_del] = sel_oid_del
                                st.rerun()
                        else:
                            st.warning(f"Confermi di voler eliminare definitivamente: **{_fmt_oid_ombra(sel_oid_del)}**?")
                            cdel1, cdel2 = st.columns(2)
                            with cdel1:
                                if st.button(
                                    "✅ Conferma Cancellazione",
                                    key=f"om_btn_del_conf_{conto_selezionato}",
                                    type="primary",
                                    use_container_width=True,
                                    disabled=(not is_operativo),
                                ):
                                    ok_del = elimina_operazione_attiva_ombra(conto_selezionato, sel_oid_del)
                                    st.session_state.pop(conf_key_del, None)
                                    if ok_del:
                                        st.success("Operazione Ombra cancellata senza impatto su storico o P/L.")
                                        st.rerun()
                                    else:
                                        st.error("Operazione non più trovata tra le attive.")
                            with cdel2:
                                if st.button(
                                    "✖️ Annulla",
                                    key=f"om_btn_del_canc_{conto_selezionato}",
                                    use_container_width=True,
                                ):
                                    st.session_state.pop(conf_key_del, None)
                                    st.rerun()

                with sub_om_reset:
                    st.caption(f"Azzera le Campagne Ombra Attive e azzera P/L Cumulato e P/L Totale in Pfoglio di {conto_selezionato}, mantenendo le operazioni chiuse nella tab Storico. Nessun effetto su IG.")
                    rst_conf_key = f"om_reset_confirm_{conto_selezionato}"
                    if not st.session_state.get(rst_conf_key, False):
                        if st.button(
                            "🧨 Azzera Database",
                            key=f"btn_reset_all_ombra_{conto_selezionato}",
                            type="primary",
                            disabled=(not is_operativo),
                        ):
                            st.session_state[rst_conf_key] = True
                            st.rerun()
                    else:
                        st.warning(f"⚠️ Confermi di voler azzerare le Campagne Ombra Attive e i relativi P/L Cumulato / Totale in Pfoglio di **{conto_selezionato}**? *(Le operazioni chiuse resteranno consultabili in Storico.)*")
                        cr1, cr2, _ = st.columns([1.4, 1.0, 3.0])
                        with cr1:
                            if st.button(
                                "✅ Conferma Reset",
                                key=f"btn_reset_all_ombra_conf_{conto_selezionato}",
                                type="primary",
                                use_container_width=True,
                                disabled=(not is_operativo),
                            ):
                                azzera_database_ombra(conto_selezionato)
                                st.session_state.pop(rst_conf_key, None)
                                st.rerun()
                        with cr2:
                            if st.button(
                                "✖️ Annulla",
                                key=f"btn_reset_all_ombra_canc_{conto_selezionato}",
                                use_container_width=True,
                            ):
                                st.session_state.pop(rst_conf_key, None)
                                st.rerun()

                with sub_om_hist:
                    st.markdown(f"#### 📜 Storico Operazioni Ombra Chiuse ({len(chiuse)})")
                    if not chiuse:
                        st.info("Nessuna operazione Ombra chiusa in archivio su questo conto Demo.")
                    else:
                        righe_storico = []
                        for c_old in chiuse:
                            dec_o = CONFIG_STRUMENTI.get(c_old.get("nome", ""), {}).get("decimali", 2)
                            tf_o = c_old.get("timeframe", "HOUR")
                            tf_o_lbl = "H1" if tf_o == "HOUR" else ("H4" if tf_o == "HOUR_4" else "Daily")
                            righe_storico.append({
                                "Strumento": c_old.get("nome", ""),
                                "TF": tf_o_lbl,
                                "Dir": c_old.get("direzione", ""),
                                "Size": c_old.get("size", 0),
                                "Data Inizio": c_old.get("data_inizio", ""),
                                "Data Chiusura": c_old.get("data_chiusura", ""),
                                "Entry": f"{float(c_old.get('entry_price', 0)):.{dec_o}f}",
                                "Close": f"{float(c_old.get('close_price', 0)):.{dec_o}f}",
                                "Motivo": c_old.get("motivo_chiusura", ""),
                                "P/L Core €": f"{float(c_old.get('pnl_core_eur', 0)):+.2f}",
                                "P/L Incr €": f"{float(c_old.get('pnl_inc_eur', 0)):+.2f}",
                                "Totale €": f"{float(c_old.get('pnl_totale_eur', 0)):+.2f}",
                            })
                        st.dataframe(pd.DataFrame(righe_storico), use_container_width=True, hide_index=True)

                        if st.button("🗑️ Svuota Storico Ombra", key=f"om_clear_hist_{conto_selezionato}", disabled=(not is_operativo)):
                            elimina_storico_ombra(conto_selezionato)
                            st.rerun()

            renderizza_tab_ombra()

    if tab_posizioni is not None:
        with tab_posizioni:
            @st.fragment(run_every=10)
            def renderizza_tab_posizioni():
                st.markdown("<h2 style='text-align: center; color: #00FFCC;'>📋 Gestione Posizioni Aperte</h2>", unsafe_allow_html=True)
                st.markdown(f"<p style='text-align: center; color: #888; font-size: 0.9rem;'>Monitoraggio live e chiusura manuale a mercato delle posizioni aperte su IG per il conto <b>{conto_selezionato}</b>.</p>", unsafe_allow_html=True)
                
                stato = leggi_stato_sistema(conto_selezionato)
                prezzi_live = stato.get("prezzi_live", {})
                if "posizioni" in stato:
                    pos_data = stato.get("posizioni", [])
                else:
                    h = get_ig_headers(conto_selezionato)
                    if not h:
                        st.error("Connessione IG mancante. Avvia il Motore per generare il token.")
                        return

                    base_url = "https://api.ig.com/gateway/deal" if "_REALE" in conto_selezionato.upper() else "https://demo-api.ig.com/gateway/deal"
                    try:
                        r_pos = requests.get(f"{base_url}/positions", headers=h, timeout=8)
                        pos_data = r_pos.json().get('positions', []) if r_pos.status_code == 200 else []
                    except Exception as e:
                        st.error(f"Errore recupero posizioni da IG: {e}")
                        return

                memoria_attuale = carica_memoria(conto_selezionato)
                memoria_trend_attuale = carica_memoria_trend(conto_selezionato)
                try:
                    from trend_deals_manager import get_tutti_deal_trend_account
                    t_deals_rec = get_tutti_deal_trend_account(conto_selezionato)
                except Exception:
                    t_deals_rec = set()
                os_cfg_map, os_quotes, os_deals_rec, _ = _get_oneshot_pfoglio_context(conto_selezionato)
                prezzi_live = {**prezzi_live, **os_quotes}
                epic_to_name = {**{v['epic']: k for k, v in CONFIG_STRUMENTI.items()}, **{ep: m["name"] for ep, m in os_cfg_map.items()}}
                cfg_strumenti_pos = {**{m["name"]: m for m in os_cfg_map.values()}, **CONFIG_STRUMENTI}

                c_top1, c_top2 = st.columns([4, 1], vertical_alignment="center")
                with c_top1:
                    if pos_data:
                        tot_pnl = 0.0
                        for p in pos_data:
                            mkt = p.get('market', {})
                            pos = p.get('position', {})
                            ep_p = mkt.get('epic', '')
                            d_id_p = str(pos.get('dealId', '')).strip()
                            d_ref_p = str(pos.get('dealReference', '')).strip()
                            is_os_p = (d_id_p in os_deals_rec) or d_ref_p.startswith("OS_")
                            n = epic_to_name.get(ep_p, mkt.get('instrumentName', ''))
                            cf = os_cfg_map.get(ep_p) if (is_os_p and ep_p in os_cfg_map) else cfg_strumenti_pos.get(n, {})
                            vp = cf.get("valore_punto", 1)
                            ml = cf.get("moltiplicatore", 1)
                            val = cf.get("valuta", "USD")
                            px = prezzi_live.get(n)
                            rt = get_eur_rate(val, prezzi_live)
                            if px and ml > 0:
                                d = pos.get('direction', 'BUY')
                                lv = float(pos.get('level', 0.0))
                                sz = float(pos.get('size', 1.0))
                                pt = (px - lv) / ml if d == 'BUY' else (lv - px) / ml
                                tot_pnl += (pt * sz * vp * rt)
                        col_pnl_tot = "#4ade80" if tot_pnl > 0 else ("#ff6b6b" if tot_pnl < 0 else "#aaa")
                        sign_tot = "+" if tot_pnl > 0 else ""
                        st.markdown(f"**Posizioni Aperte:** <b style='color: #FFD700;'>{len(pos_data)}</b> &nbsp;&nbsp;|&nbsp;&nbsp; **P/L Fluttuante Totale:** <b style='color: {col_pnl_tot}; font-size: 1.1rem;'>{sign_tot}{formatta_eur(tot_pnl)} €</b>", unsafe_allow_html=True)
                    else:
                        st.markdown("<span style='color: #888;'>Nessuna operazione a mercato.</span>", unsafe_allow_html=True)
                with c_top2:
                    if st.button("🔄 Aggiorna Live", key=f"btn_refresh_pos_{conto_selezionato}", use_container_width=True):
                        st.rerun()

                if not pos_data:
                    st.markdown("""
                    <div style='text-align: center; padding: 45px 20px; background: rgba(255,255,255,0.02); border: 1px dashed rgba(255,255,255,0.15); border-radius: 10px; margin-top: 25px;'>
                        <div style='font-size: 2.2rem; margin-bottom: 8px;'>🛡️</div>
                        <h3 style='color: #ddd; margin-bottom: 6px;'>Nessuna posizione aperta</h3>
                        <p style='color: #888; font-size: 0.9rem;'>Al momento non risultano posizioni attive a mercato sui server IG per questo conto.</p>
                    </div>
                    """, unsafe_allow_html=True)
                    return

                st.markdown("<div style='margin-top: 15px;'></div>", unsafe_allow_html=True)

                c_h1, c_h2, c_h3, c_h4, c_h5, c_h6, c_h7 = st.columns([1.8, 0.8, 1.2, 1.2, 2.2, 1.3, 1.1])
                with c_h1: st.markdown("<b style='color: #888; font-size: 0.8rem; text-transform: uppercase;'>MERCATO</b>", unsafe_allow_html=True)
                with c_h2: st.markdown("<b style='color: #888; font-size: 0.8rem; text-transform: uppercase;'>SIZE</b>", unsafe_allow_html=True)
                with c_h3: st.markdown("<b style='color: #888; font-size: 0.8rem; text-transform: uppercase;'>APERTURA</b>", unsafe_allow_html=True)
                with c_h4: st.markdown("<b style='color: #888; font-size: 0.8rem; text-transform: uppercase;'>ULTIMO</b>", unsafe_allow_html=True)
                with c_h5: st.markdown("<b style='color: #888; font-size: 0.8rem; text-transform: uppercase;'>TIPO / RUOLO</b>", unsafe_allow_html=True)
                with c_h6: st.markdown("<b style='color: #888; font-size: 0.8rem; text-transform: uppercase;'>P/L (EUR)</b>", unsafe_allow_html=True)
                with c_h7: st.markdown("<b style='color: #888; font-size: 0.8rem; text-transform: uppercase; text-align: center;'>AZIONE</b>", unsafe_allow_html=True)
                st.markdown("<hr style='margin-top: 4px; margin-bottom: 12px; border-top: 1px solid rgba(255, 255, 255, 0.12);'>", unsafe_allow_html=True)

                for p in pos_data:
                    mkt = p.get('market', {})
                    pos = p.get('position', {})
                    deal_id = pos.get('dealId')
                    deal_ref = str(pos.get('dealReference', '')).strip()
                    epic = mkt.get('epic', '')
                    nome = epic_to_name.get(epic, mkt.get('instrumentName', epic))
                    is_deal_os_rec = (str(deal_id).strip() in os_deals_rec) or deal_ref.startswith("OS_")
                    
                    cfg = os_cfg_map.get(epic) if (is_deal_os_rec and epic in os_cfg_map) else cfg_strumenti_pos.get(nome, {})
                    dec = cfg.get("decimali", 2)
                    mult = cfg.get("moltiplicatore", 1)
                    valore_punto = cfg.get("valore_punto", 1)
                    valuta = cfg.get("valuta", "USD")
                    
                    dir_pos = pos.get('direction', 'BUY')
                    sz = float(pos.get('size', 1.0))
                    sz_int = int(sz) if sz.is_integer() else sz
                    lvl_open = float(pos.get('level') or pos.get('openLevel') or 0.0)
                    created_str = pos.get('createdDate', '') or pos.get('createdDateUTC', '')
                    time_part = created_str.split("T")[-1].split(" ")[-1][:8] if created_str else ""

                    px_live = prezzi_live.get(nome)
                    rate_eur = get_eur_rate(valuta, prezzi_live)
                    if px_live and mult > 0:
                        pts = (px_live - lvl_open)/mult if dir_pos == 'BUY' else (lvl_open - px_live)/mult
                        pnl_eur = pts * sz * valore_punto * rate_eur
                    else:
                        pnl_eur = 0.0
                        
                    is_deal_t_rec = (not is_deal_os_rec) and (str(deal_id).strip() in t_deals_rec)
                    if is_deal_os_rec:
                        param_inst = {
                            "tipo_strategia": "ONESHOT",
                            "timeframe_hours": cfg.get("timeframe_hours", 2),
                            "strategy_mode": cfg.get("strategy_mode", "H2"),
                        }
                    elif is_deal_t_rec:
                        param_inst = memoria_trend_attuale.get(nome, {})
                    else:
                        param_inst = memoria_attuale.get(nome, {})
                    role_html = calcola_ruolo_posizione(nome, dir_pos, sz, param_inst, pos, {}, {}, pos_data, conto=conto_selezionato, is_oneshot=is_deal_os_rec)
                    role_clean = re.sub(r"<[^>]+>", "", role_html).strip()

                    # Stima P/L su KJ / TK per posizioni TREND
                    pnl_kj_html = ""
                    if is_deal_t_rec and param_inst and mult > 0:
                        kj_val_t = param_inst.get("current_kj")
                        tk_val_t = param_inst.get("current_tk")
                        if kj_val_t is None or tk_val_t is None:
                            try:
                                rt_d, _ = carica_radar_trend_dash(conto_selezionato)
                                tf_cur = param_inst.get("timeframe", "HOUR")
                                lbl_cur = "H4" if tf_cur == "HOUR_4" else ("D1" if tf_cur == "DAY" else "H1")
                                if rt_d and nome in rt_d:
                                    tf_d = rt_d[nome].get("timeframes", {}).get(lbl_cur, {})
                                    if kj_val_t is None: kj_val_t = tf_d.get("kj")
                                    if tk_val_t is None: tk_val_t = tf_d.get("tk")
                            except Exception:
                                pass

                        is_incr_pos = ("Incremento" in role_clean)
                        if is_incr_pos:
                            ref_line_t = "TK"
                            ref_val_t = tk_val_t
                        else:
                            core_ref_t = param_inst.get("core_ref_line")
                            if not core_ref_t and kj_val_t is not None and tk_val_t is not None:
                                tf_t = param_inst.get("timeframe", "HOUR")
                                soglia_t = 70 if ("HOUR_4" in tf_t or "H4" in tf_t) else (100 if ("DAY" in tf_t or "D1" in tf_t) else 40)
                                dist_t = abs(kj_val_t - tk_val_t) / mult
                                core_ref_t = "TK" if dist_t > (soglia_t - 1e-7) else "KJ"
                            else:
                                core_ref_t = core_ref_t or "KJ"
                            ref_line_t = core_ref_t
                            ref_val_t = tk_val_t if core_ref_t == "TK" else kj_val_t

                        if ref_val_t is not None:
                            ref_num = float(ref_val_t)
                            pts_ref = (ref_num - lvl_open)/mult if dir_pos == 'BUY' else (lvl_open - ref_num)/mult
                            pnl_ref_eur = pts_ref * sz * valore_punto * rate_eur
                            col_ref_pnl = "#4ade80" if pnl_ref_eur > 0 else ("#ff6b6b" if pnl_ref_eur < 0 else "#aaa")
                            sign_ref_pnl = "+" if pnl_ref_eur > 0 else ""
                            col_ref_lbl = "#00BFFF" if ref_line_t == "TK" else "#FFD700"
                            pnl_kj_html = f"<div style='font-size: 0.75rem; margin-top: 2px;'><span style='color: {col_ref_lbl};'>Stima {ref_line_t} ({ref_num:.{dec}f}):</span> <b style='color: {col_ref_pnl};'>{sign_ref_pnl}{pnl_ref_eur:.0f} €</b></div>"

                    with st.container(border=True):
                        col1, col2, col3, col4, col5, col6, col7 = st.columns([1.8, 0.8, 1.2, 1.2, 2.2, 1.3, 1.1], vertical_alignment="center")
                        with col1:
                            dir_col = "#4ade80" if dir_pos == "BUY" else "#ff6b6b"
                            dir_tag = "🟢 LONG" if dir_pos == "BUY" else "🔴 SHORT"
                            st.markdown(f"<div style='font-size: 1.0rem; font-weight: bold; color: white;'>{nome}</div><span style='color: {dir_col}; font-size: 0.78rem; font-weight: bold;'>{dir_tag}</span>", unsafe_allow_html=True)
                        with col2:
                            st.markdown(f"<div style='font-size: 1.05rem; font-weight: 600; color: #eee;'>{sz_int} c</div>", unsafe_allow_html=True)
                        with col3:
                            open_str = f"{lvl_open:.{dec}f}"
                            st.markdown(f"<div style='font-family: monospace; font-size: 0.98rem; color: #fff;'>{open_str}</div><div style='font-size: 0.72rem; color: #888;'>{time_part}</div>", unsafe_allow_html=True)
                        with col4:
                            px_str = f"{px_live:.{dec}f}" if px_live else "-"
                            st.markdown(f"<div style='font-family: monospace; font-size: 1.05rem; color: #FFD700; font-weight: bold;'>{px_str}</div>", unsafe_allow_html=True)
                        with col5:
                            st.markdown(f"<div style='font-size: 0.92rem; line-height: 1.3;'>{role_html}{pnl_kj_html}</div>", unsafe_allow_html=True)
                        with col6:
                            pnl_col = "#4ade80" if pnl_eur > 0 else ("#ff6b6b" if pnl_eur < 0 else "#aaa")
                            sign_e = "+" if pnl_eur > 0 else ""
                            st.markdown(f"<div style='font-size: 1.15rem; font-weight: bold; color: {pnl_col};'>{sign_e}{formatta_eur(pnl_eur)} €</div>", unsafe_allow_html=True)
                        with col7:
                            if is_operativo:
                                with st.popover("❌ Chiudi", use_container_width=True):
                                    st.markdown(f"<div style='font-size: 0.85rem; margin-bottom: 8px;'>Confermi la chiusura a mercato?<br><b>{nome}</b> {dir_tag} <b>{sz_int}c</b></div>", unsafe_allow_html=True)
                                    if st.button("Conferma Chiusura", key=f"btn_close_p_{deal_id}", type="primary", use_container_width=True):
                                        with st.spinner("Chiusura IG in corso..."):
                                            ok_c, msg_c, pnl_c = chiudi_singola_posizione_ig(
                                                conto=conto_selezionato,
                                                deal_id=deal_id,
                                                nome_strumento=nome,
                                                direction_open=dir_pos,
                                                size=sz,
                                                ruolo_label=role_clean
                                            )
                                            if ok_c:
                                                st.toast(f"✅ {msg_c}", icon="🎉")
                                                time.sleep(0.8)
                                                st.rerun()
                                            else:
                                                st.error(f"❌ {msg_c}")
                            else:
                                st.button("❌ Chiudi", key=f"btn_close_dis_{deal_id}", disabled=True, help="Disabilitato: profilo Viewer non operativo", use_container_width=True)
            renderizza_tab_posizioni()

    if tab_restore is not None:
        with tab_restore:

            st.title("🛠️ Strumento di Recovery")
            st.markdown("Wizard guidato per l'inserimento manuale o la correzione tattica di un ordine mancante. Calcolato in tempo reale in base alla tua strategia.")

            col1, col2, col3 = st.columns(3)
            with col1:
                tutti_strumenti = ["AUD/NZD", "CAD/JPY", "CHF/JPY", "EUR/JPY", "GBP/JPY", "GBP/USD", "USD/CAD", "USD/CHF", "USD/JPY", "Spot Gold", "US 500 Cash"]
                r_nome = st.selectbox("1. Seleziona Strumento", tutti_strumenti)
            with col2:
                r_fase = st.selectbox("2. Seleziona Fase", ["FASE 1", "FASE 2", "FASE 3"])

            memoria_attuale = carica_memoria(conto_selezionato)
            dati = memoria_attuale.get(r_nome, {})
            stato = leggi_stato_sistema(conto_selezionato)
            prezzi_live = stato.get("prezzi_live", {})
            prezzo_live = prezzi_live.get(r_nome)
        
            opzioni = []
            if r_fase == "FASE 1": 
                opzioni = ["Ordine MICRO (Pendente)"]
            elif r_fase == "FASE 2": 
                opzioni = ["Posizione TICKET1 (A Mercato)", "Ordine TICKET2 (Pendente)", "Ordini SAT1 OCO (Entrambi)", "Ordine SAT1 OCO (Solo BUY)", "Ordine SAT1 OCO (Solo SELL)", "Posizione SAT2 (A Mercato)", "Ordine OVERGAIN (Pendente)", "Ordine OVERLOSS (Pendente)"]
            else: 
                opzioni = ["Ordine ULTIMA (Pendente)", "Posizione TAGLIO CORE (A Mercato)"]

            with col3:
                r_anom = st.selectbox("3. Seleziona Elemento Mancante", opzioni)

            st.markdown("---")
            st.subheader("🩺 Diagnosi & Recovery")

            if not dati:
                st.warning("Lo strumento non ha dati in memoria. Impossibile calcolare il Recovery.")
            elif not prezzo_live:
                st.warning("Prezzo live non disponibile. Attendi la connessione con IG.")
            else:
                c = CONFIG_STRUMENTI[r_nome]
                dec = c["decimali"]
                mult = c["moltiplicatore"]
                s_core = float(dati.get("size", 4))
                s_mezzo = max(1.0, s_core / 2)
                s_quarto = max(0.1, s_core / 4)
                tp4_val = round((dati.get("tp", 50) / 4) * mult, dec)
                opp_val = round(dati.get("opp", 20) * mult, dec)
                dir_core = dati.get("direzione")
            
                # --- TENTATIVO DI RECUPERO DATI SAT1 DA LIVE ---
                s_dir = dati.get("sat_dir")
                s_price = dati.get("sat_price")
                if not s_dir or not s_price:
                    pos_live = stato.get("posizioni", [])
                    t_epic = c.get("epic")
                    core_ids = [p['position']['dealId'] for p in pos_live if p['market']['epic'] == t_epic and float(p['position']['size']) == s_core]
                    sat1_live = [p for p in pos_live if p['market']['epic'] == t_epic and float(p['position']['size']) == s_mezzo and p['position']['dealId'] not in core_ids]
                    if sat1_live:
                        if not s_dir: s_dir = sat1_live[0]['position']['direction']
                        if not s_price: s_price = float(sat1_live[0]['position']['level'])
                # -----------------------------------------------
            
                cmd_data = None
            
                # --- VALIDAZIONE LIVE ---
                t_epic = c.get("epic")
                pos_live = st.session_state.get("live_pos_data", [])
                ord_live = st.session_state.get("live_ord_data", [])
                
                core_ids = [p['position']['dealId'] for p in pos_live if p['market']['epic'] == t_epic and float(p['position']['size']) == s_core]
                has_core = len(core_ids) > 0
                
                ord_mezzo_count = len([o for o in ord_live if o['marketData']['epic'] == t_epic and float(o['workingOrderData']['orderSize']) == s_mezzo])
                pos_mezzo_count = len([p for p in pos_live if p['market']['epic'] == t_epic and float(p['position']['size']) == s_mezzo and p['position']['dealId'] not in core_ids])
                
                recovery_error = None
                if not has_core and r_anom not in ["Posizione TAGLIO CORE (A Mercato)", "Ordine ULTIMA (Pendente)"]:
                    recovery_error = "Nessuna posizione Core rilevata a mercato. Apri prima la posizione principale da IG."
                elif "MICRO" in r_anom and ord_mezzo_count > 0:
                    recovery_error = f"Esiste già un ordine pendente della stessa size ({s_mezzo})."
                elif "TICKET1" in r_anom and pos_mezzo_count > 0:
                    recovery_error = f"Esiste già una posizione a mercato della stessa size ({s_mezzo})."
                elif "SAT1 OCO" in r_anom and ord_mezzo_count >= 2:
                    recovery_error = f"Sono già presenti {ord_mezzo_count} ordini pendenti di size {s_mezzo}."
                elif "SAT2" in r_anom:
                    pos_quarto_count = len([p for p in pos_live if p['market']['epic'] == t_epic and float(p['position']['size']) == s_quarto])
                    if pos_quarto_count > 0:
                        recovery_error = f"Esiste già una posizione a mercato della size di SAT2 ({s_quarto})."

                if recovery_error:
                    st.error(f"🚫 **Recovery Bloccato:** {recovery_error}")
                elif "MICRO" in r_anom:
                    p_base = dati.get("prezzo_base")
                    if not p_base:
                        p_base = st.number_input("Prezzo Base Core mancante in memoria. Inseriscilo manualmente per calcolare la Micro:", value=0.0, format="%.5f", step=0.5, key=f"rec_pb_micro_{conto_selezionato}_{r_nome}")
                    if not p_base or p_base <= 0:
                        st.error("Prezzo base Core mancante. Inseriscilo per proseguire.")
                    else:
                        m_dir = "SELL" if dir_core == "LONG" else "BUY"
                        lvl = round(p_base + tp4_val if m_dir == "SELL" else p_base - tp4_val, dec)
                        lim = p_base
                        stop = round(p_base + 2*tp4_val if m_dir == "SELL" else p_base - 2*tp4_val, dec)
                        cmd_data = {"azione": "PENDENTE", "dir": m_dir, "size": s_mezzo, "livello": lvl, "tipo": "LIMIT", "lim": lim, "stop": stop, "etichetta": "[RECOVERY MICRO]"}

                elif "TICKET1" in r_anom:
                    t_dir = "BUY" if dir_core == "LONG" else "SELL"
                    st.info("Il Ticket (post-assicurazione) è una POSIZIONE A MERCATO. Cliccando il bottone, la macchina entrerà immediatamente al prezzo live e ricalcolerà Stop e Limit in base all'OPP.")
                
                    t_base = dati.get("ticket1_base") or prezzo_live
                    lim = round(t_base + opp_val if t_dir == "BUY" else t_base - opp_val, dec)
                    stop = round(t_base - opp_val if t_dir == "BUY" else t_base + opp_val, dec)
                    cmd_data = {"azione": "MERCATO", "dir": t_dir, "size": s_mezzo, "lim": lim, "stop": stop, "etichetta": "[RECOVERY TICKET1]"}

                elif "TICKET2" in r_anom:
                    t2_dir = dati.get("ticket2_dir")
                    t2_entry = dati.get("ticket2_entry")
                    if not t2_dir or not t2_entry:
                        st.error("Dati TICKET2 non trovati in memoria. Verifica che il Ticket2 sia stato attivato dal Motore.")
                    else:
                        st.info("Il Ticket2 (Ping-Pong) è un ORDINE PENDENTE LIMIT. Sarà reinserito al livello originale.")
                        lim_lvl_t2 = round(t2_entry + tp4_val if t2_dir == "BUY" else t2_entry - tp4_val, dec)
                        cmd_data = {"azione": "PENDENTE", "dir": t2_dir, "size": s_mezzo, "livello": t2_entry, "tipo": "LIMIT", "lim": lim_lvl_t2, "stop": None, "etichetta": "[RECOVERY TICKET2]"}

                elif "SAT1 OCO" in r_anom:
                    p_base = dati.get("prezzo_base")
                    if not p_base:
                        p_base = st.number_input("Prezzo Base Core mancante in memoria. Inseriscilo manualmente per calcolare i Satelliti OCO:", value=0.0, format="%.5f", step=0.5, key=f"rec_pb_sat1_{conto_selezionato}_{r_nome}")
                    if not p_base or p_base <= 0:
                        st.error("Prezzo base Core mancante. Inseriscilo per proseguire.")
                    else:
                        tp2_val = round((dati.get("tp", 50) / 2) * mult, dec)
                        if dir_core == "LONG":
                            lvl_l = round(p_base + tp2_val, dec)
                            lvl_s = round((p_base - opp_val) - tp2_val, dec)
                        else:
                            lvl_l = round((p_base + opp_val) + tp2_val, dec)
                            lvl_s = round(p_base - tp2_val, dec)
                        
                        lim_l = round(lvl_l + tp2_val, dec)
                        stop_l = round(lvl_l - tp2_val, dec)
                        lim_s = round(lvl_s - tp2_val, dec)
                        stop_s = round(lvl_s + tp2_val, dec)
                    
                        if "Solo BUY" in r_anom:
                            st.info("Verrà reinserito SOLO l'ordine SAT1 OCO lato BUY.")
                            cmd_data = {"azione": "PENDENTE", "dir": "BUY", "size": s_mezzo, "livello": lvl_l, "tipo": "STOP", "lim": lim_l, "stop": stop_l, "etichetta": "[RECOVERY SAT1 OCO BUY]"}
                        elif "Solo SELL" in r_anom:
                            st.info("Verrà reinserito SOLO l'ordine SAT1 OCO lato SELL.")
                            cmd_data = {"azione": "PENDENTE", "dir": "SELL", "size": s_mezzo, "livello": lvl_s, "tipo": "STOP", "lim": lim_s, "stop": stop_s, "etichetta": "[RECOVERY SAT1 OCO SELL]"}
                        else:
                            st.info("Verranno ricalcolati e inseriti ENTRAMBI gli ordini SAT1 OCO (Buy e Sell).")
                            cmd_data = {
                                "azione": "SAT1_OCO", "size": s_mezzo, 
                                "lvl_l": lvl_l, "lim_l": lim_l, "stop_l": stop_l,
                                "lvl_s": lvl_s, "lim_s": lim_s, "stop_s": stop_s,
                                "etichetta": "[RECOVERY SAT1 OCO]"
                            }

                elif "SAT2" in r_anom:
                    if not s_dir:
                        st.error("Dati direzionali del SAT1 innescato mancanti in memoria e non rilevabili tra le posizioni aperte.")
                    else:
                        i_dir = "SELL" if s_dir == "BUY" else "BUY"
                        st.info("SAT2 è una POSIZIONE A MERCATO. Cliccando il bottone, la macchina entrerà immediatamente al prezzo live calcolando 1/4 della size Core.")
                        cmd_data = {"azione": "MERCATO", "dir": i_dir, "size": s_quarto, "lim": None, "stop": None, "etichetta": "[RECOVERY SAT2]"}

                elif "OVERGAIN" in r_anom:
                    if not s_dir or not s_price:
                        st.error("Dati direzionali del SAT1 innescato mancanti in memoria e non rilevabili tra le posizioni aperte.")
                    else:
                        i_dir = "SELL" if s_dir == "BUY" else "BUY"
                        lvl = round(s_price + tp4_val if i_dir == "SELL" else s_price - tp4_val, dec)
                        lim = s_price
                        cmd_data = {"azione": "PENDENTE", "dir": i_dir, "size": s_mezzo, "livello": lvl, "tipo": "LIMIT", "lim": lim, "stop": None, "etichetta": "[RECOVERY OVERGAIN]"}

                elif "OVERLOSS" in r_anom:
                    if not s_dir or not s_price:
                        st.error("Dati direzionali del SAT1 innescato mancanti in memoria e non rilevabili tra le posizioni aperte.")
                    else:
                        i_dir = "SELL" if s_dir == "BUY" else "BUY"
                        lvl = round(s_price - tp4_val if i_dir == "SELL" else s_price + tp4_val, dec)
                        stop = s_price
                        cmd_data = {"azione": "PENDENTE", "dir": i_dir, "size": s_quarto, "livello": lvl, "tipo": "STOP", "lim": None, "stop": stop, "etichetta": "[RECOVERY OVERLOSS]"}

                elif "ULTIMA" in r_anom:
                    f3_dir = dati.get("fase3_dir")
                    f3_current_base = dati.get("fase3_current_base")
                    f3_step = dati.get("fase3_step", 1)
                    if not f3_dir or not f3_current_base:
                        st.error("Dati Fase 3 mancanti in memoria.")
                    else:
                        d_contro = "SELL" if f3_dir == "BUY" else "BUY"
                        s_last = s_mezzo if f3_step == 1 else (s_core * 0.15)
                        lvl = round(f3_current_base + tp4_val if d_contro == "SELL" else f3_current_base - tp4_val, dec)
                        lim = f3_current_base
                        cmd_data = {"azione": "PENDENTE", "dir": d_contro, "size": s_last, "livello": lvl, "tipo": "LIMIT", "lim": lim, "stop": None, "etichetta": "[RECOVERY ULTIMA]"}

                elif "TAGLIO CORE" in r_anom:
                    f3_dir = dati.get("fase3_dir")
                    f3_step = dati.get("fase3_step", 1)
                    if not f3_dir:
                        st.error("Dati Fase 3 mancanti in memoria.")
                    else:
                        d_contro = "SELL" if f3_dir == "BUY" else "BUY"
                        s_taglio = round(s_core * 0.35, 2) if f3_step == 1 else s_core # actually we should just try to close what is there, let's use 0.35 for step 1
                        # Wait, s_taglio is handled correctly if we just provide the command
                        st.info("Il Taglio Core è un ORDINE A MERCATO per chiudere parte (o tutta) la posizione. Il motore eseguirà la chiusura parziale.")
                        cmd_data = {"azione": "MERCATO", "dir": d_contro, "size": s_taglio, "lim": None, "stop": None, "etichetta": f"[RECOVERY TAGLIO CORE STEP {f3_step}]"}
            
                if cmd_data and not recovery_error:
                    with st.container(border=True):
                        if cmd_data["azione"] == "PENDENTE":
                            oltrepassato = is_oltrepassato(cmd_data["tipo"], cmd_data["dir"], cmd_data["livello"], prezzo_live)
                        
                            st.markdown(f"**Direzione Calcolata:** `{cmd_data['dir']}` &nbsp;&nbsp;|&nbsp;&nbsp; **Size:** `{cmd_data['size']}` &nbsp;&nbsp;|&nbsp;&nbsp; **Tipo Ottimale:** `{cmd_data['tipo']}`")
                            st.markdown(f"**Livello Matematico Ideale:** <span style='font-size: 1.2rem; color: #FFD700;'>{formatta_numero(cmd_data['livello'], dec)}</span> &nbsp;&nbsp;|&nbsp;&nbsp; *(Prezzo Live attuale: {prezzo_live})*", unsafe_allow_html=True)
                        
                            st.write("")
                        
                            if oltrepassato:
                                st.error(f"⚠️ **ATTENZIONE: MERCATO SCAVALCATO.** Il prezzo attuale ({prezzo_live}) ha oltrepassato il livello ideale ({formatta_numero(cmd_data['livello'], dec)}). I server IG rifiuteranno l'inserimento di un ordine {cmd_data['tipo']}.")
                            
                                st.markdown("### Azioni di Ripristino Disponibili:")
                                st.markdown(f"**1️⃣ ATTESA TATTICA:** Piazza un ordine inverso (`LIMIT` a `{formatta_numero(cmd_data['livello'], dec)}`). Non paghi slippage. Ripristini l'esatta geometria della strategia attendendo che il prezzo faccia pullback (ritracci). Rischio: se il prezzo non torna indietro, resti scoperto.")
                                st.markdown(f"**2️⃣ COPERTURA IMMEDIATA:** Entra a `MERCATO` al prezzo attuale (`{prezzo_live}`). Chiudi subito la falla di sicurezza, ma accetti uno slippage pari alla differenza tra il prezzo ideale e quello attuale.")
                                st.markdown(f"**3️⃣ TENTATIVO STANDARD:** Prova a forzare l'ordine originale (`{cmd_data['tipo']}` a `{formatta_numero(cmd_data['livello'], dec)}`). Da usare SOLO se vedi che il prezzo sta fluttuando e potrebbe rientrare nei limiti concessi da IG proprio mentre clicchi.")
                            
                                st.write("")
                                colA, colB, colC = st.columns(3)
                            
                                trap_type = "LIMIT" if cmd_data["tipo"] == "STOP" else "STOP"
                                help_res_v = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                                
                                with colA:
                                    if st.button(f"1️⃣ Tattica: {trap_type} a {formatta_numero(cmd_data['livello'], dec)}", use_container_width=True, disabled=(not is_operativo), help=help_res_v or "Piazza la trappola attendendo il rimbalzo del mercato."):
                                        if not is_operativo:
                                            st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                            st.rerun()
                                        cmd_trap = cmd_data.copy()
                                        cmd_trap["tipo"] = trap_type
                                        cmd_trap["etichetta"] += " (LIMIT TATTICO)"
                                        piazza_restore(conto_selezionato, r_nome, cmd_trap)
                                with colB:
                                    if st.button(f"2️⃣ Copertura: MERCATO a {prezzo_live}", use_container_width=True, disabled=(not is_operativo), help=help_res_v or "Copri la posizione istantaneamente al prezzo di adesso."):
                                        if not is_operativo:
                                            st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                            st.rerun()
                                        cmd_mkt = cmd_data.copy()
                                        cmd_mkt["azione"] = "MERCATO"
                                        cmd_mkt["etichetta"] += " (FORZATURA MERCATO)"
                                        piazza_restore(conto_selezionato, r_nome, cmd_mkt)
                                with colC:
                                    if st.button(f"3️⃣ Forza: {cmd_data['tipo']} a {formatta_numero(cmd_data['livello'], dec)}", use_container_width=True, disabled=(not is_operativo), help=help_res_v or "Tenta di inviare la richiesta originale a IG."):
                                        if not is_operativo:
                                            st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                            st.rerun()
                                        piazza_restore(conto_selezionato, r_nome, cmd_data)
                            else:
                                st.success(f"🟢 **Condizioni nei parametri.** Il livello {formatta_numero(cmd_data['livello'], dec)} è piazzabile in sicurezza senza incorrere in rifiuti di IG.")
                                help_res_v = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                                if st.button(f"🚀 Invia Ordine a {formatta_numero(cmd_data['livello'], dec)}", use_container_width=True, type="primary", disabled=(not is_operativo), help=help_res_v):
                                    if not is_operativo:
                                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                        st.rerun()
                                    piazza_restore(conto_selezionato, r_nome, cmd_data)
                        elif cmd_data["azione"] == "SAT1_OCO":
                            st.markdown(f"**Ordini da Inviare:** `BUY` a {formatta_numero(cmd_data['lvl_l'], dec)} &nbsp;&nbsp;|&nbsp;&nbsp; `SELL` a {formatta_numero(cmd_data['lvl_s'], dec)} &nbsp;&nbsp;|&nbsp;&nbsp; **Size:** `{cmd_data['size']}`")
                            st.success("🟢 **Ordini Simultanei Pronti.** I livelli teorici sono stati calcolati in base alla strategia in corso.")
                            help_res_v = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                            if st.button("🚀 Invia Entrambi gli Ordini (OCO SAT1)", use_container_width=True, type="primary", disabled=(not is_operativo), help=help_res_v):
                                if not is_operativo:
                                    st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                    st.rerun()
                                piazza_restore(conto_selezionato, r_nome, cmd_data)

                        else: # MERCATO (Es. Ticket o SAT2)
                            st.markdown(f"**Direzione:** `{cmd_data.get('dir', 'N/D')}` &nbsp;&nbsp;|&nbsp;&nbsp; **Size:** `{cmd_data['size']}` &nbsp;&nbsp;|&nbsp;&nbsp; **Azione Reale:** `INGRESSO A MERCATO`")
                            help_res_v = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                            if st.button(f"🚀 Entra a MERCATO adesso (Prezzo Live: {prezzo_live})", use_container_width=True, type="primary", disabled=(not is_operativo), help=help_res_v):
                                if not is_operativo:
                                    st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                                    st.rerun()
                                piazza_restore(conto_selezionato, r_nome, cmd_data)

    if tab_statistiche is not None:
        with tab_statistiche:

            st.title("📊 Analisi Operazioni & Profitti (EUR)")
            path_storico = os.path.join(conto_selezionato, FILE_STORICO)
            if os.path.exists(path_storico):
                # Cerca prima data
                prima_data_db = None
                try:
                    df_temp = pd.read_csv(path_storico)
                    if not df_temp.empty:
                        df_temp['Data_Op'] = pd.to_datetime(df_temp['Data'], format='%Y-%m-%d %H:%M:%S').dt.date
                        prima_data_db = df_temp['Data_Op'].min()
                except:
                    pass
                
                if prima_data_db:
                    st.markdown(f"<div style='font-size: 0.9rem; color: #888; margin-bottom: 15px;'>ℹ️ <b>Prima data disponibile nel database attuale:</b> {prima_data_db.strftime('%d/%m/%Y')}</div>", unsafe_allow_html=True)
                
                pref_file = os.path.join(conto_selezionato, "preferenze_ui.json")
                prefs = {}
                if os.path.exists(pref_file):
                    try:
                        with open(pref_file, "r") as f: prefs = json.load(f)
                    except: pass
                
                saved_inizio_str = prefs.get("data_inizio", (datetime.today() - timedelta(days=30)).strftime("%Y-%m-%d"))
                saved_fine_str = prefs.get("data_fine", datetime.today().strftime("%Y-%m-%d"))
                try:
                    def_inizio = datetime.strptime(saved_inizio_str, "%Y-%m-%d").date()
                    def_fine = datetime.strptime(saved_fine_str, "%Y-%m-%d").date()
                except:
                    def_inizio = (datetime.today() - timedelta(days=30)).date()
                    def_fine = datetime.today().date()

                c_data1, c_data2 = st.columns(2)
                with c_data1:
                    data_inizio = st.date_input("📅 Data iniziale:", def_inizio, key="date_inizio")
                with c_data2:
                    data_fine = st.date_input("📅 Data finale:", def_fine, key="date_fine")
                
                if data_inizio != def_inizio or data_fine != def_fine:
                    prefs["data_inizio"] = data_inizio.strftime("%Y-%m-%d")
                    prefs["data_fine"] = data_fine.strftime("%Y-%m-%d")
                    with open(pref_file, "w") as f: json.dump(prefs, f, indent=4)
                
                st.write("")
                with st.expander("🗄️ Archiviazione Storico"):
                    st.markdown("Usa questo strumento per alleggerire la Dashboard spostando i dati vecchi in un file di archivio (`storico_archiviato.csv`), rimuovendoli dalla vista principale ma senza perderli definitivamente.")
                    prima_data_str = prima_data_db.strftime('%d/%m/%Y') if prima_data_db else "inizio"
                    max_date = datetime.today().date() - timedelta(days=1)
                
                    help_arch = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                    if st.button("🗄️ Archivia Ora", type="primary", disabled=(not is_operativo), help=help_arch):
                        if not is_operativo:
                            st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                            st.rerun()
                        try:
                            df_arch = pd.read_csv(path_storico)
                            df_arch['Data_Op'] = pd.to_datetime(df_arch['Data'], format='%Y-%m-%d %H:%M:%S').dt.date
                            mask_arch = df_arch['Data_Op'] <= data_archiviazione
                        
                            df_to_archive = df_arch.loc[mask_arch].copy()
                            df_to_keep = df_arch.loc[~mask_arch].copy()
                        
                            if not df_to_archive.empty:
                                df_to_archive = df_to_archive.drop(columns=['Data_Op'])
                                df_to_keep = df_to_keep.drop(columns=['Data_Op'])
                            
                                path_archivio = os.path.join(conto_selezionato, "storico_archiviato.csv")
                                if os.path.exists(path_archivio):
                                    df_to_archive.to_csv(path_archivio, mode='a', header=False, index=False)
                                else:
                                    df_to_archive.to_csv(path_archivio, index=False)
                                
                                df_to_keep.to_csv(path_storico, index=False)
                                st.success(f"✅ Archiviate {len(df_to_archive)} operazioni! Il database principale ora contiene {len(df_to_keep)} operazioni.")
                                time.sleep(1.5)
                                st.rerun()
                            else:
                                st.info("Non ci sono operazioni precedenti a questa data da archiviare.")
                        except Exception as e:
                            st.error(f"Errore durante l'archiviazione: {e}")
                st.write("")
            
                try:
                    df = pd.read_csv(path_storico)
                    df['Data_Operazione'] = pd.to_datetime(df['Data'], format='%Y-%m-%d %H:%M:%S').dt.date
                    mask = (df['Data_Operazione'] >= data_inizio) & (df['Data_Operazione'] <= data_fine)
                    df_filtrato = df.loc[mask].copy()
                
                    if not df_filtrato.empty:
                        st.markdown("---")
                        st.metric("💰 TOTALONE P/L NEL PERIODO", f"€ {df_filtrato['Profitto_EUR'].sum():.2f}")
                        st.markdown("---")
                    
                        def categorizza_fase(fase_str):
                            f = str(fase_str).upper()
                            if "1" in f or "MICRO" in f or "ASSICURAZIONE" in f: return "F1"
                            if "2" in f or "TICKET1" in f or "TICKET2" in f or "SAT" in f or "OVERGAIN" in f or "OVERLOSS" in f or "OG" in f or "OL" in f: return "F2"
                            if "3" in f or "ULTIMA" in f or "TAGLIO" in f or "VITTORIA" in f: return "F3"
                            return "Altro"

                        df_filtrato['MacroFase'] = df_filtrato['Fase'].apply(categorizza_fase)

                        # --- RENDIMENTO PER STRUMENTO (Sopra) ---
                        st.subheader("Rendimento per Strumento")
                    
                        pivot_strum = pd.pivot_table(df_filtrato, values='Profitto_EUR', index='Strumento', columns='MacroFase', aggfunc='sum', fill_value=0)
                    
                        for col in ['F1', 'F2', 'F3', 'Altro']:
                            if col not in pivot_strum.columns:
                                pivot_strum[col] = 0.0
                            
                        pivot_strum['P/L Tot.'] = pivot_strum[['F1', 'F2', 'F3', 'Altro']].sum(axis=1)
                        pivot_strum = pivot_strum.reset_index()
                        pivot_strum = pivot_strum[['Strumento', 'P/L Tot.', 'F1', 'F2', 'F3', 'Altro']]
                    
                        html_t1 = "<div class='table-responsive'><table class='stat-table'><thead><tr><th>STRUMENTO</th><th>P/L TOT.</th><th>F1</th><th>F2</th><th>F3</th><th>ALTRO</th></tr></thead><tbody>"
                        for _, row in pivot_strum.iterrows():
                            strum = row['Strumento']
                        
                            def format_td(val, is_bold=False):
                                if abs(val) < 0.001: return "<td></td>"
                                color_class = "text-green" if val > 0 else "text-red"
                                bold_class = "text-bold" if is_bold else ""
                                return f"<td class='{color_class} {bold_class}'>€ {val:.2f}</td>"
                            
                            td_pl = format_td(row['P/L Tot.'], is_bold=False)
                            td_f1 = format_td(row['F1'])
                            td_f2 = format_td(row['F2'])
                            td_f3 = format_td(row['F3'])
                            td_alt = format_td(row['Altro'])
                        
                            html_t1 += f"<tr><td>{strum}</td>{td_pl}{td_f1}{td_f2}{td_f3}{td_alt}</tr>"
                        html_t1 += "</tbody></table></div>"
                    
                        st.html(html_t1)
                        st.html("<br>")
                    
                        # --- RENDIMENTO PER FASE (Sotto) ---
                        st.subheader("Rendimento per Fase")
                        df_fase = df_filtrato.groupby('Fase').agg(
                            Pnl_Totale=('Profitto_EUR', 'sum'),
                            Tot_Op=('Profitto_EUR', 'count'),
                            Vincenti=('Profitto_EUR', lambda x: (x > 0).sum()),
                            Perdenti=('Profitto_EUR', lambda x: (x <= 0).sum())
                        ).reset_index()
                    
                        html_t2 = "<div class='table-responsive'><table class='stat-table'><thead><tr><th>FASE</th><th>P/L TOT.</th><th>TOT. OP.</th><th>WIN</th><th>LOSS</th><th>WIN RATE %</th></tr></thead><tbody>"
                        for _, row in df_fase.iterrows():
                            fase = row['Fase']
                            pnl = row['Pnl_Totale']
                            tot_op = row['Tot_Op']
                            win = row['Vincenti']
                            loss = row['Perdenti']
                            wr = (win / tot_op * 100) if tot_op > 0 else 0
                        
                            pnl_class = "text-green" if pnl > 0 else ("text-red" if pnl < 0 else "")
                            pnl_str = f"€ {pnl:.2f}" if abs(pnl) >= 0.001 else "€ 0.00"
                        
                            win_class = "text-green" if win > 0 else ""
                            loss_class = "text-red" if loss > 0 else ""
                            wr_class = "text-green" if wr >= 50 else ("text-red" if wr > 0 else "")
                        
                            html_t2 += f"<tr><td>{fase}</td><td class='{pnl_class}'>{pnl_str}</td><td>{tot_op}</td><td class='{win_class}'>{win}</td><td class='{loss_class}'>{loss}</td><td class='{wr_class}'>{wr:.1f}%</td></tr>"
                        html_t2 += "</tbody></table></div>"
                    
                        st.html(html_t2)
                    

                    
                    else:
                        st.info("Nessuna operazione registrata nel periodo selezionato.")
                except Exception as e:
                    st.error(f"Errore nella lettura del file storico: {e}")
            else:
                st.warning("Nessun dato statistico disponibile. Il file storico verrà creato alla prima operazione chiusa.")

    if tab_console is not None:
        with tab_console:

            @st.fragment(run_every=4)
            def renderizza_console():
                if st.session_state.get("vista_sidebar", "CONTO") == "RADAR":
                    return
                st.markdown("### 💻 Terminale di Bordo (Live)")

                motore_attivo = False
                path_stato = os.path.join(conto_selezionato, STATO_SISTEMA)
                if os.path.exists(path_stato) and (time.time() - os.path.getmtime(path_stato)) < TIMEOUT_STATO_SISTEMA_SEC:
                    motore_attivo = True
                stato = leggi_stato_sistema(conto_selezionato)

                with st.container(border=True):
                    col_info, col_btn = st.columns([3.5, 1.5], vertical_alignment="center")
                    with col_info:
                        st.markdown(f"**Stato Sistema:** {'🟢 Connesso' if motore_attivo else '🔴 Motore Offline'} &nbsp;&nbsp; | &nbsp;&nbsp; 📶 **IG API:** {'OK' if motore_attivo else 'SCONNESSO'} &nbsp;&nbsp; | &nbsp;&nbsp; 📈 **Stream:** {'Live' if motore_attivo else 'FERMO'}")
                        st.markdown(f"<div style='white-space: nowrap;'>🕒 <b>LAST:</b> {stato.get('ultimo_aggiornamento', '-')} &nbsp;|&nbsp; ⏱️ <b>Sessione:</b> {stato.get('durata_sessione', '-')}</div>", unsafe_allow_html=True)
                    with col_btn:
                        if st.button("🔄 Aggiorna dati Dashboard", width="stretch", key=f"REFRESH_{conto_selezionato}"):
                            st.rerun()
            
                try:
                    path_log = os.path.join(conto_selezionato, CONSOLE_LOG_FILE)
                    try:
                        mtime_log = datetime.fromtimestamp(os.path.getmtime(path_log))
                    except Exception:
                        mtime_log = now_it()
                    with open(path_log, "r", encoding="utf-8") as f:
                        lines = [l.strip().replace("\r", " ").replace("\n", " ") for l in f.readlines() if l.strip()]
                    
                    # Calcolo data per ciascuna riga andando a ritroso (gestione cambio mezzanotte)
                    # La data [gg/mm] viene riservata esclusivamente alla sottotab Tentativi (5)
                    tagged_reversed = []
                    cur_d = mtime_log.date()
                    last_h = None
                    for riga in reversed(lines):
                        m_dt = re.match(r"^\[(\d{1,2}/\d{1,2})\s+(\d{2}:\d{2}:\d{2})\]", riga)
                        if m_dt:
                            try:
                                g, m = map(int, m_dt.group(1).split("/"))
                                cur_d = cur_d.replace(month=m, day=g)
                            except Exception:
                                pass
                            last_h = int(m_dt.group(2).split(":")[0])
                            r_std = f"[{m_dt.group(2)}]" + riga[m_dt.end():]
                            tagged_reversed.append((r_std, riga))
                        else:
                            m_t = re.match(r"^\[(\d{2}):(\d{2}):(\d{2})\]", riga)
                            if m_t:
                                h = int(m_t.group(1))
                                if last_h is not None and h > last_h and (h - last_h) >= 12:
                                    cur_d = cur_d - timedelta(days=1)
                                last_h = h
                                d_str = cur_d.strftime("%d/%m")
                                r_con_data = f"[{d_str} {m_t.group(1)}:{m_t.group(2)}:{m_t.group(3)}]" + riga[m_t.end():]
                                tagged_reversed.append((riga, r_con_data))
                            else:
                                tagged_reversed.append((riga, riga))

                    reversed_lines = [item[0] for item in tagged_reversed]
                except FileNotFoundError:
                    reversed_lines = [f"> In attesa di connessione col Motore per {conto_selezionato}..."]
                    tagged_reversed = [(reversed_lines[0], reversed_lines[0])]
                
                def render_terminal_box(lista_righe, empty_msg="Nessun evento registrato in questa categoria."):
                    if not lista_righe:
                        st.markdown(f"<div style='color: #64748b; padding: 12px; font-style: italic;'>{empty_msg}</div>", unsafe_allow_html=True)
                        return
                    righe_html = []
                    for riga in lista_righe:
                        # Abbreviazione formato candela esteso se presente nello storico
                        riga = re.sub(r"Candela \((\w+)\) CHIUSA:[^()]*\(alle (\d{2}:\d{2}) ora italiana\)", r"Candela [\1] ore \2", riga)
                        riga_esc = riga.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                        # Evidenziazione pulita timestamp e strumento
                        riga_fmt = re.sub(
                            r"^(\[(?:\d{1,2}/\d{1,2}\s+)?\d{2}:\d{2}:\d{2}\])",
                            r"<span style='color: #64748b; font-weight: 500;'>\1</span>",
                            riga_esc
                        )
                        riga_fmt = re.sub(
                            r"(</span>\s*)(\[[A-Za-z0-9_/\s\.\-]+\])",
                            r"\1<span style='color: #38bdf8; font-weight: 600;'>\2</span>",
                            riga_fmt
                        )
                        # Evidenziazione timeframe candela
                        riga_fmt = re.sub(
                            r"(\[(?:M5|H1|H4|D|D1|MINUTE_5|HOUR|HOUR_4|DAY)\])",
                            r"<span style='color: #fb923c; font-weight: 600;'>\1</span>",
                            riga_fmt
                        )
                        riga_fmt = re.sub(
                            r"(\[PnL:\s*\+[^\]]+\])",
                            r"<span style='color: #4ade80; font-weight: 600;'>\1</span>",
                            riga_fmt
                        )
                        riga_fmt = re.sub(
                            r"(\[PnL:\s*\-[^\]]+\])",
                            r"<span style='color: #f87171; font-weight: 600;'>\1</span>",
                            riga_fmt
                        )
                        riga_fmt = re.sub(
                            r"(KJ(?:55)?:\s*[0-9\.]+)",
                            r"<span style='color: #FFFF00; font-weight: 600;'>\1</span>",
                            riga_fmt
                        )
                        riga_fmt = re.sub(
                            r"(TK:\s*[0-9\.]+)",
                            r"<span style='color: #00d2ff; font-weight: 600;'>\1</span>",
                            riga_fmt
                        )
                        riga_fmt = re.sub(
                            r"(ATR(?:21)?:\s*[0-9\.]+)",
                            r"<span style='color: #c084fc; font-weight: 600;'>\1</span>",
                            riga_fmt
                        )
                        righe_html.append(f"<div style='padding: 1px 0;'>{riga_fmt}</div>")
                    
                    logs_content = "".join(righe_html)
                    st.html(f"""
                        <div style='
                            background-color: #0f172a; 
                            color: #e2e8f0; 
                            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace; 
                            font-size: 0.80rem; 
                            padding: 8px 12px; 
                            border-radius: 6px; 
                            border: 1px solid rgba(255, 255, 255, 0.08);
                            max-height: 520px; 
                            overflow-y: auto;
                            overflow-x: auto;
                            line-height: 1.25;
                            white-space: nowrap;
                        '>
                            {logs_content}
                        </div>
                    """)

                # Suddivisione in categorie
                candele_lines = []
                core_incrementi_lines = []
                chiusure_lines = []
                conferme_lines = []
                tentativi_lines = []
                varie_lines = []

                for r_std, r_data in tagged_reversed:
                    r_up = r_std.upper()
                    # 1. Tentativi ripetuti e falliti (problematiche API IG) -> riceve r_data con [gg/mm]
                    is_tentativo = any(k in r_up for k in [
                        "TENTATIV", "RETRY", "CIRCUIT BREAKER", "FALLIT", "NON ANDAT", 
                        "RI-TENTATIV", "RATE LIMIT", "RIFIUTO API", "BACKOFF", "ATTESA 20S"
                    ]) or any(code in r_up for code in [" 403 ", "HTTP 403", "STATUS 403", "ERRORE 403", "[403]"])
                    if is_tentativo:
                        tentativi_lines.append(r_data)

                    # 2. Candele chiuse (standard senza data)
                    if "CANDELA" in r_up or "🕯️" in r_std:
                        candele_lines.append(r_std)
                    # 3. Conferme tecniche API IG / Ricevute esecuzione e protezioni BE (es. "✅ Chiusura ... eseguita", "🛡️ BE Incr ... protetto")
                    elif any(k in r_up for k in [
                        "ESEGUITA CON SUCCESSO", "ESEGUITO CON SUCCESSO", "INVIATA.", 
                        "GIÀ CHIUSA", "GIÀ LIQUIDATA", "GIA CHIUSA", "GIA LIQUIDATA", 
                        "PULIZIA [TICKET", "CONFERMA DEAL", "PROTETTO", "PROTEZIONE"
                    ]) or "🛡️" in r_std or ("CHIUSURA" in r_up and any(k in r_up for k in ["[INCREMENT_CLOSED]", "[CORE_CLOSED]", "[ORFANA]", "ESEGUIT"])):
                        conferme_lines.append(r_data)
                    # 4. Chiusure con P&L reale (uscite economiche, TP, Bancomat, FIFO, Stop TK/KJ, Trailing, ecc.)
                    elif any(k in r_up for k in [
                        "CLOSE CORE", "CLOSE INCR", "TP INCR", "BANCOMAT", 
                        "FIFO INCR", "BE INCR", "TRAILING INCR", "STOP TK", "STOP KJ", "TRAILING CORE", "PARACADUTE",
                        "CHIUSO IN PROFITTO", "CHIUSO IN STOP LOSS", "CHIUSO IN LOSS", 
                        "TARGET FASE 1 RAGGIUNTO", "LIQUIDAT", "➡️ FLAT", "CHIUSURA POSIZIONI", "[PNL:", "PNL:", "STOP MANUALE"
                    ]):
                        chiusure_lines.append(r_data)
                    # 5. Core e Incrementi (ordini ed eseguiti sia della Core che degli Incrementi) -> con data [gg/mm]
                    elif any(k in r_up for k in [
                        "INCREMENTO", "OPEN INCR", "INCR", "OPEN CORE", "CORE", 
                        "ENTRATA A MERCATO", "RESTART CORE", "RESTART LONG", "RESTART SHORT",
                        "REVERSE", "PRE-FLIGHT CHECK", "PIAZZAMENTO SAT1", "INSERISCO [SAT2]",
                        "INSERISCO ORDINE [TICKET", "FLIP DEL [TICKET", "ORDINE OVERGAIN",
                        "ORDINE OVERLOSS", "GRIGLIA ACCETTATA"
                    ]):
                        if "POSSIBILE ENTRATA" not in r_up and "RADAR" not in r_up:
                            core_incrementi_lines.append(r_data)
                    # 6. Varie (sistema, connessioni, rollover, controlli tecnici) -> con data [gg/mm]
                    else:
                        if "POSSIBILE ENTRATA" not in r_up and "RADAR" not in r_up:
                            varie_lines.append(r_data)

                sub_tabs = st.tabs([
                    "📋 Tutti", 
                    "🕯️ Candele chiuse", 
                    "🎯 Core e Incrementi", 
                    "🛑 Chiusure (P&L)", 
                    "✅ Conferme API",
                    "📊 KJ55-TK21",
                    "🔁 Tentativi (5)",
                    "⚙️ Varie"
                ])

                tab_sub_tutti, tab_sub_candele, tab_sub_core_incr, tab_sub_chiusure, tab_sub_conferme, tab_sub_kj, tab_sub_tentativi, tab_sub_varie = sub_tabs

                components.html("""
                    <script>
                    setTimeout(function() {
                        try {
                            const tabButtons = window.parent.document.querySelectorAll('div[data-testid="stTabs"] button[role="tab"]');
                            for (let b of tabButtons) {
                                if (b.innerText && b.innerText.includes("KJ55-TK21")) {
                                    const tabList = b.closest('div[role="tablist"]');
                                    if (tabList && !tabList.dataset.kjDefaultApplied) {
                                        tabList.dataset.kjDefaultApplied = "true";
                                        b.click();
                                    }
                                    break;
                                }
                            }
                        } catch(e) {}
                    }, 60);
                    </script>
                """, height=0, width=0)

                with tab_sub_tutti:
                    st.caption(f"Mostrando tutti gli eventi ({len(reversed_lines)} righe)")
                    render_terminal_box(reversed_lines)

                with tab_sub_candele:
                    col_tf, col_info = st.columns([3, 7])
                    with col_tf:
                        tf_sel = st.selectbox(
                            "Filtra Timeframe:",
                            ["Tutti", "H1", "H4", "D"],
                            key=f"sel_tf_candele_{conto_selezionato}"
                        )

                    if tf_sel == "Tutti":
                        candele_filtrate = candele_lines
                    elif tf_sel == "H1":
                        candele_filtrate = [r for r in candele_lines if "[H1]" in r.upper() or "(H1)" in r.upper() or "HOUR]" in r.upper() or "HOUR_1" in r.upper()]
                    elif tf_sel == "H4":
                        candele_filtrate = [r for r in candele_lines if "[H4]" in r.upper() or "(H4)" in r.upper() or "HOUR_4" in r.upper()]
                    elif tf_sel == "D":
                        candele_filtrate = [r for r in candele_lines if "[D]" in r.upper() or "[D1]" in r.upper() or "(D)" in r.upper() or "(D1)" in r.upper() or "DAY" in r.upper()]
                    else:
                        candele_filtrate = candele_lines

                    with col_info:
                        st.markdown(f"<div style='padding-top: 28px; color: #888; font-size: 0.82rem;'>Candele mostrate: <b>{len(candele_filtrate)}</b> (su {len(candele_lines)} chiuse totali)</div>", unsafe_allow_html=True)

                    render_terminal_box(candele_filtrate, empty_msg=f"Nessuna candela chiusa registrata per il Timeframe '{tf_sel}'.")

                with tab_sub_core_incr:
                    st.caption(f"Eventi ordini ed eseguiti Core e Incrementi: {len(core_incrementi_lines)}")
                    render_terminal_box(core_incrementi_lines, empty_msg="Nessun ingresso Core o Incremento registrato di recente.")

                with tab_sub_chiusure:
                    st.caption(f"Eventi uscite / chiusure con P&L: {len(chiusure_lines)}")
                    render_terminal_box(chiusure_lines, empty_msg="Nessuna chiusura con P&L registrata di recente.")

                with tab_sub_conferme:
                    st.caption(f"Ricevute tecniche e conferme esecuzione API IG: {len(conferme_lines)}")
                    render_terminal_box(conferme_lines, empty_msg="Nessuna conferma API registrata di recente.")

                with tab_sub_kj:
                    st.caption("Ultimo rilevamento Kijun (KJ55) e Tenkan (TK21) su tutti gli strumenti (3 Timeframe ciascuno - 33 righe)")
                    
                    tutti_strumenti_kj = [
                        "AUD/NZD", "CAD/JPY", "CHF/JPY", "EUR/JPY", "GBP/JPY", "GBP/USD", 
                        "USD/CAD", "USD/CHF", "USD/JPY", "Spot Gold", "US 500 Cash"
                    ]
                    timeframes_kj = ["H1", "H4", "D1"]
                    radar_cached_kj, _ = carica_radar_trend_dash(conto_selezionato)
                    hull_cached_kj = carica_hull_trend_dash(conto_selezionato)
                    cache_kj = carica_cache_ultimi_kj(conto_selezionato)
                    cache_modificata = False
                    
                    tf_codes_map = {"H1": "HOUR", "H4": "HOUR_4", "D1": "DAY"}
                    tf_deltas_map = {
                        "H1": timedelta(hours=1),
                        "H4": timedelta(hours=4),
                        "D1": timedelta(days=1)
                    }
                    
                    blocchi_html = []
                    for idx_s, s_nome in enumerate(tutti_strumenti_kj):
                        cfg_s = CONFIG_STRUMENTI.get(s_nome, {})
                        dec_s = cfg_s.get("decimali", 2)
                        righe_strum_html = []
                        
                        for tf in timeframes_kj:
                            tf_info = radar_cached_kj.get(s_nome, {}).get("timeframes", {}).get(tf, {})
                            kj_val = tf_info.get("kj")
                            tk_val = tf_info.get("tk")
                            atr_val = tf_info.get("atr21")
                            kj_str = f"{kj_val:.{dec_s}f}" if isinstance(kj_val, (int, float)) else "-"
                            tk_str = f"{tk_val:.{dec_s}f}" if isinstance(tk_val, (int, float)) else "-"
                            atr_str_sub = f" | ATR21: {int(round(atr_val))}" if isinstance(atr_val, (int, float)) else ""
                            
                            # 1. Fonte primaria certificata: cache persistente scritta da Motore_Trend (cache_ultimi_rilevamenti_kj.json)
                            line_match = None
                            cached_line = cache_kj.get(s_nome, {}).get(tf)
                            if cached_line and "O:" in cached_line:
                                line_match = cached_line
                                if "ATR21:" in line_match:
                                    line_match = re.sub(r"ATR21:\s*([0-9]+(?:\.[0-9]+)?)", lambda m: f"ATR21: {int(round(float(m.group(1))))}", line_match)
                                elif atr_str_sub:
                                    if " | KJ:" in line_match:
                                        line_match = line_match.replace(" | KJ:", f"{atr_str_sub} | KJ:")
                                    else:
                                        line_match += atr_str_sub
                                if "KJ:" not in line_match and kj_str != "-":
                                    line_match += f" | KJ: {kj_str}"
                                if "TK:" not in line_match and tk_str != "-":
                                    line_match += f" TK: {tk_str}"

                            # 2. Fallback: cerca nella console live recente ignorando eventuali candele piatte a mercato chiuso
                            if not line_match or "O:" not in line_match:
                                for r in reversed_lines:
                                    if f"[{s_nome}]" in r and ("Candela" in r or "🕯️" in r):
                                        if f"[{tf}]" in r or f"({tf})" in r or (tf == "D1" and ("[D]" in r or "[D1]" in r or "(D)" in r or "(D1)" in r or "DAY" in r)):
                                            mo_hl = re.search(r"H:\s*([0-9\.]+)\s+L:\s*([0-9\.]+)", r)
                                            if mo_hl and float(mo_hl.group(1)) <= float(mo_hl.group(2)):
                                                continue
                                            line_match = r
                                            if tf == "D1" and "[D]" in line_match and "[D1]" not in line_match:
                                                line_match = line_match.replace("[D]", "[D1]")
                                            break
                                if line_match and "O:" in line_match:
                                    if "ATR21:" in line_match:
                                        line_match = re.sub(r"ATR21:\s*([0-9]+(?:\.[0-9]+)?)", lambda m: f"ATR21: {int(round(float(m.group(1))))}", line_match)
                                    elif atr_str_sub:
                                        if " | KJ:" in line_match:
                                            line_match = line_match.replace(" | KJ:", f"{atr_str_sub} | KJ:")
                                        else:
                                            line_match += atr_str_sub
                                    if "KJ:" not in line_match and kj_str != "-":
                                        line_match += f" | KJ: {kj_str}"
                                    if "TK:" not in line_match and tk_str != "-":
                                        line_match += f" TK: {tk_str}"
                                    if s_nome not in cache_kj:
                                        cache_kj[s_nome] = {}
                                    if cache_kj[s_nome].get(tf) != line_match:
                                        cache_kj[s_nome][tf] = line_match
                                        cache_modificata = True
                            
                            # 3. Se non in cache (o privo di OHLC), ricostruisci dall'ultimo storico candele chiuso su disco
                            if not line_match or "O:" not in line_match:
                                tf_code = tf_codes_map.get(tf, tf)
                                tf_delta = tf_deltas_map.get(tf, timedelta(minutes=5))
                                candele_loc = carica_candele_locali_dash(conto_selezionato, s_nome, tf_code)
                                if candele_loc and len(candele_loc) > 0:
                                    last_c = candele_loc[-1]
                                    st_str = last_c.get("snapshotTime", "")
                                    try:
                                        dt = datetime.strptime(st_str, "%Y/%m/%d %H:%M:%S") + tf_delta
                                        ore_str = dt.strftime("%H:%M")
                                        ts_str = dt.strftime("%H:%M")
                                    except Exception:
                                        ore_str = "--:--"
                                        ts_str = "--:--"
                                    
                                    o_v = last_c.get("openPrice", {}).get("bid")
                                    h_v = last_c.get("highPrice", {}).get("bid")
                                    l_v = last_c.get("lowPrice", {}).get("bid")
                                    c_v = last_c.get("closePrice", {}).get("bid")
                                    
                                    if not atr_str_sub:
                                        atr_c_loc = calcola_atr_da_candele_dash(candele_loc, 21)
                                        if atr_c_loc is not None:
                                            atr_str_sub = f" | ATR21: {int(round(atr_c_loc / cfg_s.get('moltiplicatore', 0.0001)))}"

                                    if o_v is not None and h_v is not None and l_v is not None and c_v is not None:
                                        line_match = f"[{ts_str}] [{s_nome}] 🕯️[{tf}]  {ore_str} | O: {o_v:.{dec_s}f} H: {h_v:.{dec_s}f} L: {l_v:.{dec_s}f} C: {c_v:.{dec_s}f}{atr_str_sub} | KJ: {kj_str} TK: {tk_str}"
                                        if s_nome not in cache_kj:
                                            cache_kj[s_nome] = {}
                                        cache_kj[s_nome][tf] = line_match
                                        cache_modificata = True
                            
                            # 4. Fallback estremo solo se non vi è alcuna candela registrata
                            if not line_match:
                                line_match = f"[--:--] [{s_nome}] 🕯️[{tf}]{atr_str_sub} | KJ: {kj_str} TK: {tk_str}"
                            
                            # Formattazione per terminal box: rimozione della parola Candela e di ore
                            line_match = re.sub(r"Candela \((\w+)\) CHIUSA:[^()]*\(alle (\d{2}:\d{2}) ora italiana\)", r"[\1]  \2", line_match)
                            line_match = re.sub(r"🕯️\s*Candela\s*(\[[^\]]+\])\s*(?:ore\s*)?", r"🕯️\1  ", line_match)
                            line_match = re.sub(r"Candela\s*(\[[^\]]+\])\s*(?:ore\s*)?", r"\1  ", line_match)
                            line_match = re.sub(r"(🕯️\[[^\]]+\])\s*ore\s+", r"\1  ", line_match)

                            # Sostituzione timestamp iniziale con solo [HH:MM] (senza secondi e senza data)
                            line_match = re.sub(r"^\[(?:\d{1,2}/\d{1,2}\s+)?(\d{2}:\d{2})(?::\d{2})?\]", r"[\1]", line_match)
                            line_match = re.sub(r"^\[--:--(?:--)?\]", r"[--:--]", line_match)

                            riga_esc = line_match.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                            riga_fmt = re.sub(
                                r"^(\[\d{2}:\d{2}\]|\[--:--\])",
                                r"<span style='color: #64748b; font-weight: 500;'>\1</span>",
                                riga_esc
                            )
                            riga_fmt = re.sub(
                                r"(</span>\s*)(\[[A-Za-z0-9_/\s\.\-]+\])",
                                r"\1<span style='color: #38bdf8; font-weight: 600;'>\2</span>",
                                riga_fmt
                            )
                            riga_fmt = re.sub(
                                r"(\[(?:M5|H1|H4|D|D1|MINUTE_5|HOUR|HOUR_4|DAY)\])",
                                r"<span style='color: #fb923c; font-weight: 600;'>\1</span>",
                                riga_fmt
                            )
                            # ATR21 in viola chiaro (#c084fc)
                            riga_fmt = re.sub(
                                r"(ATR(?:21)?:\s*[0-9]+)",
                                r"<span style='color: #c084fc; font-weight: 600;'>\1</span>",
                                riga_fmt
                            )
                            # KJ in giallo puro (#FFFF00, non oro)
                            riga_fmt = re.sub(
                                r"(KJ(?:55)?:\s*[0-9\.\-]+)",
                                r"<span style='color: #FFFF00; font-weight: 600;'>\1</span>",
                                riga_fmt
                            )
                            # TK in azzurro (#00d2ff)
                            riga_fmt = re.sub(
                                r"(TK:\s*[0-9\.\-]+)",
                                r"<span style='color: #00d2ff; font-weight: 600;'>\1</span>",
                                riga_fmt
                            )
                            righe_strum_html.append(f"<div style='padding: 1px 0;'>{riga_fmt}</div>")
                            
                            # Riga dedicata HULL 377 per H1 (immediatamente sotto la riga H1 e sopra H4)
                            if tf == "H1":
                                hull_info = hull_cached_kj.get(s_nome, {})
                                hma_v = hull_info.get("hma377")
                                slope_v = hull_info.get("slope", "-")
                                pos_v = hull_info.get("pos_vs_hull", "-")
                                
                                # Se assente in cache, calcola al volo da storico candele HOUR locali se disponibili
                                if hma_v is None:
                                    c_h1_loc = carica_candele_locali_dash(conto_selezionato, s_nome, "HOUR")
                                    if c_h1_loc and len(c_h1_loc) >= 396:
                                        calc_h = calcola_hma377_da_candele_dash(c_h1_loc, mult=cfg_s.get("moltiplicatore", 0.0001))
                                        if calc_h:
                                            hma_v = calc_h.get("hma377")
                                            slope_v = calc_h.get("slope", "-")
                                            pos_v = calc_h.get("pos_vs_hull", "-")
                                
                                ts_m = re.match(r"^(\[\d{2}:\d{2}\]|\[--:--\])", line_match)
                                hull_ts = ts_m.group(1) if ts_m else "[--:--]"
                                hma_str = f"{hma_v:.{dec_s}f}" if isinstance(hma_v, (int, float)) else "-"
                                arrow_s = " ▲" if slope_v == "CRESCENTE" else (" ▼" if slope_v == "DECRESCENTE" else "")
                                slope_color = "#22c55e" if slope_v == "CRESCENTE" else ("#ef4444" if slope_v == "DECRESCENTE" else "#94a3b8")
                                pos_color = "#22c55e" if pos_v == "SOPRA" else ("#ef4444" if pos_v == "SOTTO" else "#eab308")
                                
                                riga_hull_fmt = (
                                    f"<span style='color: #64748b; font-weight: 500;'>{hull_ts}</span> "
                                    f"<span style='color: #38bdf8; font-weight: 600;'>[{s_nome}]</span> "
                                    f"🌊<span style='color: #fb923c; font-weight: 600;'>[H1]</span>  "
                                    f"<span style='color: #ec4899; font-weight: 600;'>HULL 377: {hma_str}</span> | "
                                    f"<span style='color: {slope_color}; font-weight: 600;'>Pendenza: {slope_v}{arrow_s}</span> | "
                                    f"<span style='color: {pos_color}; font-weight: 600;'>Prezzo: {pos_v}</span>"
                                )
                                righe_strum_html.append(f"<div style='padding: 1px 0;'>{riga_hull_fmt}</div>")

                        
                        blocco_str = "".join(righe_strum_html)
                        if idx_s < len(tutti_strumenti_kj) - 1:
                            blocco_str += "<div style='border-bottom: 1px solid rgba(255,255,255,0.12); margin: 6px 0;'></div>"
                        blocchi_html.append(blocco_str)
                    
                    if cache_modificata:
                        salva_cache_ultimi_kj(conto_selezionato, cache_kj)
                    
                    contenuto_kj_box = "".join(blocchi_html)
                    st.markdown(f"""
                        <div style='
                            background-color: #0f172a; 
                            color: #e2e8f0; 
                            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace; 
                            font-size: 0.80rem; 
                            padding: 10px 14px; 
                            border-radius: 6px; 
                            border: 1px solid rgba(255, 255, 255, 0.08);
                            max-height: 540px; 
                            overflow-y: auto;
                            overflow-x: auto;
                            line-height: 1.35;
                            white-space: nowrap;
                        '>
                            {contenuto_kj_box}
                        </div>
                    """, unsafe_allow_html=True)

                with tab_sub_tentativi:
                    tentativi_bloccati = [r for r in tentativi_lines if ("5 TENTATIVI" in r.upper() or "NON ANDATI A BUON FINE" in r.upper() or "CIRCUIT BREAKER" in r.upper() or "ARRESTO" in r.upper())]
                    st.caption(f"Registro tentativi ripetuti e problematiche API IG (Regola ferrea: max 5 tentativi) — {len(tentativi_lines)} eventi")
                    if tentativi_bloccati:
                        st.error(f"🛑 Rilevate **{len(tentativi_bloccati)}** operazioni critiche che hanno raggiunto il limite massimo di 5 tentativi falliti e sono state interrotte per sicurezza.")
                    render_terminal_box(
                        tentativi_lines, 
                        empty_msg="✅ Nessuna problematica di tentativi ripetuti o falliti: tutte le chiamate ad IG sono andate a buon fine entro i limiti di sicurezza."
                    )

                with tab_sub_varie:
                    st.caption(f"Eventi operativi e di sistema: {len(varie_lines)}")
                    render_terminal_box(varie_lines, empty_msg="Nessun evento vario registrato di recente.")
            
            renderizza_console()

    with tab_report:
        st.markdown("<h2 style='text-align: center; color: #00FFCC;'>📄 Report Giornaliero</h2>", unsafe_allow_html=True)
        st.markdown("<p style='text-align: center; color: #888; font-size: 0.9rem;'>Visualizza lo storico dei valori salvati automaticamente ogni giorno feriale alle 21:30.</p>", unsafe_allow_html=True)
        
        file_report = os.path.join(conto_selezionato, "report_giornaliero.csv") if conto_selezionato else "report_giornaliero.csv"
        
        @st.dialog("🗑️ Reset Database Report")
        def dialog_reset_db_report(f_rep, min_d, max_d, df_rep):
            st.markdown(f"Seleziona l'intervallo temporale da eliminare per il conto **{conto_selezionato}**.")
            st.markdown("<p style='font-size: 0.8rem; color: #888;'>L'eliminazione è definitiva e rimuoverà i dati storici dal file report del conto.</p>", unsafe_allow_html=True)
            
            today_d = datetime.today().date()
            c_r1, c_r2 = st.columns(2)
            with c_r1:
                res_da = st.date_input("Data Iniziale", value=min_d, min_value=min_d, max_value=today_d, key="dialog_reset_da")
            with c_r2:
                def_max = max_d if max_d <= today_d else today_d
                res_a = st.date_input("Data Finale (compresa)", value=def_max, min_value=res_da, max_value=today_d, key="dialog_reset_a")
                
            m_del = (df_rep['Data_dt'].dt.date >= res_da) & (df_rep['Data_dt'].dt.date <= res_a)
            num_del = int(m_del.sum())
            
            if num_del > 0:
                st.warning(f"⚠️ Verranno eliminati **{num_del}** record compresi tra il **{res_da}** e il **{res_a}**.")
            else:
                st.info(f"Nessun record trovato tra il {res_da} e il {res_a}.")
                
            st.markdown("<div style='margin-top: 15px;'></div>", unsafe_allow_html=True)
            btn_c1, btn_c2 = st.columns(2)
            with btn_c1:
                if st.button("❌ Annulla", key="cancel_reset_rep", use_container_width=True):
                    st.rerun()
            with btn_c2:
                help_del_rep = "Disabilitato: profilo Viewer non operativo" if not is_operativo else None
                if st.button("🗑️ Elimina Record", type="primary", key="confirm_reset_rep", use_container_width=True, disabled=(num_del == 0 or not is_operativo), help=help_del_rep):
                    if not is_operativo:
                        st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                        st.rerun()
                    df_rimasti = df_rep.loc[~m_del].drop(columns=['Data_dt', 'Capitale_Num', 'Diff_Giorno'], errors='ignore')
                    df_rimasti.to_csv(f_rep, index=False)
                    st.success(f"✅ {num_del} record eliminati con successo!")
                    time.sleep(1)
                    st.rerun()

        if os.path.exists(file_report):
            df_report = pd.read_csv(file_report)
            
            if 'Data' in df_report.columns:
                df_report = df_report.drop_duplicates(subset=['Data'], keep='last')
                df_report['Data_dt'] = pd.to_datetime(df_report['Data'], format="%Y-%m-%d", errors='coerce')
                df_report = df_report.dropna(subset=['Data_dt'])
                df_report = df_report.sort_values(by='Data_dt', ascending=True)
                df_report['Capitale_Num'] = pd.to_numeric(df_report['Capitale Totale'], errors='coerce').fillna(0.0)
                df_report['Diff_Giorno'] = df_report['Capitale_Num'].diff()
                min_date = df_report['Data_dt'].min().date() if not df_report.empty else datetime.today().date()
                max_date = df_report['Data_dt'].max().date() if not df_report.empty else datetime.today().date()
                
                c1, c2, c3 = st.columns([2, 2, 1])
                with c1:
                    da_data = st.date_input("Da data", value=min_date, key=f"rep_da_data_{conto_selezionato}")
                with c2:
                    a_data = st.date_input("A data", value=datetime.today().date(), key=f"rep_a_data_{conto_selezionato}")
                with c3:
                    st.markdown("<div style='margin-top: 28px;'></div>", unsafe_allow_html=True)
                    help_rst_db = "Disabilitato: profilo Viewer non operativo" if not is_operativo else "Elimina un intervallo di date dal DB del report"
                    if st.button("🗑️ Reset DB", key=f"btn_open_reset_db_{conto_selezionato}", use_container_width=True, disabled=(not is_operativo), help=help_rst_db):
                        if not is_operativo:
                            st.error("🛑 Profilo VIEWER: operatività disabilitata.")
                            st.rerun()
                        dialog_reset_db_report(file_report, min_date, max_date, df_report)
                
                prefs_tab = carica_preferenze(conto_selezionato)
                inv_iniziale_tab = float(st.session_state.get(f"pf_inv_input_{conto_selezionato}", prefs_tab.get("investimento_iniziale", 0.0)))
                
                st.markdown(f"""
                <div style='text-align: center; margin: 10px auto 20px auto; padding: 6px 14px; background: rgba(255,215,0,0.06); border: 1px solid rgba(255,215,0,0.25); border-radius: 8px; max-width: 440px;'>
                    <span style='color: #bbb; font-size: 0.85rem;'>💰 Investimento Iniziale di riferimento:</span>
                    <b style='color: #FFD700; font-size: 1.05rem; margin-left: 6px;'>{formatta_eur(inv_iniziale_tab)} €</b>
                </div>
                """, unsafe_allow_html=True)
                    
                mask = (df_report['Data_dt'].dt.date >= da_data) & (df_report['Data_dt'].dt.date <= a_data)
                df_filtrato = df_report.loc[mask].sort_values(by='Data_dt', ascending=False)
                
                if df_filtrato.empty:
                    st.info("Nessun dato registrato nell'intervallo di date selezionato.")
                else:
                    righe_tabella = []
                    for _, riga in df_filtrato.iterrows():
                        d_str = str(riga.get('Data', ''))
                        try:
                            cap_val = float(riga.get('Capitale Totale', 0.0))
                        except:
                            cap_val = 0.0
                        try:
                            marg_val = float(riga.get('Margine Utilizzato', 0.0))
                        except:
                            marg_val = 0.0
                        try:
                            dd_val = float(riga.get('Drawdown', 0.0))
                        except:
                            dd_val = 0.0
                            
                        # Calcolo Rendimento
                        diff_abs = cap_val - inv_iniziale_tab if inv_iniziale_tab > 0 else 0.0
                        diff_pct = (diff_abs / inv_iniziale_tab * 100.0) if inv_iniziale_tab > 0 else 0.0
                        
                        if inv_iniziale_tab <= 0:
                            rend_html = "<span style='color: #888;'>--</span>"
                        elif diff_abs > 0:
                            pct_str = f"{diff_pct:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                            rend_html = f"<span style='color: #4ade80; font-weight: 600;'>+{formatta_eur(diff_abs)} € (+{pct_str}%)</span>"
                        elif diff_abs < 0:
                            pct_str = f"{abs(diff_pct):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                            rend_html = f"<span style='color: #ff6b6b; font-weight: 600;'>-{formatta_eur(abs(diff_abs))} € (-{pct_str}%)</span>"
                        else:
                            rend_html = "<span style='color: #bbb;'>0,00 € (0,00%)</span>"

                        # Calcolo Differenza giornaliera (DIFF.)
                        diff_g = riga.get('Diff_Giorno')
                        if pd.isna(diff_g):
                            diff_html = "<span style='color: #888;'>--</span>"
                        elif diff_g > 0:
                            diff_html = f"<span style='color: #4ade80; font-weight: 600;'>+{formatta_eur(diff_g)} €</span>"
                        elif diff_g < 0:
                            diff_html = f"<span style='color: #ff6b6b; font-weight: 600;'>-{formatta_eur(abs(diff_g))} €</span>"
                        else:
                            diff_html = "<span style='color: #bbb;'>0,00 €</span>"
                            
                        # Drawdown styling
                        if dd_val < 0:
                            dd_html = f"<span style='color: #ff6b6b; font-weight: 600;'>{formatta_eur(dd_val)} €</span>"
                        elif dd_val > 0:
                            dd_html = f"<span style='color: #4ade80; font-weight: 600;'>+{formatta_eur(dd_val)} €</span>"
                        else:
                            dd_html = "<span style='color: #bbb;'>0,00 €</span>"
                            
                        cap_html = f"<span style='color: #FFD700; font-weight: 600;'>{formatta_eur(cap_val)} €</span>"
                        marg_html = f"<span style='color: #d1d4dc;'>{formatta_eur(marg_val)} €</span>"
                        
                        righe_tabella.append(f"""
                        <tr style='border-bottom: 1px solid rgba(255,255,255,0.05); font-size: 0.78rem;'>
                            <td style='padding: 6px 10px; text-align: center; color: #fff; font-weight: 500;'>{d_str}</td>
                            <td style='padding: 6px 10px; text-align: center;'>{cap_html}</td>
                            <td style='padding: 6px 10px; text-align: center;'>{diff_html}</td>
                            <td style='padding: 6px 10px; text-align: center;'>{rend_html}</td>
                            <td style='padding: 6px 10px; text-align: center;'>{marg_html}</td>
                            <td style='padding: 6px 10px; text-align: center;'>{dd_html}</td>
                        </tr>
                        """)
                        
                    tabella_report_html = f"""
                    <div class='table-responsive'>
                    <table style='width: 90%; max-width: 950px; margin: 0 auto; border-collapse: collapse; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; font-size: 0.78rem; background-color: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.08); border-radius: 8px; overflow: hidden; box-shadow: 0 4px 16px rgba(0,0,0,0.25);'>
                        <thead>
                            <tr style='background-color: rgba(0,255,204,0.08); border-bottom: 1px solid rgba(0,255,204,0.25); color: #00FFCC; text-transform: uppercase; font-size: 0.72rem; letter-spacing: 0.5px;'>
                                <th style='padding: 8px 10px; text-align: center;'>📅 Data</th>
                                <th style='padding: 8px 10px; text-align: center;'>💰 Capitale Totale</th>
                                <th style='padding: 8px 10px; text-align: center;'>📊 DIFF.</th>
                                <th style='padding: 8px 10px; text-align: center;'>📈 Rendimento (%)</th>
                                <th style='padding: 8px 10px; text-align: center;'>🔒 Margine Utilizzato</th>
                                <th style='padding: 8px 10px; text-align: center;'>📉 Drawdown</th>
                            </tr>
                        </thead>
                        <tbody>
                            {''.join(righe_tabella)}
                        </tbody>
                    </table>
                    </div>
                    """
                    st.html(tabella_report_html)
            else:
                st.dataframe(df_report, use_container_width=True, hide_index=True)
        else:
            st.info("Nessun report giornaliero disponibile al momento. Il primo salvataggio avverrà alle 21:30 (da lunedì a venerdì).")



    if tab_autorizzazioni is not None:
        with tab_autorizzazioni:
            st.markdown("## 🔐 Gestione Autorizzazioni")
            st.write("Solo il Manager ha accesso a questa sezione. Qui puoi gestire gli account Manager, Viewer e i clienti esterni **Owner**.")
            
            owner_accounts = auth_manager.get_owner_accounts()
            cartelle_ordinarie = [c for c in os.listdir() if os.path.isdir(c) and (c.endswith("_DEMO") or c.endswith("_REALE")) and c not in owner_accounts and c.upper() not in CONTI_SOLO_MANAGER]

            with st.expander("➕ Aggiungi Nuovo Utente", expanded=False):
                n_ruolo = st.selectbox("Ruolo da Creare", ["OWNER", "VIEWER", "MANAGER"], key="nuovo_ruolo_select")
                n_user = st.text_input("Nickname (Username)", key="nuovo_user_nick")
                
                if n_ruolo == "OWNER":
                    st.markdown("##### 🔑 Credenziali IG (Conto OWNER Esterno)")
                    st.caption("Configura le credenziali API IG per il conto Demo e/o Reale dell'Owner. Verranno create automaticamente le cartelle conto isolate.")
                    
                    col_d, col_r = st.columns(2)
                    with col_d:
                        st.markdown("**🧪 Conto DEMO**")
                        abilita_d = st.checkbox("Abilita Conto DEMO", value=True, key="new_o_chk_d")
                        u_d = st.text_input("IG Username (Demo)", key="new_o_u_d") if abilita_d else ""
                        p_d = st.text_input("IG Password (Demo)", type="password", key="new_o_p_d") if abilita_d else ""
                        k_d = st.text_input("IG API Key (Demo)", key="new_o_k_d") if abilita_d else ""
                    
                    with col_r:
                        st.markdown("**💼 Conto REALE**")
                        abilita_r = st.checkbox("Abilita Conto REALE", value=False, key="new_o_chk_r")
                        u_r = st.text_input("IG Username (Reale)", key="new_o_u_r") if abilita_r else ""
                        p_r = st.text_input("IG Password (Reale)", type="password", key="new_o_p_r") if abilita_r else ""
                        k_r = st.text_input("IG API Key (Reale)", key="new_o_k_r") if abilita_r else ""
                        
                    st.info("La password iniziale sarà impostata in automatico a 'init'. L'Owner la cambierà al suo primo accesso.")
                    if st.button("🚀 Crea Utente OWNER", key="btn_crea_owner", type="primary", use_container_width=True):
                        if not n_user:
                            st.error("Inserire il Nickname dell'utente.")
                        elif not (abilita_d or abilita_r):
                            st.error("Selezionare almeno un conto da abilitare (DEMO e/o REALE).")
                        else:
                            c_demo = {"attivo": abilita_d, "username": u_d, "password": p_d, "api_key": k_d} if abilita_d else None
                            c_reale = {"attivo": abilita_r, "username": u_r, "password": p_r, "api_key": k_r} if abilita_r else None
                            ok, msg = auth_manager.aggiungi_owner(n_user, credenziali_demo=c_demo, credenziali_reale=c_reale)
                            if ok:
                                st.success(msg)
                                time.sleep(0.5)
                                st.rerun()
                            else:
                                st.error(msg)
                                
                elif n_ruolo == "VIEWER":
                    st.markdown("##### 📌 Conti Abilitati in Consultazione (Flag)")
                    st.caption("Spunta i conti istituzionali/ordinari che questo Viewer potrà visualizzare:")
                    cols_nv = st.columns(min(len(cartelle_ordinarie), 4) or 1)
                    n_conti = []
                    for idx_c, acc in enumerate(cartelle_ordinarie):
                        with cols_nv[idx_c % len(cols_nv)]:
                            if st.checkbox(acc, value=True, key=f"new_v_chk_{acc}"):
                                n_conti.append(acc)
                                
                    st.info("La password iniziale sarà impostata in automatico a 'init'. L'utente dovrà cambiarla al primo accesso.")
                    if st.button("➕ Crea Utente VIEWER", key="btn_crea_viewer", type="primary", use_container_width=True):
                        if not n_user:
                            st.error("Inserire il Nickname dell'utente.")
                        elif not n_conti:
                            st.error("Selezionare almeno un conto da abilitare per il Viewer.")
                        else:
                            ok, msg = auth_manager.aggiungi_utente(n_user, "init", "VIEWER", n_conti)
                            if ok:
                                st.success(msg)
                                time.sleep(0.5)
                                st.rerun()
                            else:
                                st.error(msg)
                                
                elif n_ruolo == "MANAGER":
                    st.info("L'utente MANAGER ha piena supervisione su tutti i conti istituzionali/ordinari.")
                    st.info("La password iniziale sarà impostata in automatico a 'init'. L'utente dovrà cambiarla al primo accesso.")
                    if st.button("👑 Crea Utente MANAGER", key="btn_crea_manager", type="primary", use_container_width=True):
                        if not n_user:
                            st.error("Inserire il Nickname dell'utente.")
                        else:
                            ok, msg = auth_manager.aggiungi_utente(n_user, "init", "MANAGER", [])
                            if ok:
                                st.success(msg)
                                time.sleep(0.5)
                                st.rerun()
                            else:
                                st.error(msg)

            with st.expander("💼 Nuovo Conto IG", expanded=False):
                st.markdown("##### Configurazione Nuovo Conto IG")
                st.caption("Inserisci le credenziali API IG per attivare un nuovo conto (es. **DANY_REALE**). Verrà creata la cartella protetta con la configurazione operativa.")
                
                utenti_opt = ["Nessuno (Istituzionale)"] + list(auth_manager.get_tutti_utenti().keys())
                idx_sel = 0
                
                col_nc1, col_nc2 = st.columns(2)
                with col_nc1:
                    nuovo_conto_nome = st.text_input("Nome Conto", placeholder="es. DANY_REALE", key="inp_nuovo_conto_nome")
                    nuovo_conto_associa = st.selectbox("👤 Associa all'Utente", utenti_opt, index=idx_sel, key="sel_nuovo_conto_associa")
                with col_nc2:
                    nuovo_conto_tipo = st.selectbox("Tipo Conto", ["REALE", "DEMO"], index=0, key="sel_nuovo_conto_tipo")
                    nuovo_conto_acc_id = st.text_input("IG Account ID (Opzionale)", placeholder="FWLIT", key="inp_nuovo_conto_acc_id")
                
                col_creds1, col_creds2 = st.columns(2)
                with col_creds1:
                    nuovo_conto_user = st.text_input("IG Username", key="inp_nuovo_conto_user")
                with col_creds2:
                    nuovo_conto_pwd = st.text_input("IG Password", type="password", key="inp_nuovo_conto_pwd")
                
                nuovo_conto_key = st.text_input("IG API Key", key="inp_nuovo_conto_key")
                    
                nome_effettivo = (nuovo_conto_nome or "").strip().upper()
                if nome_effettivo and not (nome_effettivo.endswith("_DEMO") or nome_effettivo.endswith("_REALE")):
                    nome_effettivo = f"{nome_effettivo}_{nuovo_conto_tipo.upper()}"
                
                cartella_esiste = bool(nome_effettivo and os.path.exists(nome_effettivo))
                appena_creato = bool(st.session_state.get("ultimo_conto_creato") == nome_effettivo and nome_effettivo)
                
                if appena_creato:
                    st.success(f"✅ Conto **{nome_effettivo}** creato e registrato con successo! Salvataggio completato e disabilitato per evitare duplicazioni.")
                elif cartella_esiste:
                    st.info(f"ℹ️ Il conto **{nome_effettivo}** risulta già esistente a sistema. Salvataggio disabilitato.")
                
                disabilita_salva = cartella_esiste or appena_creato
                label_bottone = "✅ Conto già salvato a sistema" if disabilita_salva else "🚀 Salva Nuovo Conto"
                    
                if st.button(label_bottone, key="btn_crea_nuovo_conto", type="primary" if not disabilita_salva else "secondary", disabled=disabilita_salva, use_container_width=True):
                    if not nuovo_conto_nome.strip():
                        st.error("Specificare il nome del conto.")
                    elif not (nuovo_conto_user.strip() and nuovo_conto_pwd.strip() and nuovo_conto_key.strip()):
                        st.error("Username, Password e API Key di IG sono obbligatori.")
                    else:
                        ok_nc, msg_nc = auth_manager.crea_nuovo_conto(
                            nome_conto=nuovo_conto_nome,
                            ig_username=nuovo_conto_user,
                            ig_password=nuovo_conto_pwd,
                            ig_api_key=nuovo_conto_key,
                            ig_account_id=nuovo_conto_acc_id,
                            tipo_conto=nuovo_conto_tipo,
                            associa_a_utente=nuovo_conto_associa
                        )
                        if ok_nc:
                            st.session_state["ultimo_conto_creato"] = nome_effettivo
                            st.success(msg_nc)
                            time.sleep(0.5)
                            st.rerun()
                        else:
                            st.error(msg_nc)
            
            st.markdown("### Elenco Utenti")
            utenti = auth_manager.get_tutti_utenti()
            tutti_i_folders = [c for c in os.listdir() if os.path.isdir(c) and (c.endswith("_DEMO") or c.endswith("_REALE"))]
            cartelle_ordinarie = [c for c in tutti_i_folders if c not in owner_accounts and c.upper() not in CONTI_SOLO_MANAGER]
            
            for u, d in utenti.items():
                ruolo_u = d.get('ruolo', 'VIEWER')
                with st.container(border=True):
                    if ruolo_u in ["OWNER", "GUEST"]:
                        st.markdown(f"**👤 {u}** | Ruolo: :violet-background[**OWNER**] *(Cliente esterno autonomo)*")
                        conti_owner = d.get("conti_autorizzati", [])
                        badge_conti = " ".join([f"`{c}`" for c in conti_owner]) if conti_owner else "_Nessun conto configurato_"
                        st.markdown(f"**Conti Associati:** {badge_conti}")
                        
                        col1, col2, col3, col4 = st.columns([1.2, 1, 1, 1])
                        with col1:
                            with st.popover("🔑 Chiavi API IG", use_container_width=True):
                                st.markdown(f"#### Gestione Credenziali IG: **{u}**")
                                creds = d.get("credenziali_ig", {})
                                
                                # Pre-fill Demo
                                demo_in_creds = creds.get("DEMO", {})
                                demo_acc_name = f"{u.upper()}_DEMO"
                                env_d = auth_manager.leggi_credenziali_env(demo_acc_name)
                                cur_u_d = demo_in_creds.get("username") or env_d.get("username", "")
                                cur_p_d = demo_in_creds.get("password") or env_d.get("password", "")
                                cur_k_d = demo_in_creds.get("api_key") or env_d.get("api_key", "")
                                demo_active_init = demo_acc_name in conti_owner or bool(cur_u_d or cur_k_d)
                                
                                st.markdown("##### 🧪 Conto DEMO")
                                chk_d = st.checkbox("Conto DEMO attivo", value=demo_active_init, key=f"o_chk_d_{u}")
                                inp_u_d = st.text_input("IG Username", value=cur_u_d, key=f"o_u_d_{u}")
                                inp_p_d = st.text_input("IG Password", value=cur_p_d, type="password", key=f"o_p_d_{u}")
                                inp_k_d = st.text_input("IG API Key", value=cur_k_d, key=f"o_k_d_{u}")
                                
                                st.divider()
                                
                                # Pre-fill Reale
                                reale_in_creds = creds.get("REALE", {})
                                reale_acc_name = f"{u.upper()}_REALE"
                                env_r = auth_manager.leggi_credenziali_env(reale_acc_name)
                                cur_u_r = reale_in_creds.get("username") or env_r.get("username", "")
                                cur_p_r = reale_in_creds.get("password") or env_r.get("password", "")
                                cur_k_r = reale_in_creds.get("api_key") or env_r.get("api_key", "")
                                reale_active_init = reale_acc_name in conti_owner or bool(cur_u_r or cur_k_r)
                                
                                st.markdown("##### 💼 Conto REALE")
                                chk_r = st.checkbox("Conto REALE attivo", value=reale_active_init, key=f"o_chk_r_{u}")
                                inp_u_r = st.text_input("IG Username", value=cur_u_r, key=f"o_u_r_{u}")
                                inp_p_r = st.text_input("IG Password", value=cur_p_r, type="password", key=f"o_p_r_{u}")
                                inp_k_r = st.text_input("IG API Key", value=cur_k_r, key=f"o_k_r_{u}")
                                
                                if st.button("💾 Salva Credenziali IG", key=f"o_save_btn_{u}", type="primary", use_container_width=True):
                                    errs = []
                                    if chk_d:
                                        ok_d, msg_d = auth_manager.aggiorna_credenziali_owner(u, "DEMO", inp_u_d, inp_p_d, inp_k_d, attivo=True)
                                        if not ok_d: errs.append(msg_d)
                                    else:
                                        auth_manager.aggiorna_credenziali_owner(u, "DEMO", "", "", "", attivo=False)
                                    if chk_r:
                                        ok_r, msg_r = auth_manager.aggiorna_credenziali_owner(u, "REALE", inp_u_r, inp_p_r, inp_k_r, attivo=True)
                                        if not ok_r: errs.append(msg_r)
                                    else:
                                        auth_manager.aggiorna_credenziali_owner(u, "REALE", "", "", "", attivo=False)
                                        
                                    if errs:
                                        st.error(" | ".join(errs))
                                    else:
                                        st.success(f"Credenziali aggiornate per {u}!")
                                        time.sleep(0.5)
                                        st.rerun()
                        with col2:
                            with st.popover("✏️ Modifica Nick", use_container_width=True):
                                new_nick = st.text_input("Nuovo Nickname", value=u, key=f"nick_input_o_{u}")
                                if st.button("Conferma Nick", key=f"btn_nick_o_{u}", use_container_width=True):
                                    if new_nick and new_nick.strip() != u:
                                        ok, msg = auth_manager.rinomina_utente(u, new_nick.strip())
                                        if ok:
                                            st.success(msg)
                                            st.rerun()
                                        else:
                                            st.error(msg)
                        with col3:
                            if st.button("🔑 Reset Password", key=f"reset_o_{u}", use_container_width=True):
                                auth_manager.modifica_password(u, "init")
                                st.success(f"Password per {u} resettata a 'init'.")
                        with col4:
                            if st.button("🗑️ Elimina Owner", key=f"del_o_{u}", use_container_width=True):
                                ok, msg = auth_manager.elimina_utente(u)
                                if ok:
                                    st.success(msg)
                                    st.rerun()
                                else:
                                    st.error(msg)
                    
                    elif ruolo_u == "VIEWER":
                        st.markdown(f"**👤 {u}** | Ruolo: :blue-background[**VIEWER**]")
                        st.markdown("**Conti visibili abilitati (spunta o deseleziona i flag):**")
                        
                        cols_chk = st.columns(min(len(cartelle_ordinarie), 4) or 1)
                        sel_conti = []
                        for idx_c, acc in enumerate(cartelle_ordinarie):
                            is_chk = acc in d.get("conti_autorizzati", [])
                            with cols_chk[idx_c % len(cols_chk)]:
                                if st.checkbox(acc, value=is_chk, key=f"chk_v_{u}_{acc}"):
                                    sel_conti.append(acc)
                                    
                        col1, col2, col3, col4 = st.columns([1, 1, 1, 1])
                        with col1:
                            if st.button("💾 Salva Permessi", key=f"salva_{u}", use_container_width=True):
                                auth_manager.aggiorna_conti_utente(u, sel_conti)
                                st.success(f"Permessi aggiornati per {u}")
                        with col2:
                            with st.popover("✏️ Modifica Nick", use_container_width=True):
                                new_nick = st.text_input("Nuovo Nickname", value=u, key=f"nick_input_{u}")
                                if st.button("Conferma Nick", key=f"btn_nick_{u}", use_container_width=True):
                                    if new_nick and new_nick.strip() != u:
                                        ok, msg = auth_manager.rinomina_utente(u, new_nick.strip())
                                        if ok:
                                            if st.session_state.get("user") == u:
                                                st.session_state.user = new_nick.strip()
                                            st.success(msg)
                                            st.rerun()
                                        else:
                                            st.error(msg)
                        with col3:
                            if st.button("🔑 Reset Password", key=f"reset_{u}", use_container_width=True):
                                auth_manager.modifica_password(u, "init")
                                st.success(f"Password per {u} resettata a 'init'.")
                        with col4:
                            if st.button("🗑️ Elimina", key=f"del_{u}", use_container_width=True):
                                ok, msg = auth_manager.elimina_utente(u)
                                if ok:
                                    st.success(msg)
                                    st.rerun()
                                else:
                                    st.error(msg)
                                    
                    else:
                        # MANAGER
                        col_mgr_hdr, col_mgr_flag = st.columns([2.2, 1.8], vertical_alignment="center")
                        with col_mgr_hdr:
                            st.markdown(f"**👤 {u}** | Ruolo: :red-background[**MANAGER**]")
                            st.caption("Supervisione globale su tutti i conti aziendali/istituzionali.")
                        with col_mgr_flag:
                            val_hide_init = bool(d.get("nascondi_fiordok_reale", False))
                            new_hide = st.checkbox(
                                "🙈 Nascondi FIORDOK_REALE in sidebar",
                                value=val_hide_init,
                                key=f"chk_hide_fiordok_reale_{u}",
                            )
                            if new_hide != val_hide_init:
                                auth_manager.aggiorna_nascondi_fiordok_reale(u, new_hide)
                                if st.session_state.get("user") == u:
                                    st.session_state.nascondi_fiordok_reale = new_hide
                                st.rerun()
                        col1, col2, col3 = st.columns([1, 1, 1])
                        with col1:
                            with st.popover("✏️ Modifica Nick", use_container_width=True):
                                new_nick = st.text_input("Nuovo Nickname", value=u, key=f"nick_input_mgr_{u}")
                                if st.button("Conferma Nick", key=f"btn_nick_mgr_{u}", use_container_width=True):
                                    if new_nick and new_nick.strip() != u:
                                        ok, msg = auth_manager.rinomina_utente(u, new_nick.strip())
                                        if ok:
                                            if st.session_state.get("user") == u:
                                                st.session_state.user = new_nick.strip()
                                            st.success(msg)
                                            st.rerun()
                                        else:
                                            st.error(msg)
                        with col2:
                            if st.button("🔑 Reset Password", key=f"reset_mgr_{u}", use_container_width=True):
                                auth_manager.modifica_password(u, "init")
                                st.success(f"Password per {u} resettata a 'init'.")
                        with col3:
                            if st.button("🗑️ Elimina Manager", key=f"del_mgr_{u}", use_container_width=True):
                                ok, msg = auth_manager.elimina_utente(u)
                                if ok:
                                    st.success(msg)
                                    st.rerun()
                                else:
                                    st.error(msg)

    # --- TAB SIMULATORE ---
