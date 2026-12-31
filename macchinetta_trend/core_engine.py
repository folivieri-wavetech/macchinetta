try:
    from macchinetta_trend.position_manager import PositionManager
except (ImportError, ModuleNotFoundError):
    try:
        from position_manager import PositionManager
    except (ImportError, ModuleNotFoundError):
        from .position_manager import PositionManager
from collections import deque


def calcola_parametri_stop_tf(timeframe, atr21_pips=None):
    """
    Restituisce (paracadute_pips, signal_buffer_pips) in base a Timeframe e ATR21:
    - H1 (e TF inferiori): fisso (10p paracadute, 5p candela segnale)
    - H4: ATR21 con min/max (paracadute 0.70*ATR21 in [15, 30], segnale 0.25*ATR21 in [6, 12]; fallback 20 / 10)
    - D1: ATR21 con min/max (paracadute 0.45*ATR21 in [25, 55], segnale 0.20*ATR21 in [10, 22]; fallback 40 / 20)
    """
    tf_val = str(timeframe or "HOUR").upper()
    atr_f = None
    if atr21_pips is not None:
        try:
            v = float(atr21_pips)
            if v > 0:
                atr_f = v
        except (TypeError, ValueError):
            pass

    if "HOUR_4" in tf_val or "H4" in tf_val:
        if atr_f is not None:
            return max(15, min(30, int(round(0.70 * atr_f)))), max(6, min(12, int(round(0.25 * atr_f))))
        return 20, 10

    if "DAY" in tf_val or "D1" in tf_val or tf_val == "D":
        if atr_f is not None:
            return max(25, min(55, int(round(0.45 * atr_f)))), max(10, min(22, int(round(0.20 * atr_f))))
        return 40, 20

    return 10, 5


class Candle:
    def __init__(self, open_p, high_p, low_p, close_p):
        self.open = float(open_p)
        self.high = float(high_p)
        self.low = float(low_p)
        self.close = float(close_p)
        
    def is_red(self):
        return self.close < self.open
        
    def is_green(self):
        return self.close > self.open
        
    def body_size(self):
        return abs(self.open - self.close)


