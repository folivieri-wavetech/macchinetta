import copy

# Parametri congelati t=0 derivati da ORB B1 e certificati su FIORDOK_DEMO IG Italia.
# Modificabili liberamente in locale/Dashboard senza alcuna dipendenza esterna.

LEGACY_EUR_TO_USD_EPICS = {
    "CS.D.CFEGOLD.CBE.IP": "CS.D.CFEGOLD.CEB.IP",
    "IX.D.SPTRD.IBE.IP": "IX.D.SPTRD.IEB.IP",
}

DEFAULT_ONESHOT_MARKETS = [
    {
        "epic": "IX.D.DAX.IFMM.IP",
        "name": "DAX 40",
        "asset_class": "INDEX",
        "currency": "EUR",
        "fx_to_eur": 1.0,
        "contract_size": 1.0,
        "pip_value": 1.0,
        "decimali": 1,
        "min_size": 0.8,
        "max_size": 0.0,
        "size_step": 0.1,
        "min_stop_dist": 5.0,
        "min_step_dist": 1.0,
        "margin_pct": 5.0,
        "cost_pct": 0.0076,
        "timeframe_hours": 2,
        "range_start_hour_rome": 7,
        "eod_hour_rome": 19,
        "enabled": True,
    },
    {
        "epic": "IX.D.CAC.IFE.IP",
        "name": "CAC 40",
        "asset_class": "INDEX",
        "currency": "EUR",
        "fx_to_eur": 1.0,
        "contract_size": 1.0,
        "pip_value": 1.0,
        "decimali": 1,
        "min_size": 1.0,
        "max_size": 0.0,
        "size_step": 0.1,
        "min_stop_dist": 4.0,
        "min_step_dist": 1.0,
        "margin_pct": 5.0,
        "cost_pct": 0.0100,
        "range_start_hour_rome": 9,
        "eod_hour_rome": 17,
        "enabled": False,
    },
    {
        "epic": "IX.D.SMI.IFM.IP",
        "name": "SMI",
        "asset_class": "INDEX",
        "currency": "CHF",
        "fx_to_eur": 1.05,
        "contract_size": 2.0,
        "pip_value": 1.0,
        "decimali": 1,
        "min_size": 1.0,
        "max_size": 0.0,
        "size_step": 0.1,
        "min_stop_dist": 10.0,
        "min_step_dist": 5.0,
        "margin_pct": 10.0,
        "cost_pct": 0.0100,
        "range_start_hour_rome": 9,
        "eod_hour_rome": 17,
        "enabled": False,
    },
    {
        "epic": "IX.D.IBEX.IFM.IP",
        "name": "IBEX 35",
        "asset_class": "INDEX",
        "currency": "EUR",
        "fx_to_eur": 1.0,
        "contract_size": 2.0,
        "pip_value": 1.0,
        "decimali": 1,
        "min_size": 1.0,
        "max_size": 0.0,
        "size_step": 0.1,
        "min_stop_dist": 10.0,
        "min_step_dist": 1.0,
        "margin_pct": 10.0,
        "cost_pct": 0.0150,
        "range_start_hour_rome": 9,
        "eod_hour_rome": 17,
        "enabled": False,
    },
    {
        "epic": "IX.D.NASDAQ.IEB.IP",
        "name": "Nasdaq 100",
        "asset_class": "INDEX",
        "currency": "USD",
        "fx_to_eur": 0.92,
        "contract_size": 1.0,
        "pip_value": 1.0,
        "decimali": 1,
        "min_size": 1.0,
        "max_size": 0.0,
        "size_step": 0.1,
        "min_stop_dist": 4.0,
        "min_step_dist": 1.0,
        "margin_pct": 5.0,
        "cost_pct": 0.0089,
        "range_start_hour_rome": 15,
        "eod_hour_rome": 21,
        "enabled": False,
    },
    {
        "epic": "IX.D.SPTRD.IEB.IP",
        "name": "US 500 Cash",
        "asset_class": "INDEX",
        "currency": "USD",
        "fx_to_eur": 0.94,
        "contract_size": 1.0,
        "pip_value": 1.0,
        "decimali": 2,
        "min_size": 4.0,
        "max_size": 0.0,
        "size_step": 0.1,
        "min_stop_dist": 2.0,
        "min_step_dist": 1.0,
        "margin_pct": 5.0,
        "cost_pct": 0.0135,
        "timeframe_hours": 2,
        "range_start_hour_rome": 13,
        "eod_hour_rome": 22,
        "enabled": True,
    },
    {
        "epic": "CS.D.CFEGOLD.CEB.IP",
        "name": "Spot Gold",
        "asset_class": "COMMODITY",
        "currency": "USD",
        "fx_to_eur": 0.94,
        "contract_size": 1.0,
        "pip_value": 1.0,
        "decimali": 2,
        "min_size": 4.0,
        "max_size": 0.0,
        "size_step": 0.1,
        "min_stop_dist": 1.0,
        "min_step_dist": 1.0,
        "margin_pct": 5.0,
        "cost_pct": 0.0252,
        "timeframe_hours": 2,
        "range_start_hour_rome": 0,
        "eod_hour_rome": 22,
        "enabled": True,
    },
]

