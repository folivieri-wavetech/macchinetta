import time

class Position:
    def __init__(self, entry_price, size, position_type="increment", direction="LONG"):
        """
        position_type può essere "core" o "increment"
        direction può essere "LONG" o "SHORT"
        """
        self.entry_price = entry_price
        self.size = size
        self.position_type = position_type
        self.direction = direction
        
        self.is_closed = False
        self.pnl = 0.0
        self.close_price = None
        self.ticket = None
        self.opened_at = time.time()
        
        # Campi per gestione dinamica Break-Even e Trailing Stop del singolo incremento
        self.highest_price = entry_price
        self.lowest_price = entry_price
        self.be_active = False
        self.sl_price = None
        
    def to_dict(self):
        return {
            "entry": self.entry_price,
            "size": self.size,
            "type": self.position_type,
            "direction": self.direction,
            "ticket": self.ticket,
            "opened_at": getattr(self, "opened_at", time.time()),
            "highest_price": getattr(self, "highest_price", self.entry_price),
            "lowest_price": getattr(self, "lowest_price", self.entry_price),
            "be_active": getattr(self, "be_active", False),
            "sl_price": getattr(self, "sl_price", None)
        }

    def close(self, current_price):
        """Chiude forzatamente la posizione al prezzo corrente."""
        if not self.is_closed:
            self.is_closed = True
            self.close_price = current_price
            
            # Protezione: se entry_price e' 0 o non valido, non calcolare delta fittizio rispetto a zero
            if not self.entry_price or self.entry_price <= 0:
                self.pnl = 0.0
            else:
                # Calcolo PNL bi-direzionale
                if self.direction == "LONG":
                    self.pnl = (self.close_price - self.entry_price) * self.size
                else:
                    self.pnl = (self.entry_price - self.close_price) * self.size
                
        return self.pnl

class PositionManager:
    def __init__(self):
        self.core_position = None
        self.core_extra_positions = []
        self.increments = [] # Lista di istanze Position
        self.closed_positions = []

    def get_all_core_positions(self):
        """Restituisce tutte le leg attive della posizione Core (principale + eventuale integrazione Sonda)."""
        res = [self.core_position] if self.core_position else []
        res.extend(self.core_extra_positions)
        return res

    def open_core(self, price, size, direction="LONG"):
        self.core_extra_positions = []
        self.core_position = Position(price, size, "core", direction)
        return self.core_position

    def add_core_leg(self, price, size, direction="LONG", ticket=None, opened_at=None):
        """Aggiunge una leg alla Core esistente (es. integrazione da Sonda a Size Piena)."""
        if self.core_position is None:
            pos = self.open_core(price, size, direction)
        else:
            pos = Position(price, size, "core", direction)
            self.core_extra_positions.append(pos)
        pos.ticket = ticket
        if opened_at is not None:
            pos.opened_at = opened_at
        return pos

    def open_increment(self, price, size=1, direction="LONG", ticket=None, highest_price=None, lowest_price=None, be_active=False, sl_price=None):
        pos = Position(price, size, "increment", direction)
        pos.ticket = ticket
        if highest_price is not None: pos.highest_price = highest_price
        if lowest_price is not None: pos.lowest_price = lowest_price
        pos.be_active = be_active
        pos.sl_price = sl_price
        self.increments.append(pos)
        return pos

    def total_active_size(self):
        core_size = sum(p.size for p in self.get_all_core_positions())
        inc_size = sum(p.size for p in self.increments)
        return core_size + inc_size

    def get_best_increment(self, current_price):
        """
        Restituisce l'incremento attualmente più redditizio (con maggior profitto latente).
        - LONG: gain = current_price - entry_price
        - SHORT: gain = entry_price - current_price
        """
        if not self.increments:
            return None
        def calc_gain(p):
            if p.direction == "LONG":
                return current_price - p.entry_price
            else:
                return p.entry_price - current_price
        return max(self.increments, key=calc_gain)

    def force_close_best_increment(self, current_price):
        """
        Chiude e rimuove l'incremento più redditizio (massimo gain latente).
        Utilizzato sia per il Bancomat che per la rotazione dell'11° incremento (Take Profit rotativo).
        """
        best = self.get_best_increment(current_price)
        if best:
            self.increments.remove(best)
            best.close(current_price)
            self.closed_positions.append(best)
            return best
        return None

    def force_close_oldest_increment(self, current_price):
        """Mantiene retrocompatibilità reindirizzando alla chiusura del migliore."""
        return self.force_close_best_increment(current_price)
        
    def close_all_increments(self, current_price):
        """Chiude tutti gli incrementi aperti."""
        events = []
        for inc in self.increments:
            inc.close(current_price)
            self.closed_positions.append(inc)
            events.append({"type": "increment_closed", "pnl": inc.pnl, "price": current_price, "direction": inc.direction, "ticket": inc.ticket, "size": inc.size})
        self.increments = []
        return events
        
    def close_core(self, current_price):
        """Chiude la posizione Core principale ed eventuali leg aggiuntive da Sonda."""
        legs = self.get_all_core_positions()
        if not legs:
            return None
        tot_pnl = 0.0
        tot_sz = 0.0
        weighted_entry = 0.0
        for lg in legs:
            lg.close(current_price)
            self.closed_positions.append(lg)
            tot_pnl += float(lg.pnl or 0.0)
            tot_sz += float(lg.size or 0.0)
            if lg.entry_price and lg.entry_price > 0:
                weighted_entry += float(lg.entry_price) * float(lg.size or 0.0)
        main_leg = legs[0]
        extra_legs = [
            {
                "ticket": lg.ticket,
                "size": lg.size,
                "direction": lg.direction,
                "entry_price": lg.entry_price,
                "pnl": lg.pnl,
            }
            for lg in legs[1:]
        ]
        event = {
            "type": "core_closed",
            "pnl": tot_pnl,
            "price": current_price,
            "direction": main_leg.direction,
            "ticket": main_leg.ticket,
            "size": tot_sz,
            "main_size": main_leg.size,
            "entry_price": (weighted_entry / tot_sz) if tot_sz > 0 else main_leg.entry_price,
            "extra_legs": extra_legs,
        }
        self.core_position = None
        self.core_extra_positions = []
        return event