class CoreEngine:
    def __init__(self, config=None):
        self.config = config or {}
        self.pm = PositionManager()
        
        # Stato del motore
        self.is_running = False
        self.current_direction = "FLAT" # "LONG", "SHORT" o "FLAT"
        self.candles = []  # Storico delle candele
        self.retracement_start_price = None # Traccia da dove parte un ritracciamento per gli incrementi cumulativi
        self.active_signal = None
        self.signal_candles_elapsed = 0
        
        # Stato Indicatori calcolati all'ultima candela chiusa
        self.current_tk = None
        self.current_kj = None
        self.trailing_sl_incr = None # Trailing SL a 20 pip da Close per tutti gli incrementi (dist TK >= 20 pip)
        self.trailing_sl_core = None # Trailing SL a 40 pip da Close per la Core (dist KJ >= 40 pip)
        self.signal_candle_active = False # True se una candela ha chiuso oltre linea guida Core
        self.signal_stop_price = None     # Livello di stop confermato Core (Minimo - 5p per LONG, Massimo + 5p per SHORT)
        self.signal_candle_tk_active = False # True se una candela ha chiuso oltre TK senza prendere il paracadute TK
        self.signal_stop_price_tk = None     # Livello di stop confermato Incrementi (Minimo - 5p per LONG, Massimo + 5p per SHORT)
        self.core_ref_line = "KJ"            # "KJ" (default) oppure "TK" se forbice > soglia
        self.core_ref_value = None           # Valore del livello attivo

        # Stato Anti-Frullo progressivo (Livello 0=Normale, 1=Sonda 25%, 2=Box Breakout)
        self.af_level = 0
        self.af_box_low = None
        self.af_box_high = None
        self.af_box_kj_ref = None
        self.af_flat_candles = 0
        self.af_escape_candles = 0
        self.af_probe_active = False
        self.af_entry_stop_price = None
        self.af_entry_stop_kind = None
        self.core_candles_elapsed = 0

    def reset_anti_frullo(self):
        """Azzera lo stato Anti-Frullo tornando al comportamento normale."""
        self.af_level = 0
        self.af_box_low = None
        self.af_box_high = None
        self.af_box_kj_ref = None
        self.af_flat_candles = 0
        self.af_escape_candles = 0
        self.af_probe_active = False
        self.af_entry_stop_price = None
        self.af_entry_stop_kind = None

    def _is_af_entry_stop_valid(self, stop_price, direction, kj=None, ref_core=None):
        """Verifica Opzione 1: lo stop iniziale AF non deve stare dal lato favorevole rispetto a KJ/ref_core."""
        if stop_price is None or not direction:
            return False
        dir_u = str(direction).upper()
        sp = float(stop_price)
        if kj is None:
            kj = self.current_kj
        if ref_core is None:
            _, ref_core = self._get_core_reference()
        if dir_u == "LONG":
            return not any(r is not None and sp > (float(r) + 1e-9) for r in (kj, ref_core))
        if dir_u == "SHORT":
            return not any(r is not None and sp < (float(r) - 1e-9) for r in (kj, ref_core))
        return False

    def compute_af_entry_stop_price(self, entry_price, direction, sl_core_pips=None, pip_val=None, kj=None, ref_core=None):
        """
        Opzione 1 Anti-Frullo: imposta lo stop iniziale AF (entry -/+ sl_core) solo se non cade
        dal lato favorevole della KJ/linea guida (LONG: <= KJ, SHORT: >= KJ).
        Altrimenti restituisce None e resta attivo esclusivamente il paracadute classico KJ.
        """
        if entry_price is None or not direction:
            return None
        if pip_val is None:
            pip_val = self.config.get("pip_value") or 0.0001
        if sl_core_pips is None:
            sl_core_pips, _, _ = self._get_stop_params_pips()
        if kj is None:
            kj = self.current_kj
        if ref_core is None:
            _, ref_core = self._get_core_reference()
        dir_u = str(direction).upper()
        if dir_u == "LONG":
            cand = float(entry_price) - (float(sl_core_pips) * float(pip_val))
        elif dir_u == "SHORT":
            cand = float(entry_price) + (float(sl_core_pips) * float(pip_val))
        else:
            return None
        return cand if self._is_af_entry_stop_valid(cand, dir_u, kj=kj, ref_core=ref_core) else None

    def _is_gold_h1(self):
        """Restituisce True esclusivamente per Spot Gold su timeframe H1."""
        nome_l = str(self.config.get("nome", "") or self.config.get("symbol", "")).strip().lower()
        tf_u = str(self.config.get("timeframe", "HOUR")).strip().upper()
        is_gold = ("gold" in nome_l)
        is_h1 = ("HOUR" in tf_u or "H1" in tf_u) and not (
            "HOUR_4" in tf_u or "H4" in tf_u or "DAY" in tf_u or "D1" in tf_u or tf_u == "D"
        )
        return is_gold and is_h1

    def compute_gold_h1_hybrid_stop_price(
        self,
        entry_price,
        direction,
        sl_core_pips=None,
        pip_val=None,
        kj=None,
        ref_core=None,
        max_risk_pips=15.0,
        min_kj_buf_pips=5.0,
    ):
        """
        Regola ibrida Spot Gold H1 (Opzione A): limita la perdita iniziale massima a 15 pip
        dall'ingresso mantenendo almeno 5 pip oltre KJ/ref_core (fino al paracadute base di 10 pip).
        Restituisce None se il paracadute base copre gia' il rischio entro 15 pip.
        """
        if not self._is_gold_h1() or entry_price is None or not direction:
            return None
        if pip_val is None:
            pip_val = self.config.get("pip_value") or 1.0
        if sl_core_pips is None:
            sl_core_pips, _, _ = self._get_stop_params_pips()
        if kj is None:
            kj = self.current_kj
        if ref_core is None:
            _, ref_core = self._get_core_reference()
        ref_use = ref_core if ref_core is not None else kj
        if ref_use is None:
            return None
        dir_u = str(direction).upper()
        ep = float(entry_price)
        ru = float(ref_use)
        pv = float(pip_val)
        if dir_u == "SHORT":
            base_sl = ru + (float(sl_core_pips) * pv)
            floor_sl = ru + (float(min_kj_buf_pips) * pv)
            cap_sl = ep + (float(max_risk_pips) * pv)
            if cap_sl >= (base_sl - 1e-9):
                return None
            cand = min(base_sl, max(cap_sl, floor_sl))
        elif dir_u == "LONG":
            base_sl = ru - (float(sl_core_pips) * pv)
            floor_sl = ru - (float(min_kj_buf_pips) * pv)
            cap_sl = ep - (float(max_risk_pips) * pv)
            if cap_sl <= (base_sl + 1e-9):
                return None
            cand = max(base_sl, min(cap_sl, floor_sl))
        else:
            return None
        return cand if self._is_af_entry_stop_valid(cand, dir_u, kj=kj, ref_core=ref_core) else None

    def compute_initial_entry_stop(
        self,
        entry_price,
        direction,
        is_af=False,
        sl_core_pips=None,
        pip_val=None,
        kj=None,
        ref_core=None,
    ):
        """
        Restituisce (stop_price, kind) per il paracadute iniziale dall'ingresso:
        - Anti-Frullo (Sonda/Box): paracadute AF +- sl_core oltre KJ/ref_core;
        - Spot Gold H1 (tutti gli ingressi senza stop AF piu' stretto): Cap 15p / min KJ +- 5p.
        """
        if is_af:
            af_sl = self.compute_af_entry_stop_price(
                entry_price, direction, sl_core_pips=sl_core_pips, pip_val=pip_val, kj=kj, ref_core=ref_core
            )
            if af_sl is not None:
                return af_sl, "af"
        gold_sl = self.compute_gold_h1_hybrid_stop_price(
            entry_price, direction, sl_core_pips=sl_core_pips, pip_val=pip_val, kj=kj, ref_core=ref_core
        )
        if gold_sl is not None:
            return gold_sl, "gold_cap"
        return None, None

    def clear_positions_to_flat(self, keep_anti_frullo=True):
        """Pulisce posizioni e segnali tornando FLAT; preserva il livello/box Anti-Frullo se richiesto."""
        self.pm = PositionManager()
        self.current_direction = "FLAT"
        self.retracement_start_price = None
        self.active_signal = None
        self.signal_candles_elapsed = 0
        self.trailing_sl_incr = None
        self.trailing_sl_core = None
        self.signal_candle_active = False
        self.signal_stop_price = None
        self.signal_candle_tk_active = False
        self.signal_stop_price_tk = None
        self.core_ref_line = "KJ"
        self.core_ref_value = None
        self.af_probe_active = False
        self.af_entry_stop_price = None
        self.af_entry_stop_kind = None
        self.core_candles_elapsed = 0
        if keep_anti_frullo:
            self.is_running = bool(self.config.get("auto_restart", False))
        else:
            self.is_running = False
            self.reset_anti_frullo()

    def reset(self):
        """Resetta lo stato della macchinetta."""
        self.clear_positions_to_flat(keep_anti_frullo=False)
        # NOTA: le candele (lo storico) NON vengono resettate perché servono agli indicatori!

    def seed_history(self, candles_list):
        """Popola lo storico iniziale prima dell'avvio."""
        self.candles = candles_list

    def start(self, current_price, direction="LONG", size_override=None, is_af=False):
        """Inizializza la macchinetta entrando a mercato con la Core nella direzione specificata."""
        self.is_running = True
        self.current_direction = direction
        self.retracement_start_price = None
        self.signal_candle_active = False
        self.signal_stop_price = None
        self.signal_candle_tk_active = False
        self.signal_stop_price_tk = None
        if self.candles:
            if self.current_tk is None:
                self.current_tk = self._calculate_donchian(self.config.get("tk_periods", 21))
            if self.current_kj is None:
                self.current_kj = self._calculate_donchian(self.config.get("kj_periods", 55))
        ref_line, ref_value = self._get_core_reference()
        self.core_ref_line = ref_line
        self.core_ref_value = ref_value
        self.core_candles_elapsed = 0
        init_sl, init_kind = self.compute_initial_entry_stop(
            current_price, direction, is_af=bool(is_af), kj=self.current_kj, ref_core=ref_value
        )
        self.af_entry_stop_price = init_sl
        self.af_entry_stop_kind = init_kind
        sz_use = size_override if size_override is not None else self.config.get("size_i")
        pos = self.pm.open_core(current_price, sz_use, direction)
        print(f"START: Eseguita Core a Mercato {direction} ({sz_use}) a Prezzo={current_price}")
        return pos


    def _calculate_donchian(self, periods):
        """Calcola la mediana (Max+Min)/2 degli ultimi N periodi (candele)."""
        if not self.candles:
            return None
        recent_candles = self.candles[-periods:] if len(self.candles) >= periods else self.candles
        valid_candles = [c for c in recent_candles if 0 < c.high < 1e8 and 0 < c.low < 1e8]
        if not valid_candles:
            return None
        highest = max(c.high for c in valid_candles)
        lowest = min(c.low for c in valid_candles)
        return (highest + lowest) / 2.0

    def _get_core_trailing_pips(self):
        """Restituisce la distanza/offset in pip per il Trailing SL Core in base al Timeframe."""
        return None

    def _get_increment_tp_pips(self):
        """Restituisce il target Take Profit in pip per gli incrementi rispetto a Tenkan (TK ± 50 pip su tutti i TF)."""
        return self.config.get("increment_tp_tk_pips", 50)

    def _get_increment_rules(self):
        """
        Restituisce le soglie Break-Even, Trailing e Take Profit per singolo incremento:
        - Commodities e Indici (Spot Gold, US 500 Cash):
            be_pips = 40, be_offset = 2, tp_pips = 50, trail_dist = 15
        - Cross Forex:
            be_pips = 25, be_offset = 1, tp_pips = 40, trail_dist = 12
        """
        nome = str(self.config.get("nome", "") or self.config.get("symbol", "")).strip().lower()
        if any(c in nome for c in ["gold", "us 500", "us500", "sp500"]):
            be_pips = self.config.get("increment_be_pips", 40)
            be_offset = self.config.get("increment_be_offset", 2)
            tp_pips = self.config.get("increment_tp_pips", None) # Rimosso TP fisso: corsa libera con Trailing Stop
            trail_dist = self.config.get("increment_trail_pips", 15)
        else:
            be_pips = self.config.get("increment_be_pips", 25)
            be_offset = self.config.get("increment_be_offset", 1)
            tp_pips = self.config.get("increment_tp_pips", None) # Rimosso TP fisso: corsa libera con Trailing Stop
            trail_dist = self.config.get("increment_trail_pips", 12)
        return be_pips, be_offset, tp_pips, trail_dist

    def _get_tk_increment_filters(self):
        """Restituisce (tolleranza_tk, max_dist_tk, min_dist_incr, min_candle_body) in pip/punti."""
        tf_val = str(self.config.get("timeframe", "HOUR")).upper()
        if "HOUR_4" in tf_val or "H4" in tf_val:
            max_dist_tk = self.config.get("max_tk_dist_pips", 50)
        else:
            max_dist_tk = self.config.get("max_tk_dist_pips", 25)
        tolleranza_tk = self.config.get("tolleranza_tk_pips", 10)
        min_dist_incr = self.config.get("min_dist_incr_pips", 10)
        min_body = self.config.get("min_body_pips", 1)
        return tolleranza_tk, max_dist_tk, min_dist_incr, min_body

    def _calculate_atr21_pips(self, periods=21):
        """Calcola l'ATR(21) di Wilder in pip dalle candele caricate."""
        if not self.candles or len(self.candles) < 2:
            return None
        pip_val = self.config.get("pip_value") or 0.0001
        trs = []
        for i in range(1, len(self.candles)):
            c_cur = self.candles[i]
            c_prv = self.candles[i - 1]
            if 0 < c_cur.high < 1e8 and 0 < c_cur.low < 1e8 and 0 < c_prv.close < 1e8:
                tr = max(c_cur.high - c_cur.low, abs(c_cur.high - c_prv.close), abs(c_cur.low - c_prv.close))
                trs.append(tr)
        if len(trs) < min(periods, 10):
            return None
        p_eff = min(periods, len(trs))
        atr_w = sum(trs[:p_eff]) / float(p_eff)
        for tr in trs[p_eff:]:
            atr_w = (atr_w * (periods - 1) + tr) / float(periods)
        return atr_w / pip_val

    def _get_atr21_effective_pips(self):
        """Restituisce l'ATR21 in pip da config o dalle candele caricate."""
        atr_pips = self.config.get("atr21_pips")
        if atr_pips is None:
            atr_pips = self._calculate_atr21_pips()
        try:
            v = float(atr_pips)
            return v if v > 0 else None
        except (TypeError, ValueError):
            return None

    def _get_stop_params_pips(self):
        """Restituisce (sl_core_pips, sl_incr_pips, signal_buf_pips) secondo TF e ATR21."""
        atr_pips = self._get_atr21_effective_pips()
        p_def, s_def = calcola_parametri_stop_tf(self.config.get("timeframe", "HOUR"), atr_pips)
        sl_core = self.config.get("sl_core_paracadute_pips")
        sl_incr = self.config.get("sl_incr_paracadute_pips")
        sig_buf = self.config.get("signal_candle_buffer_pips")
        return (
            p_def if sl_core is None else sl_core,
            p_def if sl_incr is None else sl_incr,
            s_def if sig_buf is None else sig_buf,
        )

    def _get_anti_frullo_params_pips(self, sl_core_pips):
        """
        Restituisce (max_cap_pips, max_shift_pips, max_kj_dist_pips, brk_max_dist_pips, max_flat_candles)
        calibrati su ATR21 con tetti rigidi (max 50p) anti-SL chilometrici per H1/H4/D1.
        """
        tf_val = str(self.config.get("timeframe", "HOUR")).upper()
        atr_v = self._get_atr21_effective_pips()
        is_h4 = ("HOUR_4" in tf_val or "H4" in tf_val)
        is_d1 = ("DAY" in tf_val or "D1" in tf_val or tf_val == "D")

        if is_d1:
            atr_eff = atr_v if atr_v is not None else 60.0
            max_cap = max(float(sl_core_pips) + 4.0, min(46.0, 1.5 * atr_eff))
            max_shift = max(55.0, 2.5 * float(sl_core_pips))
            max_kj_dist = max(30.0, min(50.0, round(1.5 * atr_eff, 1))) if atr_v is not None else 45.0
            brk_max_dist = min(50.0, max_cap + 4.0) if max_cap <= 46.0 else (max_cap + 4.0)
            max_flat = 5
        elif is_h4:
            atr_eff = atr_v if atr_v is not None else 28.0
            max_cap = max(float(sl_core_pips) + 4.0, min(40.0, 1.5 * atr_eff))
            max_shift = max(45.0, 2.5 * float(sl_core_pips))
            max_kj_dist = max(25.0, min(40.0, round(1.5 * atr_eff, 1))) if atr_v is not None else 35.0
            brk_max_dist = min(50.0, max(35.0, max_cap + 6.0))
            max_flat = 12
        else:
            atr_eff = atr_v if atr_v is not None else 14.0
            max_cap = min(28.0, max(16.0, 1.5 * atr_eff))
            max_shift = max(40.0, 2.5 * float(sl_core_pips))
            max_kj_dist = max(20.0, min(30.0, round(1.5 * atr_eff, 1))) if atr_v is not None else 30.0
            brk_max_dist = min(40.0, max(30.0, max_cap + 6.0))
            max_flat = 24

        return max_cap, max_shift, max_kj_dist, brk_max_dist, max_flat

    def _get_core_switch_threshold_pips(self):
        """Restituisce la soglia di distanza KJ-TK in pip per attivare lo switch Core su TK: H1=40, H4=70, Daily=100."""
        tf_val = str(self.config.get("timeframe", "HOUR")).upper()
        if "HOUR_4" in tf_val or "H4" in tf_val:
            return self.config.get("core_switch_h4_pips", 70)
        elif "DAY" in tf_val or "D1" in tf_val:
            return self.config.get("core_switch_d1_pips", 100)
        else:
            return self.config.get("core_switch_h1_pips", 40)

    def _get_core_reference(self):
        """Calcola se la Core deve fare riferimento a TK21 (se distanza > soglia) o KJ55 naturale."""
        if self.current_tk is None or self.current_kj is None:
            return "KJ", self.current_kj
        pip_val = self.config.get("pip_value") or 0.0001
        dist_pips = abs(self.current_kj - self.current_tk) / pip_val
        soglia = self._get_core_switch_threshold_pips()
        if dist_pips > (soglia - 1e-7):
            return "TK", self.current_tk
        return "KJ", self.current_kj

    def on_candle_close(self, closed_candle, next_open_price=None):
        """
        Metodo da chiamare OGNI VOLTA che si chiude una candela sul TF stabilito.
        """
        self.candles.append(closed_candle)
        if len(self.candles) > 100:
            self.candles.pop(0)
            
        events = []
        
        self.current_tk = self._calculate_donchian(self.config.get("tk_periods", 21))
        self.current_kj = self._calculate_donchian(self.config.get("kj_periods", 55))
        
        if not self.is_running:
            return events
            
        if self.current_tk is None or self.current_kj is None:
            return events
        c_close = closed_candle.close
        exec_price = next_open_price if next_open_price is not None else c_close
        tk = self.current_tk
        kj = self.current_kj

        ref_line, ref_value = self._get_core_reference()
        prev_ref = getattr(self, "core_ref_line", "KJ")
        self.core_ref_line = ref_line
        self.core_ref_value = ref_value
        ref_core = ref_value if ref_value is not None else kj

        # Se la linea di riferimento è cambiata (es. da TK è tornata sotto soglia a KJ), azzeriamo eventuale candela segnale
        if prev_ref != ref_line:
            self.signal_candle_active = False
            self.signal_stop_price = None

        pip_val = self.config.get("pip_value") or 0.0001
        min_body = self.config.get("min_body", 5) or 5
        min_body_price = min_body * pip_val
        size_max = self.config.get("size_max") or self.config.get("size_f", 10)
        core_trailing_pips = self._get_core_trailing_pips()
        sl_core_pips, _, sig_buf_pips = self._get_stop_params_pips()

        # Conteggio candele chiuse dall'apertura Core (1=barra ingresso, 2=barra neutra, >=3=incrementi attivi)
        if self.current_direction in ("LONG", "SHORT") and self.pm.get_all_core_positions():
            self.core_candles_elapsed = int(getattr(self, "core_candles_elapsed", 0) or 0) + 1
        min_wait_candles = int(self.config.get("min_candles_before_increment", 2) or 0)
        can_open_increments = (self.core_candles_elapsed > min_wait_candles)

        # --- CONFERMA TREND / PROMOZIONE SONDA ANTI-FRULLO ---
        if self.current_direction in ("LONG", "SHORT") and self.pm.get_all_core_positions():
            core_legs = self.pm.get_all_core_positions()
            tot_c_sz = sum(float(lg.size or 0) for lg in core_legs)
            core_entry_w = (sum(float(lg.entry_price or 0) * float(lg.size or 0) for lg in core_legs) / tot_c_sz) if tot_c_sz > 0 else 0.0
            conf_ok = False
            if core_entry_w > 0:
                if self.current_direction == "LONG":
                    conf_ok = (closed_candle.is_green() and c_close > ref_core and c_close > tk and (c_close - core_entry_w) >= (sig_buf_pips * pip_val))
                else:
                    conf_ok = (closed_candle.is_red() and c_close < ref_core and c_close < tk and (core_entry_w - c_close) >= (sig_buf_pips * pip_val))
            if conf_ok:
                if self.af_entry_stop_price is not None:
                    prev_kind = getattr(self, "af_entry_stop_kind", None)
                    self.af_entry_stop_price = None
                    self.af_entry_stop_kind = None
                    events.append({
                        "type": "af_entry_stop_cleared",
                        "direction": self.current_direction,
                        "price": exec_price,
                        "entry_stop_kind": prev_kind,
                    })
                if self.af_probe_active:
                    target_sz = float(self.config.get("size_i", 1) or 1)
                    add_sz = max(0.0, target_sz - tot_c_sz)
                    if abs(add_sz - round(add_sz)) < 1e-6:
                        add_sz = int(round(add_sz))
                    self.af_probe_active = False
                    self.reset_anti_frullo()
                    if add_sz > 0:
                        leg = self.pm.add_core_leg(exec_price, add_sz, self.current_direction)
                        events.append({
                            "type": "probe_promote",
                            "direction": self.current_direction,
                            "add_size": add_sz,
                            "target_size": target_sz,
                            "price": exec_price,
                            "position": leg,
                        })
                elif self.af_level > 0:
                    self.reset_anti_frullo()
            elif self.af_entry_stop_price is not None and not self._is_af_entry_stop_valid(self.af_entry_stop_price, self.current_direction, kj=kj, ref_core=ref_core):
                prev_kind = getattr(self, "af_entry_stop_kind", None)
                self.af_entry_stop_price = None
                self.af_entry_stop_kind = None
                events.append({
                    "type": "af_entry_stop_cleared",
                    "direction": self.current_direction,
                    "price": exec_price,
                    "entry_stop_kind": prev_kind,
                })
        
        # ==========================================
        # LOGICA BI-DIREZIONALE (STOP & REVERSE)
        # ==========================================
        
        if self.current_direction == "LONG":
            # --- USCITE E REVERSAL LONG ---
            # La Core corre libera ed è protetta dalla linea di riferimento attiva (KJ55 o TK21 se forbice > soglia)
            if c_close < ref_core:
                # Chiusura sotto linea guida Core: Candela Segnale! Imposta stop a Minimo - sig_buf_pips
                stop_livello = closed_candle.low - (sig_buf_pips * pip_val)
                if self.signal_candle_active and self.signal_stop_price is not None:
                    self.signal_stop_price = min(self.signal_stop_price, stop_livello)
                else:
                    self.signal_candle_active = True
                    self.signal_stop_price = stop_livello
                events.append({
                    "type": f"signal_candle_{ref_line.lower()}",
                    "direction": "LONG",
                    "stop_price": self.signal_stop_price,
                    "candle_low": closed_candle.low,
                    "ref_line": ref_line,
                    "ref_value": ref_core,
                    "buffer_pips": sig_buf_pips
                })
            else:
                # c_close >= ref_core: prezzo sopra linea guida, eventuale Candela Segnale azzerata
                self.signal_candle_active = False
                self.signal_stop_price = None

            if self.current_direction == "LONG":
                # Gestione Stop Loss Incrementi: Candela Segnale TK
                if len(self.pm.increments) > 0:
                    if c_close < tk:
                        # Chiusura sotto Tenkan: Candela Segnale TK! Imposta stop a Minimo - sig_buf_pips
                        stop_livello_tk = closed_candle.low - (sig_buf_pips * pip_val)
                        if self.signal_candle_tk_active and self.signal_stop_price_tk is not None:
                            self.signal_stop_price_tk = min(self.signal_stop_price_tk, stop_livello_tk)
                        else:
                            self.signal_candle_tk_active = True
                            self.signal_stop_price_tk = stop_livello_tk
                        events.append({
                            "type": "signal_candle_tk",
                            "direction": "LONG",
                            "stop_price": self.signal_stop_price_tk,
                            "candle_low": closed_candle.low,
                            "tk": tk,
                            "buffer_pips": sig_buf_pips
                        })
                    else:
                        # c_close >= tk: prezzo rientrato sopra TK, eventuale Candela Segnale TK azzerata
                        self.signal_candle_tk_active = False
                        self.signal_stop_price_tk = None
                else:
                    self.signal_candle_tk_active = False
                    self.signal_stop_price_tk = None

            has_cleared_increments_long = any(e.get("type") in ("increments_cleared", "reversal") for e in events)
            if self.current_direction == "LONG" and not has_cleared_increments_long:
                # Gestione Take Profit fisso disabilitata: l'incremento corre libero con Break-Even e Trailing Stop dinamico
                be_pips, be_offset_pips, tp_pips, trail_dist_pips = self._get_increment_rules()
                if tp_pips is not None:
                    tp_threshold = tp_pips * pip_val
                    inc_to_close = [p for p in list(self.pm.increments) if (c_close - p.entry_price) >= (tp_threshold - 1e-7)]
                    for inc in inc_to_close:
                        inc.close(exec_price)
                        if inc in self.pm.increments:
                            self.pm.increments.remove(inc)
                        self.pm.closed_positions.append(inc)
                        diff_p = (c_close - inc.entry_price) / pip_val
                        gained_pips = int(round(diff_p)) if round(diff_p, 1).is_integer() else round(diff_p, 1)
                        events.append({
                            "type": "tp_increment",
                            "pnl": inc.pnl,
                            "price": exec_price,
                            "ticket": inc.ticket,
                            "size": inc.size,
                            "direction": "LONG",
                            "tp_pips": gained_pips
                        })
                    if inc_to_close:
                        self.retracement_start_price = None

                # --- INGRESSI INCREMENTO LONG ---
                if can_open_increments and self.config.get("incrementi_attivi", True):
                    tol_pips, max_tk_dist_pips, min_dist_pips, min_body_pips = self._get_tk_increment_filters()
                    tolleranza_tk = tol_pips * pip_val
                    max_dist_tk = max_tk_dist_pips * pip_val
                    min_dist_incr = min_dist_pips * pip_val
                    min_body = min_body_pips * pip_val

                    if closed_candle.open > (tk - tolleranza_tk) and c_close >= (tk - tolleranza_tk - 1e-7) and (c_close - tk) <= (max_dist_tk + 1e-7):
                        # Candela rossa di almeno min_body pip
                        if (closed_candle.open - closed_candle.close) >= (min_body - 1e-7):
                            entry_price = exec_price
                            troppo_vicino = any(abs(entry_price - inc.entry_price) < (min_dist_incr - 1e-7) for inc in self.pm.increments)
                            if troppo_vicino:
                                self.retracement_start_price = None
                            else:
                                scala = int(self.config.get("scala", 1) or 1)
                                while self.pm.total_active_size() + scala > size_max and len(self.pm.increments) > 0:
                                    best = self.pm.force_close_best_increment(entry_price)
                                    if best:
                                        events.append({
                                            "type": "fifo_close", 
                                            "pnl": best.pnl, 
                                            "price": entry_price, 
                                            "ticket": best.ticket, 
                                            "size": best.size,
                                            "direction": "LONG"
                                        })
                                    else:
                                        break
                                pos = self.pm.open_increment(entry_price, size=scala, direction="LONG")
                                events.append({"type": "increment_opened", "price": entry_price, "direction": "LONG", "position": pos})
                                self.retracement_start_price = None
                        else:
                            self.retracement_start_price = None # Ritracciamento interrotto da candela verde
                    else:
                        self.retracement_start_price = None # Fuori dai paletti
                else:
                    self.retracement_start_price = None

        elif self.current_direction == "SHORT":
            # --- USCITE E REVERSAL SHORT ---
            # La Core corre libera ed è protetta dalla linea di riferimento attiva (KJ55 o TK21 se forbice > soglia)
            ref_core = ref_value if ref_value is not None else kj
            if c_close > ref_core:
                # Chiusura sopra linea guida Core: Candela Segnale! Imposta stop a Massimo + sig_buf_pips
                stop_livello = closed_candle.high + (sig_buf_pips * pip_val)
                if self.signal_candle_active and self.signal_stop_price is not None:
                    self.signal_stop_price = max(self.signal_stop_price, stop_livello)
                else:
                    self.signal_candle_active = True
                    self.signal_stop_price = stop_livello
                events.append({
                    "type": f"signal_candle_{ref_line.lower()}",
                    "direction": "SHORT",
                    "stop_price": self.signal_stop_price,
                    "candle_high": closed_candle.high,
                    "ref_line": ref_line,
                    "ref_value": ref_core,
                    "buffer_pips": sig_buf_pips
                })
            else:
                # c_close <= ref_core: prezzo rientrato sotto linea guida, eventuale Candela Segnale azzerata
                self.signal_candle_active = False
                self.signal_stop_price = None

            if self.current_direction == "SHORT":
                # Gestione Stop Loss Incrementi: Candela Segnale TK
                if len(self.pm.increments) > 0:
                    if c_close > tk:
                        # Chiusura sopra Tenkan: Candela Segnale TK! Imposta stop a Massimo + sig_buf_pips
                        stop_livello_tk = closed_candle.high + (sig_buf_pips * pip_val)
                        if self.signal_candle_tk_active and self.signal_stop_price_tk is not None:
                            self.signal_stop_price_tk = max(self.signal_stop_price_tk, stop_livello_tk)
                        else:
                            self.signal_candle_tk_active = True
                            self.signal_stop_price_tk = stop_livello_tk
                        events.append({
                            "type": "signal_candle_tk",
                            "direction": "SHORT",
                            "stop_price": self.signal_stop_price_tk,
                            "candle_high": closed_candle.high,
                            "tk": tk,
                            "buffer_pips": sig_buf_pips
                        })
                    else:
                        # c_close in zona TK o sotto: eventuale Candela Segnale TK azzerata
                        self.signal_candle_tk_active = False
                        self.signal_stop_price_tk = None
                else:
                    self.signal_candle_tk_active = False
                    self.signal_stop_price_tk = None

            has_cleared_increments_short = any(e.get("type") in ("increments_cleared", "reversal") for e in events)
            if self.current_direction == "SHORT" and not has_cleared_increments_short:
                # Gestione Take Profit fisso disabilitata: l'incremento corre libero con Break-Even e Trailing Stop dinamico
                be_pips, be_offset_pips, tp_pips, trail_dist_pips = self._get_increment_rules()
                if tp_pips is not None:
                    tp_threshold = tp_pips * pip_val
                    inc_to_close = [p for p in list(self.pm.increments) if (p.entry_price - c_close) >= (tp_threshold - 1e-7)]
                    for inc in inc_to_close:
                        inc.close(exec_price)
                        if inc in self.pm.increments:
                            self.pm.increments.remove(inc)
                        self.pm.closed_positions.append(inc)
                        diff_p = (inc.entry_price - c_close) / pip_val
                        gained_pips = int(round(diff_p)) if round(diff_p, 1).is_integer() else round(diff_p, 1)
                        events.append({
                            "type": "tp_increment",
                            "pnl": inc.pnl,
                            "price": exec_price,
                            "ticket": inc.ticket,
                            "size": inc.size,
                            "direction": "SHORT",
                            "tp_pips": gained_pips
                        })
                    if inc_to_close:
                        self.retracement_start_price = None

                # --- INGRESSI INCREMENTO SHORT ---
                if can_open_increments and self.config.get("incrementi_attivi", True):
                    tol_pips, max_tk_dist_pips, min_dist_pips, min_body_pips = self._get_tk_increment_filters()
                    tolleranza_tk = tol_pips * pip_val
                    max_dist_tk = max_tk_dist_pips * pip_val
                    min_dist_incr = min_dist_pips * pip_val
                    min_body = min_body_pips * pip_val

                    if closed_candle.open < (tk + tolleranza_tk) and c_close <= (tk + tolleranza_tk + 1e-7) and (tk - c_close) <= (max_dist_tk + 1e-7):
                        # Candela verde di almeno min_body pip
                        if (closed_candle.close - closed_candle.open) >= (min_body - 1e-7):
                            entry_price = exec_price
                            troppo_vicino = any(abs(entry_price - inc.entry_price) < (min_dist_incr - 1e-7) for inc in self.pm.increments)
                            if troppo_vicino:
                                self.retracement_start_price = None
                            else:
                                scala = int(self.config.get("scala", 1) or 1)
                                while self.pm.total_active_size() + scala > size_max and len(self.pm.increments) > 0:
                                    best = self.pm.force_close_best_increment(entry_price)
                                    if best:
                                        events.append({
                                            "type": "fifo_close", 
                                            "pnl": best.pnl, 
                                            "price": entry_price, 
                                            "ticket": best.ticket, 
                                            "size": best.size,
                                            "direction": "SHORT"
                                        })
                                    else:
                                        break
                                pos = self.pm.open_increment(entry_price, size=scala, direction="SHORT")
                                events.append({"type": "increment_opened", "price": entry_price, "direction": "SHORT", "position": pos})
                                self.retracement_start_price = None
                        else:
                            self.retracement_start_price = None # Ritracciamento interrotto da candela rossa
                    else:
                        self.retracement_start_price = None # Fuori dai paletti
                else:
                    self.retracement_start_price = None

        # --- VALUTAZIONE INGRESSO DA STATO FLAT (AUTO-RESTART + ANTI-FRULLO INTEGRATO) ---
        if self.current_direction == "FLAT":
            if not self.config.get("auto_restart", False):
                return events

            pip_val = self.config.get("pip_value") or 0.0001
            sl_core_pips, _, sig_buf_pips = self._get_stop_params_pips()
            _, max_shift_pips, dyn_max_kj_pips, brk_max_dist_pips, max_flat_candles = self._get_anti_frullo_params_pips(sl_core_pips)
            cfg_max_d = self.config.get("max_kj_distance")
            max_dist = (float(cfg_max_d) if cfg_max_d is not None else dyn_max_kj_pips) * pip_val
            brk_max_dist = brk_max_dist_pips * pip_val

            # Decadimento automatico box obsoleto se KJ esce dalla Box, si sposta oltre soglia,
            # passano N candele FLAT, oppure il prezzo "scappa via" oltre distanza max per 2 candele consecutive
            if self.af_level >= 1:
                self.af_flat_candles += 1
                escape_dist = brk_max_dist if self.af_level == 2 else max_dist
                if abs(exec_price - kj) > (escape_dist + 1e-9):
                    self.af_escape_candles = int(getattr(self, "af_escape_candles", 0) or 0) + 1
                else:
                    self.af_escape_candles = 0
                max_shift = max_shift_pips * pip_val
                kj_out_of_box = (
                    self.af_level == 2
                    and ((self.af_box_high is not None and kj > (self.af_box_high + 1e-9)) or (self.af_box_low is not None and kj < (self.af_box_low - 1e-9)))
                )
                if (
                    kj_out_of_box
                    or (self.af_box_kj_ref is not None and abs(kj - self.af_box_kj_ref) > max_shift)
                    or self.af_flat_candles > max_flat_candles
                    or self.af_escape_candles >= 2
                ):
                    self.reset_anti_frullo()

            def _clean_sz(v):
                fv = float(v or 1)
                return int(round(fv)) if abs(fv - round(fv)) < 1e-6 else round(fv, 2)

            def _fire_auto_start(dir_trig, reason_lbl, force_full=False):
                full_sz = _clean_sz(self.config.get("size_i", 1))
                is_af_entry = False
                if self.af_level == 1 and not force_full:
                    probe_sz = max(1, int(round(full_sz * 0.25))) if isinstance(full_sz, int) else round(max(0.1, full_sz * 0.25), 2)
                    self.af_probe_active = (probe_sz < full_sz)
                    is_af_entry = True
                    entry_sz_use = probe_sz
                elif self.af_level == 2 and force_full:
                    self.af_probe_active = False
                    is_af_entry = True
                    entry_sz_use = full_sz
                else:
                    self.af_probe_active = False
                    entry_sz_use = full_sz
                self.start(exec_price, dir_trig, size_override=entry_sz_use, is_af=is_af_entry)
                events.append({
                    "type": "auto_start",
                    "direction": dir_trig,
                    "price": exec_price,
                    "size": entry_sz_use,
                    "is_probe": self.af_probe_active,
                    "af_level": self.af_level,
                    "entry_stop_price": self.af_entry_stop_price,
                    "entry_stop_kind": self.af_entry_stop_kind,
                    "reason": reason_lbl,
                })
                self.active_signal = None
                self.signal_candles_elapsed = 0

            # Livello 2: Modalita Box Breakout Anti-Frullo (zero ingressi dentro il laterale!)
            if self.af_level == 2 and self.af_box_low is not None and self.af_box_high is not None:
                min_brk_body = max(3.0, float(sig_buf_pips) * 0.6) * pip_val
                brk_long = (
                    c_close > self.af_box_high
                    and c_close > kj and c_close > tk
                    and (c_close - closed_candle.open) >= (min_brk_body - 1e-7)
                    and abs(exec_price - kj) <= brk_max_dist
                )
                brk_short = (
                    c_close < self.af_box_low
                    and c_close < kj and c_close < tk
                    and (closed_candle.open - c_close) >= (min_brk_body - 1e-7)
                    and abs(kj - exec_price) <= brk_max_dist
                )
                if brk_long or brk_short:
                    _fire_auto_start("LONG" if brk_long else "SHORT", "anti_frullo_box_breakout", force_full=True)
                else:
                    self.active_signal = None
                    self.signal_candles_elapsed = 0
                return events

            # Livello 0 (Normale) o Livello 1 (Sonda 25%)
            is_long_cond = c_close > kj and closed_candle.is_green()
            is_short_cond = c_close < kj and closed_candle.is_red()
            max_delay = self.config.get("max_entry_delay") or 5

            if is_long_cond:
                if self.active_signal != "LONG":
                    self.active_signal = "LONG"
                    self.signal_candles_elapsed = 0
                self.signal_candles_elapsed += 1
                if abs(exec_price - kj) <= max_dist and self.signal_candles_elapsed <= max_delay:
                    _fire_auto_start("LONG", "rottura_kj_candela_verde")
            elif is_short_cond:
                if self.active_signal != "SHORT":
                    self.active_signal = "SHORT"
                    self.signal_candles_elapsed = 0
                self.signal_candles_elapsed += 1
                if abs(kj - exec_price) <= max_dist and self.signal_candles_elapsed <= max_delay:
                    _fire_auto_start("SHORT", "rottura_kj_candela_rossa")
            else:
                self.active_signal = None
                self.signal_candles_elapsed = 0

        return events

    def _handle_core_stop_anti_frullo(self, stop_price, close_ev, ref_core, kj, pip_val, sl_core_pips):
        """Aggiorna lo stato Anti-Frullo alla chiusura forzata di una Core."""
        was_probe = bool(self.af_probe_active)
        self.af_probe_active = False
        self.af_entry_stop_price = None
        self.af_entry_stop_kind = None

        if not self.config.get("auto_restart", False):
            self.reset_anti_frullo()
            return

        net_pnl = float((close_ev or {}).get("pnl", 0.0) or 0.0)
        if net_pnl >= 0:
            self.reset_anti_frullo()
            return

        max_cap_pips, _, _, _, _ = self._get_anti_frullo_params_pips(sl_core_pips)
        min_half = max(12.0, float(sl_core_pips)) * pip_val
        max_cap = max_cap_pips * pip_val
        recent = self.candles[-4:] if self.candles else []
        hi_vals = [c.high for c in recent] + [float(stop_price), float(ref_core) + min_half]
        lo_vals = [c.low for c in recent] + [float(stop_price), float(ref_core) - min_half]
        cand_hi = min(max(hi_vals), float(ref_core) + max_cap)
        cand_lo = max(min(lo_vals), float(ref_core) - max_cap)

        if self.af_level == 0 and not was_probe:
            self.af_level = 1
            self.af_box_high = cand_hi
            self.af_box_low = cand_lo
        else:
            self.af_level = 2
            self.af_box_high = min(max(self.af_box_high, cand_hi) if self.af_box_high is not None else cand_hi, float(ref_core) + max_cap)
            self.af_box_low = max(min(self.af_box_low, cand_lo) if self.af_box_low is not None else cand_lo, float(ref_core) - max_cap)

        self.af_box_kj_ref = kj if kj is not None else ref_core
        self.af_flat_candles = 0
        self.af_escape_candles = 0

    def _close_core_on_stop(self, events, current_price, ref_core, kj, pip_val, sl_core_pips, reason, extra=None):
        """Chiude Core + Incrementi sullo stop live e transiziona a FLAT."""
        self.trailing_sl_core = None
        self.trailing_sl_incr = None
        self.signal_candle_active = False
        self.signal_stop_price = None
        self.signal_candle_tk_active = False
        self.signal_stop_price_tk = None
        events.extend(self.pm.close_all_increments(current_price))
        ev = self.pm.close_core(current_price)
        if ev:
            events.append(ev)
        self._handle_core_stop_anti_frullo(current_price, ev, ref_core, kj, pip_val, sl_core_pips)
        rev = {"type": "reversal", "reason": reason, "new_direction": "FLAT", "price": current_price}
        if extra:
            rev.update(extra)
        events.append(rev)
        self.current_direction = "FLAT"
        self.core_ref_line = "KJ"
        self.core_ref_value = None
        self.retracement_start_price = None
        self.core_candles_elapsed = 0
        return events

    def _check_initial_entry_stop(self, events, current_price, ref_core, kj, pip_val, sl_core_pips):
        """Valuta l'eventuale paracadute iniziale dall'ingresso (Anti-Frullo o Cap Gold H1)."""
        if self.af_entry_stop_price is None:
            return False
        if not self._is_af_entry_stop_valid(self.af_entry_stop_price, self.current_direction, kj=kj, ref_core=ref_core):
            self.af_entry_stop_price = None
            self.af_entry_stop_kind = None
            return False
        sp = float(self.af_entry_stop_price)
        hit = (
            current_price <= (sp + 1e-7)
            if self.current_direction == "LONG"
            else current_price >= (sp - 1e-7)
        )
        if not hit:
            return False
        kind_cur = getattr(self, "af_entry_stop_kind", None) or ("af" if (self.af_level > 0 or self.af_probe_active) else "gold_cap")
        if kind_cur == "gold_cap":
            kj_dist_p = round(abs(sp - float(ref_core)) / float(pip_val), 1)
            self._close_core_on_stop(
                events, current_price, ref_core, kj, pip_val, sl_core_pips,
                "live_stop_entry_cap", {"paracadute_pips": kj_dist_p, "cap_pips": 15}
            )
        else:
            self._close_core_on_stop(
                events, current_price, ref_core, kj, pip_val, sl_core_pips,
                "live_stop_entry_af", {"paracadute_pips": sl_core_pips}
            )
        return True

    def check_live_stops(self, current_price):
        """
        Valuta Stop Loss in tempo reale (intracandela):
        - Core: KJ +- 10 pip o Trailing SL Core o Candela Segnale Min/Max +- 5 pip
        - Incrementi Stop: Paracadute TK +- 10 pip o Candela Segnale TK Min/Max +- 5 pip
        (Nota: il Take Profit Incrementi TK ± 50 pip viene valutato a fine candela)
        """
        events = []
        if not self.is_running or self.current_direction == "FLAT":
            return events
        if self.current_tk is None or self.current_kj is None or current_price is None:
            return events
            
        tk = self.current_tk
        kj = self.current_kj
        pip_val = self.config.get("pip_value") or 0.0001

        ref_line, ref_value = self._get_core_reference()
        self.core_ref_line = ref_line
        self.core_ref_value = ref_value
        ref_core = ref_value if ref_value is not None else kj
        
        # Soglie per gestione a 3 stadi singolo incremento
        be_pips, be_offset_pips, tp_pips, trail_dist_pips = self._get_increment_rules()
        be_threshold = be_pips * pip_val
        be_offset = be_offset_pips * pip_val
        tp_threshold = (tp_pips * pip_val) if tp_pips is not None else None
        trail_dist = trail_dist_pips * pip_val

        tf_val = str(self.config.get("timeframe", "HOUR")).upper()
        is_h1 = ("HOUR" in tf_val or "H1" in tf_val) and not ("HOUR_4" in tf_val or "H4" in tf_val)

        nome_str = str(self.config.get("nome", "") or self.config.get("symbol", "")).strip().lower()
        sl_core_pips, sl_incr_pips, sig_buf_pips = self._get_stop_params_pips()

        # 0. Paracadute Iniziale dall'ingresso (Anti-Frullo o Cap Gold H1, valido solo lato sfavorevole KJ/ref_core)
        if self._check_initial_entry_stop(events, current_price, ref_core, kj, pip_val, sl_core_pips):
            return events

        if self.current_direction == "LONG":
            # 1. Stop Loss Core Intracandela (Paracadute): ref_core - sl_core_pips
            sl_core_base = ref_core - (sl_core_pips * pip_val)
            if current_price <= (sl_core_base + 1e-7):
                return self._close_core_on_stop(
                    events, current_price, ref_core, kj, pip_val, sl_core_pips,
                    f"live_stop_{ref_line.lower()}", {"paracadute_pips": sl_core_pips}
                )

            # 2. Stop Conferma Candela Segnale Core (Minimo - sig_buf_pips)
            if self.signal_candle_active and self.signal_stop_price is not None:
                if current_price <= (self.signal_stop_price + 1e-7):
                    return self._close_core_on_stop(
                        events, current_price, ref_core, kj, pip_val, sl_core_pips,
                        f"live_stop_{ref_line.lower()}_break_min", {"buffer_pips": sig_buf_pips}
                    )

            # 3. Stop Loss Incrementi Intracandela: Paracadute TK a TK - sl_incr_pips (SEMPRE ATTIVO)
            if len(self.pm.increments) > 0:
                sl_incr_base = tk - (sl_incr_pips * pip_val)
                if current_price <= (sl_incr_base + 1e-7):
                    self.signal_candle_tk_active = False
                    self.signal_stop_price_tk = None
                    chiusure_inc = self.pm.close_all_increments(current_price)
                    if chiusure_inc:
                        events.extend(chiusure_inc)
                        events.append({"type": "increments_cleared", "reason": "live_stop_tk", "price": current_price, "paracadute_pips": sl_incr_pips})
                    self.retracement_start_price = None

            # 4. Stop Conferma Candela Segnale TK (Minimo - sig_buf_pips) - SEMPRE ATTIVO
            if len(self.pm.increments) > 0 and self.signal_candle_tk_active and self.signal_stop_price_tk is not None:
                if current_price <= (self.signal_stop_price_tk + 1e-7):
                    self.signal_candle_tk_active = False
                    self.signal_stop_price_tk = None
                    chiusure_inc = self.pm.close_all_increments(current_price)
                    if chiusure_inc:
                        events.extend(chiusure_inc)
                        events.append({"type": "increments_cleared", "reason": "live_stop_tk_break_min", "price": current_price, "buffer_pips": sig_buf_pips})
                    self.retracement_start_price = None

            # 5. Gestione Singolo Incremento (Break-Even e Trailing Stop dinamico continuo, TP fisso rimosso)
            for inc in list(self.pm.increments):
                gain = current_price - inc.entry_price
                if not hasattr(inc, 'highest_price') or inc.highest_price is None:
                    inc.highest_price = inc.entry_price
                inc.highest_price = max(inc.highest_price, current_price)

                # A. Take Profit fisso opzionale (disattivato per consentire corsa libera col Trailing Stop)
                if tp_threshold is not None and gain >= (tp_threshold - 1e-7):
                    inc.close(current_price)
                    if inc in self.pm.increments:
                        self.pm.increments.remove(inc)
                    self.pm.closed_positions.append(inc)
                    diff_p = gain / pip_val
                    gained_pips = int(round(diff_p)) if round(diff_p, 1).is_integer() else round(diff_p, 1)
                    events.append({
                        "type": "tp_increment",
                        "pnl": inc.pnl,
                        "price": current_price,
                        "ticket": inc.ticket,
                        "size": inc.size,
                        "direction": "LONG",
                        "tp_pips": gained_pips
                    })
                    self.retracement_start_price = None
                    continue

                # B. Attivazione Break-Even (+25p Forex / +40p Comm) - Opzione A: no Trailing fisso 12p, uscita naturale su TK21
                if gain >= (be_threshold - 1e-7):
                    be_level = inc.entry_price + be_offset
                    if not getattr(inc, 'be_active', False):
                        inc.be_active = True
                        inc.sl_price = be_level
                        events.append({
                            "type": "increment_be_activated",
                            "ticket": inc.ticket,
                            "size": inc.size,
                            "direction": "LONG",
                            "price": current_price,
                            "sl_price": be_level,
                            "be_pips": be_pips
                        })

                # C. Esecuzione Stop / Break-Even dell'incremento
                if getattr(inc, 'sl_price', None) is not None and current_price <= (inc.sl_price + 1e-7):
                    inc.close(current_price)
                    if inc in self.pm.increments:
                        self.pm.increments.remove(inc)
                    self.pm.closed_positions.append(inc)
                    is_pure_be = (inc.sl_price <= (inc.entry_price + be_offset + 1e-7))
                    reason_close = "be_increment" if is_pure_be else "trailing_increment"
                    events.append({
                        "type": "increment_closed",
                        "reason": reason_close,
                        "pnl": inc.pnl,
                        "price": current_price,
                        "direction": "LONG",
                        "ticket": inc.ticket,
                        "size": inc.size,
                        "sl_price": inc.sl_price
                    })
                    self.retracement_start_price = None

        elif self.current_direction == "SHORT":
            # 1. Stop Loss Core Intracandela (Paracadute): ref_core + sl_core_pips
            sl_core_base = ref_core + (sl_core_pips * pip_val)
            if current_price >= (sl_core_base - 1e-7):
                return self._close_core_on_stop(
                    events, current_price, ref_core, kj, pip_val, sl_core_pips,
                    f"live_stop_{ref_line.lower()}", {"paracadute_pips": sl_core_pips}
                )

            # 2. Stop Conferma Candela Segnale Core (Massimo + sig_buf_pips)
            if self.signal_candle_active and self.signal_stop_price is not None:
                if current_price >= (self.signal_stop_price - 1e-7):
                    return self._close_core_on_stop(
                        events, current_price, ref_core, kj, pip_val, sl_core_pips,
                        f"live_stop_{ref_line.lower()}_break_max", {"buffer_pips": sig_buf_pips}
                    )

            # 3. Stop Loss Incrementi Intracandela: Paracadute TK a TK + sl_incr_pips (SEMPRE ATTIVO)
            if len(self.pm.increments) > 0:
                sl_incr_base = tk + (sl_incr_pips * pip_val)
                if current_price >= (sl_incr_base - 1e-7):
                    self.signal_candle_tk_active = False
                    self.signal_stop_price_tk = None
                    chiusure_inc = self.pm.close_all_increments(current_price)
                    if chiusure_inc:
                        events.extend(chiusure_inc)
                        events.append({"type": "increments_cleared", "reason": "live_stop_tk", "price": current_price, "paracadute_pips": sl_incr_pips})
                    self.retracement_start_price = None

            # 4. Stop Conferma Candela Segnale TK (Massimo + sig_buf_pips) - SEMPRE ATTIVO
            if len(self.pm.increments) > 0 and self.signal_candle_tk_active and self.signal_stop_price_tk is not None:
                if current_price >= (self.signal_stop_price_tk - 1e-7):
                    self.signal_candle_tk_active = False
                    self.signal_stop_price_tk = None
                    chiusure_inc = self.pm.close_all_increments(current_price)
                    if chiusure_inc:
                        events.extend(chiusure_inc)
                        events.append({"type": "increments_cleared", "reason": "live_stop_tk_break_max", "price": current_price, "buffer_pips": sig_buf_pips})
                    self.retracement_start_price = None

            # 5. Gestione Singolo Incremento (Break-Even e Trailing Stop dinamico continuo, TP fisso rimosso)
            for inc in list(self.pm.increments):
                gain = inc.entry_price - current_price
                if not hasattr(inc, 'lowest_price') or inc.lowest_price is None:
                    inc.lowest_price = inc.entry_price
                inc.lowest_price = min(inc.lowest_price, current_price)

                # A. Take Profit fisso opzionale (disattivato per consentire corsa libera col Trailing Stop)
                if tp_threshold is not None and gain >= (tp_threshold - 1e-7):
                    inc.close(current_price)
                    if inc in self.pm.increments:
                        self.pm.increments.remove(inc)
                    self.pm.closed_positions.append(inc)
                    diff_p = gain / pip_val
                    gained_pips = int(round(diff_p)) if round(diff_p, 1).is_integer() else round(diff_p, 1)
                    events.append({
                        "type": "tp_increment",
                        "pnl": inc.pnl,
                        "price": current_price,
                        "ticket": inc.ticket,
                        "size": inc.size,
                        "direction": "SHORT",
                        "tp_pips": gained_pips
                    })
                    self.retracement_start_price = None
                    continue

                # B. Attivazione Break-Even (+25p Forex / +40p Comm) - Opzione A: no Trailing fisso 12p, uscita naturale su TK21
                if gain >= (be_threshold - 1e-7):
                    be_level = inc.entry_price - be_offset
                    if not getattr(inc, 'be_active', False):
                        inc.be_active = True
                        inc.sl_price = be_level
                        events.append({
                            "type": "increment_be_activated",
                            "ticket": inc.ticket,
                            "size": inc.size,
                            "direction": "SHORT",
                            "price": current_price,
                            "sl_price": be_level,
                            "be_pips": be_pips
                        })

                # C. Esecuzione Stop / Break-Even dell'incremento
                if getattr(inc, 'sl_price', None) is not None and current_price >= (inc.sl_price - 1e-7):
                    inc.close(current_price)
                    if inc in self.pm.increments:
                        self.pm.increments.remove(inc)
                    self.pm.closed_positions.append(inc)
                    is_pure_be = (inc.sl_price >= (inc.entry_price - be_offset - 1e-7))
                    reason_close = "be_increment" if is_pure_be else "trailing_increment"
                    events.append({
                        "type": "increment_closed",
                        "reason": reason_close,
                        "pnl": inc.pnl,
                        "price": current_price,
                        "direction": "SHORT",
                        "ticket": inc.ticket,
                        "size": inc.size,
                        "sl_price": inc.sl_price
                    })
                    self.retracement_start_price = None

        return events