# Predisposizione strumenti FX (disabilitati di default al t=0, attivabili da tab OneShot per test/backtest).
DEFAULT_ONESHOT_FX_CATALOG = [
    {
        "epic": "CS.D.EURUSD.CEBM.IP",
        "name": "EUR/USD",
        "asset_class": "FX",
        "currency": "USD",
        "fx_to_eur": 0.92,
        "contract_size": 1.0,
        "pip_value": 0.0001,
        "decimali": 5,
        "min_size": 1.0,
        "max_size": 0.0,
        "size_step": 0.1,
        "min_stop_dist": 0.0004,
        "min_step_dist": 0.0001,
        "margin_pct": 3.33,
        "cost_pct": 0.006,
        "range_start_hour_rome": 8,
        "eod_hour_rome": 21,
        "enabled": False,
    },
    {
        "epic": "CS.D.GBPUSD.MINI.IP",
        "name": "GBP/USD",
        "asset_class": "FX",
        "currency": "USD",
        "fx_to_eur": 0.92,
        "contract_size": 1.0,
        "pip_value": 0.0001,
        "decimali": 5,
        "min_size": 1.0,
        "max_size": 0.0,
        "size_step": 0.1,
        "min_stop_dist": 0.0005,
        "min_step_dist": 0.0001,
        "margin_pct": 3.33,
        "cost_pct": 0.008,
        "range_start_hour_rome": 8,
        "eod_hour_rome": 21,
        "enabled": False,
    },
    {
        "epic": "CS.D.EURJPY.MINI.IP",
        "name": "EUR/JPY",
        "asset_class": "FX",
        "currency": "JPY",
        "fx_to_eur": 0.0060,
        "contract_size": 100.0,
        "pip_value": 0.01,
        "decimali": 3,
        "min_size": 1.0,
        "max_size": 0.0,
        "size_step": 0.1,
        "min_stop_dist": 0.05,
        "min_step_dist": 0.01,
        "margin_pct": 3.33,
        "cost_pct": 0.010,
        "range_start_hour_rome": 8,
        "eod_hour_rome": 21,
        "enabled": False,
    },
    {
        "epic": "CS.D.GBPJPY.MINI.IP",
        "name": "GBP/JPY",
        "asset_class": "FX",
        "currency": "JPY",
        "fx_to_eur": 0.0060,
        "contract_size": 100.0,
        "pip_value": 0.01,
        "decimali": 3,
        "min_size": 1.0,
        "max_size": 0.0,
        "size_step": 0.1,
        "min_stop_dist": 0.06,
        "min_step_dist": 0.01,
        "margin_pct": 3.33,
        "cost_pct": 0.014,
        "range_start_hour_rome": 8,
        "eod_hour_rome": 21,
        "enabled": False,
    },
]

DEFAULT_ONESHOT_CONFIG = {
    "schema_version": 14,
    "enabled": False,                # Motore spento fino ad attivazione esplicita da Dashboard
    "execution_mode": "LIVE_IG",     # LIVE_IG (DEMO_IG / REALE_IG su conto IG) | OMBRA_SIM (simulazione isolata)
    "capital_eur": 15000.0,
    "compound": False,
    "risk_per_trade_pct": 0.80,      # ~120.00 EUR su 15.000 EUR
    "max_positions": 5,
    "max_same_direction": 3,
    "max_margin_per_pos_pct": 35.0,  # Cap sicurezza margine IG per singola posizione (5.250 EUR su 15k)
    "max_total_margin_pct": 70.0,    # Massimo capitale impegnato a margine complessivo (10.500 EUR su 15k)
    "size_step": 0.1,
    "strategy": {
        "window_mode": "hourly",
        "stop_range_mult": 0.5,
        "target_r": 3.0,
        "target_mode": "r",          # "r" | "eod"
        "trailing_enabled": True,    # TRAIL_0.5
        "trail_activation_r": 0.5,
        "trail_r": 0.5,
        "trail_timeframe_hours": 1,  # Aggiorna TS a ogni chiusura H1 (dopo 1a candela)
        "max_losses_per_day_per_market": 1,  # Freno anti-frullino: max 1 stop/giorno per strumento
        "require_min_working_dist": False,   # Regola 3.5: nessun skip preventivo su pendenti, 3 tentativi reali IG
        "respect_eod": True,
        "fresh_window_max_delay_min": 10,
    },
    "markets": DEFAULT_ONESHOT_MARKETS + DEFAULT_ONESHOT_FX_CATALOG,
}