def _is_limit_invalidato_da_kj(
    direction: str,
    trigger_tipo: str,
    trigger_price: float,
    kj_val: float | None,
) -> tuple[bool, float | None]:
    """Verifica se un trigger LIMIT risulta sul lato errato rispetto a KJ55."""
    if trigger_tipo != "LIMIT" or kj_val is None or trigger_price <= 0:
        return False, None
    try:
        kj_f = float(kj_val)
    except Exception:
        return False, None
    if kj_f <= 0:
        return False, kj_f
    if direction == "SHORT" and kj_f < trigger_price:
        return True, kj_f
    if direction == "LONG" and kj_f > trigger_price:
        return True, kj_f
    return False, kj_f


def valida_armamento_trigger_trend(
    direction: str,
    trigger_tipo: str,
    trigger_price: float,
    live_price: float | None,
    kj_val: float | None = None,
) -> tuple[bool, str | None]:
    """
    Valida l'armamento di un Trigger condizionale Trend prima di salvarlo dalla UI,
    impedendo combinazioni STOP/LIMIT invertite rispetto al prezzo live corrente
    e LIMIT posizionati sul lato errato rispetto a KJ55.
    """
    dir_u = str(direction or "").strip().upper()
    tipo_u = str(trigger_tipo or "STOP").strip().upper()
    if tipo_u not in ("STOP", "LIMIT"):
        tipo_u = "STOP"
    try:
        trig_f = float(trigger_price or 0.0)
    except Exception:
        trig_f = 0.0
    if dir_u not in ("LONG", "SHORT") or trig_f <= 0:
        return False, "Livello trigger o direzione non validi."

    if live_price is not None:
        try:
            live_f = float(live_price)
        except Exception:
            live_f = 0.0
        if live_f > 0:
            if dir_u == "LONG" and tipo_u == "STOP" and trig_f <= live_f:
                return False, f"BUY STOP richiede livello > live ({live_f}). Per entrare su ritracciamento sotto usa LIMIT."
            if dir_u == "LONG" and tipo_u == "LIMIT" and trig_f >= live_f:
                return False, f"BUY LIMIT richiede livello < live ({live_f}). Per entrare su rottura sopra usa STOP."
            if dir_u == "SHORT" and tipo_u == "STOP" and trig_f >= live_f:
                return False, f"SELL STOP richiede livello < live ({live_f}). Per vendere su rimbalzo sopra usa LIMIT."
            if dir_u == "SHORT" and tipo_u == "LIMIT" and trig_f <= live_f:
                return False, f"SELL LIMIT richiede livello > live ({live_f}). Per vendere alla rottura sotto usa STOP."

    inval_kj, kj_f = _is_limit_invalidato_da_kj(dir_u, tipo_u, trig_f, kj_val)
    if inval_kj and kj_f is not None:
        if dir_u == "SHORT":
            return False, f"SELL LIMIT ({trig_f}) sopra KJ55 ({kj_f}): livello non coerente con ingresso Short."
        return False, f"BUY LIMIT ({trig_f}) sotto KJ55 ({kj_f}): livello non coerente con ingresso Long."
    return True, None