def get_default_oneshot_config() -> dict:
    """Restituisce una copia profonda della configurazione OneShot di default."""
    return copy.deepcopy(DEFAULT_ONESHOT_CONFIG)


def merge_oneshot_config(custom_cfg: dict = None) -> dict:
    """Unisce la configurazione personalizzata ai valori di default mantenendo la compatibilità."""
    cfg = get_default_oneshot_config()
    if not isinstance(custom_cfg, dict):
        return cfg
    raw_ver = int(custom_cfg.get("schema_version", 1) or 1)
    for k, v in custom_cfg.items():
        if k == "strategy" and isinstance(v, dict):
            cfg["strategy"].update(v)
        elif k == "markets" and isinstance(v, list):
            migrated = []
            for m in copy.deepcopy(v):
                if isinstance(m, dict):
                    if m.get("epic") == "CS.D.EURUSD.MINI.IP":
                        m["epic"] = "CS.D.EURUSD.CEBM.IP"
                    if raw_ver < 2:
                        m["min_size"] = max(1.0, float(m.get("min_size", 1.0) or 1.0))
                migrated.append(m)
            cfg["markets"] = migrated
        else:
            cfg[k] = copy.deepcopy(v)

    if raw_ver < 7:
        cfg["capital_eur"] = 15000.0
        cfg["risk_per_trade_pct"] = 0.75
        cfg["max_margin_per_pos_pct"] = 35.0
        cfg["max_total_margin_pct"] = 70.0
        epics_cur = {m.get("epic") for m in cfg.get("markets", []) if isinstance(m, dict)}
        mkts = list(cfg.get("markets", []))
        for tpl_ep in ("IX.D.SPTRD.IEB.IP", "CS.D.CFEGOLD.CEB.IP"):
            tpl = next((m for m in DEFAULT_ONESHOT_MARKETS if m["epic"] == tpl_ep), None)
            if tpl and tpl_ep not in epics_cur:
                fx_idx = next((i for i, m in enumerate(mkts) if m.get("asset_class") == "FX"), len(mkts))
                mkts.insert(fx_idx, copy.deepcopy(tpl))
                epics_cur.add(tpl_ep)
        active_3 = {"IX.D.DAX.IFMM.IP", "IX.D.SPTRD.IEB.IP", "CS.D.CFEGOLD.CEB.IP"}
        min_5_epics = {"IX.D.SPTRD.IEB.IP", "CS.D.CFEGOLD.CEB.IP"}
        for m in mkts:
            if not isinstance(m, dict):
                continue
            ep = m.get("epic")
            m["enabled"] = (ep in active_3)
            m["min_size"] = 5.0 if ep in min_5_epics else 1.0
            m["max_size"] = 0.0
        cfg["markets"] = mkts

    if raw_ver < 8:
        migrated_v8 = []
        seen_epics = set()
        for m in cfg.get("markets", []):
            if not isinstance(m, dict):
                continue
            m_copy = copy.deepcopy(m)
            ep = str(m_copy.get("epic", "")).strip()
            nm = str(m_copy.get("name", "")).strip()
            if ep == "IX.D.SPTRD.IBE.IP" or nm == "US 500 Cash":
                m_copy["epic"] = "IX.D.SPTRD.IEB.IP"
                m_copy["currency"] = "USD"
                m_copy["fx_to_eur"] = 0.94
                m_copy["min_stop_dist"] = max(2.0, float(m_copy.get("min_stop_dist", 2.0) or 2.0))
            elif ep == "CS.D.CFEGOLD.CBE.IP" or nm == "Spot Gold":
                m_copy["epic"] = "CS.D.CFEGOLD.CEB.IP"
                m_copy["currency"] = "USD"
                m_copy["fx_to_eur"] = 0.94
            ep_final = str(m_copy.get("epic", "")).strip()
            if ep_final in seen_epics:
                continue
            seen_epics.add(ep_final)
            migrated_v8.append(m_copy)
        cfg["markets"] = migrated_v8

    if raw_ver < 9:
        for m in cfg.get("markets", []):
            if not isinstance(m, dict):
                continue
            if str(m.get("epic", "")).strip() == "CS.D.CFEGOLD.CEB.IP" or str(m.get("name", "")).strip() == "Spot Gold":
                m["range_start_hour_rome"] = 1

    if raw_ver < 10:
        for m in cfg.get("markets", []):
            if not isinstance(m, dict):
                continue
            ep = str(m.get("epic", "")).strip()
            nm = str(m.get("name", "")).strip()
            if ep == "IX.D.DAX.IFMM.IP" or nm == "DAX 40":
                m["timeframe_hours"] = 2
                m["range_start_hour_rome"] = 8
                m["eod_hour_rome"] = 22
            elif ep == "IX.D.SPTRD.IEB.IP" or nm == "US 500 Cash":
                m["timeframe_hours"] = 2
                m["range_start_hour_rome"] = 13
                m["eod_hour_rome"] = 22
            elif ep == "CS.D.CFEGOLD.CEB.IP" or nm == "Spot Gold":
                m["timeframe_hours"] = 2
                m["range_start_hour_rome"] = 1
                m["eod_hour_rome"] = 22

    if raw_ver < 11:
        for m in cfg.get("markets", []):
            if not isinstance(m, dict):
                continue
            ep = str(m.get("epic", "")).strip()
            nm = str(m.get("name", "")).strip()
            if ep == "IX.D.DAX.IFMM.IP" or nm == "DAX 40":
                m["timeframe_hours"] = 2
                m["range_start_hour_rome"] = 7
                m["eod_hour_rome"] = 17

    if raw_ver < 12:
        cfg["compound"] = False
        cfg["risk_per_trade_pct"] = 0.80
        cfg["strategy"]["trail_activation_r"] = 0.5
        cfg["strategy"]["trail_r"] = 0.5
        cfg["strategy"]["trail_timeframe_hours"] = 1
        cfg["strategy"]["max_losses_per_day_per_market"] = 1
        for m in cfg.get("markets", []):
            if not isinstance(m, dict):
                continue
            ep = str(m.get("epic", "")).strip()
            nm = str(m.get("name", "")).strip()
            if ep == "IX.D.DAX.IFMM.IP" or nm == "DAX 40":
                m["timeframe_hours"] = 2
                m["range_start_hour_rome"] = 7
                m["eod_hour_rome"] = 19
                m["min_size"] = 0.8
            elif ep == "CS.D.CFEGOLD.CEB.IP" or nm == "Spot Gold":
                m["timeframe_hours"] = 2
                m["range_start_hour_rome"] = 0
                m["eod_hour_rome"] = 22
                m["min_size"] = 4.0
            elif ep == "IX.D.SPTRD.IEB.IP" or nm == "US 500 Cash":
                m["timeframe_hours"] = 2
                m["range_start_hour_rome"] = 13
                m["eod_hour_rome"] = 22
                m["min_size"] = 4.0

    if raw_ver < 13:
        cfg["strategy"]["require_min_working_dist"] = False
        if cfg.get("execution_mode") in (None, "", "OMBRA_SIM"):
            cfg["execution_mode"] = "LIVE_IG"

    if raw_ver < 14:
        cfg["strategy"]["target_r"] = 3.0

    for m in cfg.get("markets", []):
        if isinstance(m, dict):
            m["timeframe_hours"] = market_timeframe_hours(m)

    cfg["schema_version"] = 14
    return cfg