def valuta_trigger_trend(
    direction: str,
    trigger_tipo: str | None,
    trigger_price: float,
    live_price: float,
    kj_val: float | None = None,
) -> tuple[bool, str]:
    """
    Valuta in tempo reale (intracandela) lo scatto di un Trigger Trend (STOP o LIMIT)
    mantenendo sempre il vincolo di coerenza direzionale rispetto alla Kijun-sen (KJ55).
    """
    dir_u = str(direction or "").strip().upper()
    tipo_u = str(trigger_tipo or "STOP").strip().upper()
    if tipo_u not in ("STOP", "LIMIT"):
        tipo_u = "STOP"
    try:
        trig_f = float(trigger_price or 0.0)
        live_f = float(live_price or 0.0)
    except Exception:
        return False, "invalid_price"

    if live_f <= 0 or trig_f <= 0 or dir_u not in ("LONG", "SHORT"):
        return False, "invalid_price"

    inval_kj, _ = _is_limit_invalidato_da_kj(dir_u, tipo_u, trig_f, kj_val)
    if inval_kj:
        return False, "invalidated_kj"

    kj_ok = True
    if kj_val is not None:
        kj_f = float(kj_val)
        kj_ok = (live_f >= kj_f) if dir_u == "LONG" else (live_f <= kj_f)

    if dir_u == "SHORT":
        px_ok = (live_f >= trig_f) if tipo_u == "LIMIT" else (live_f <= trig_f)
    else:
        px_ok = (live_f <= trig_f) if tipo_u == "LIMIT" else (live_f >= trig_f)

    if not px_ok:
        return False, "waiting_price"
    if not kj_ok:
        return False, "waiting_kj"
    return True, "triggered"