def resolve_oneshot_execution_mode(config_or_mode=None, conto: str = None) -> str:
    """
    Risolve la modalità operativa effettiva di OneShot:
    - 'OMBRA_SIM' se esplicitamente selezionata simulazione isolata;
    - 'REALE_IG' se in modalità live su un conto *_REALE (o forzato REALE_IG);
    - 'DEMO_IG' negli altri casi live su conto Demo.
    """
    import os

    if isinstance(config_or_mode, dict):
        raw_mode = str(config_or_mode.get("execution_mode", "LIVE_IG") or "LIVE_IG").strip().upper()
    else:
        raw_mode = str(config_or_mode or "LIVE_IG").strip().upper()

    if raw_mode == "OMBRA_SIM":
        return "OMBRA_SIM"
    if raw_mode in ("REALE", "REALE_IG"):
        return "REALE_IG"

    acc_name = str(conto or os.path.basename(os.path.abspath(os.getcwd())) or "").strip().upper()
    if "_REALE" in acc_name:
        return "REALE_IG"
    return "DEMO_IG"


def market_timeframe_hours(market: dict) -> int:
    """Restituisce l'ampiezza della candela ORB dello strumento in ore (1 = H1, 2 = H2)."""
    try:
        return max(1, min(4, int((market or {}).get("timeframe_hours", 1) or 1)))
    except Exception:
        return 1


def eur_per_price_unit(market: dict, fx_to_eur_override: float = None) -> float:
    """
    Valore in EUR di 1 contratto per una variazione prezzo unitaria (1.0).
    Uniforma Indici (contract_size/pip_value = 1/1 -> 1.0, SMI/IBEX -> 2.0)
    e FX Mini (contract_size/pip_value = 1/0.0001 o 100/0.01 = 10_000).
    """
    contract_size = float(market.get("contract_size", 1.0) or 1.0)
    pip_value = float(market.get("pip_value", 1.0) or 1.0)
    fx = float(fx_to_eur_override if fx_to_eur_override is not None else market.get("fx_to_eur", 1.0) or 1.0)
    return (contract_size / pip_value) * fx
