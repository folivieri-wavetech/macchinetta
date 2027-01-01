import json
import logging
import os
import time

logger = logging.getLogger("OneShotDealsManager")
if not logger.handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

ONESHOT_DEALS_FILENAME = "oneshot_active_deals.json"
ONESHOT_ORDERS_FILENAME = "oneshot_active_orders.json"


def _registry_file(account_dir: str | None, filename: str) -> str:
    if account_dir:
        return os.path.join(account_dir, filename)
    return filename


def _load_registry(account_dir: str | None, filename: str) -> dict:
    fpath = _registry_file(account_dir, filename)
    if not os.path.exists(fpath):
        return {}
    for _ in range(5):
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                d = json.load(f)
                return d if isinstance(d, dict) else {}
        except Exception:
            time.sleep(0.05)
    return {}


def _save_registry(account_dir: str | None, filename: str, data: dict) -> bool:
    fpath = _registry_file(account_dir, filename)
    target_dir = os.path.dirname(fpath)
    if target_dir and not os.path.exists(target_dir):
        try:
            os.makedirs(target_dir, exist_ok=True)
        except Exception:
            pass
    tmp_path = f"{fpath}.tmp.{os.getpid()}.{time.time()}"
    for _ in range(5):
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, fpath)
            return True
        except Exception:
            time.sleep(0.05)
    if os.path.exists(tmp_path):
        try:
            os.remove(tmp_path)
        except Exception:
            pass
    return False


def _register_id(account_dir: str | None, filename: str, tag: str, epic: str, item_id: str, label: str = "") -> bool:
    if not epic or not item_id:
        return False
    id_s = str(item_id).strip()
    epic_s = str(epic).strip()
    data = _load_registry(account_dir, filename)
    if epic_s not in data or not isinstance(data[epic_s], list):
        data[epic_s] = []
    if id_s not in data[epic_s]:
        data[epic_s].append(id_s)
        if _save_registry(account_dir, filename, data):
            logger.info(
                f"🎯 [{tag} REGISTRATO] Conto: {account_dir} | Epic: {epic_s} | id: {id_s} | {label}"
            )
            return True
        return False
    return True


def _remove_id(account_dir: str | None, filename: str, tag: str, epic: str | None, item_id: str, label: str = "") -> bool:
    if not item_id:
        return False
    id_s = str(item_id).strip()
    epic_s = str(epic).strip() if epic else None
    data = _load_registry(account_dir, filename)
    modificato = False

    if epic_s and epic_s in data:
        if id_s in data[epic_s]:
            data[epic_s].remove(id_s)
            modificato = True
        if not data[epic_s]:
            del data[epic_s]
    else:
        for ep, d_list in list(data.items()):
            if isinstance(d_list, list) and id_s in d_list:
                d_list.remove(id_s)
                modificato = True
                if not d_list:
                    del data[ep]

    if modificato and _save_registry(account_dir, filename, data):
        logger.info(f"🎯 [{tag} RIMOSSO] Conto: {account_dir} | id: {id_s} | {label}")
        return True
    return False


def _all_ids(account_dir: str | None, filename: str) -> set:
    data = _load_registry(account_dir, filename)
    tutti = set()
    for ids in data.values():
        if isinstance(ids, list):
            for item in ids:
                if item:
                    tutti.add(str(item).strip())
    return tutti


def _has_id(account_dir: str | None, filename: str, item_id: str, epic: str = None) -> bool:
    if not item_id:
        return False
    id_s = str(item_id).strip()
    data = _load_registry(account_dir, filename)
    if epic:
        return id_s in data.get(str(epic).strip(), [])
    return id_s in _all_ids(account_dir, filename)


# --- API Pubblica Deal (Posizioni Aperte IG) ---

def get_oneshot_deals_file(account_dir: str = None) -> str:
    """Restituisce il percorso del file di stato persistente dei deal registrati da OneShot."""
    return _registry_file(account_dir, ONESHOT_DEALS_FILENAME)


def carica_deal_oneshot(account_dir: str = None) -> dict:
    """Carica il dizionario {epic: [deal_id, ...]} dal file persistente di OneShot."""
    return _load_registry(account_dir, ONESHOT_DEALS_FILENAME)


def salva_deal_oneshot(account_dir: str, data: dict) -> bool:
    """Salva il dizionario dei deal OneShot in modo atomico su disco."""
    return _save_registry(account_dir, ONESHOT_DEALS_FILENAME, data)


def registra_deal_oneshot(account_dir: str, epic: str, deal_id: str, label: str = "") -> bool:
    """Registra un dealId aperto da OneShot per isolarlo da Range e Trend."""
    return _register_id(account_dir, ONESHOT_DEALS_FILENAME, "ONESHOT MARCHIO", epic, deal_id, label)


def rimuovi_deal_oneshot(account_dir: str, epic: str, deal_id: str, label: str = "") -> bool:
    """Rimuove un dealId dal registro di OneShot alla chiusura della posizione."""
    return _remove_id(account_dir, ONESHOT_DEALS_FILENAME, "ONESHOT MARCHIO", epic, deal_id, label)


def get_tutti_deal_oneshot_account(account_dir: str = None) -> set:
    """Restituisce l'insieme di tutti i dealId attivi appartenenti a OneShot su questo conto."""
    return _all_ids(account_dir, ONESHOT_DEALS_FILENAME)


def is_deal_oneshot(account_dir: str, deal_id: str, epic: str = None) -> bool:
    """Verifica se un dealId appartiene al motore OneShot."""
    return _has_id(account_dir, ONESHOT_DEALS_FILENAME, deal_id, epic=epic)


# --- API Pubblica Working Orders OCO (Ordini Pendenti IG) ---

def get_oneshot_orders_file(account_dir: str = None) -> str:
    """Restituisce il percorso del registro persistente dei Working Orders OCO di OneShot."""
    return _registry_file(account_dir, ONESHOT_ORDERS_FILENAME)


def carica_ordini_oneshot(account_dir: str = None) -> dict:
    """Carica il dizionario {epic: [working_order_deal_id, ...]} di OneShot."""
    return _load_registry(account_dir, ONESHOT_ORDERS_FILENAME)


def salva_ordini_oneshot(account_dir: str, data: dict) -> bool:
    """Salva atomicamente il registro Working Orders OCO di OneShot."""
    return _save_registry(account_dir, ONESHOT_ORDERS_FILENAME, data)


def registra_ordine_oneshot(account_dir: str, epic: str, deal_id: str, label: str = "") -> bool:
    """Registra un Working Order OCO di OneShot per impedirne la cancellazione da parte di Range."""
    return _register_id(account_dir, ONESHOT_ORDERS_FILENAME, "ONESHOT ORDINE OCO", epic, deal_id, label)


def rimuovi_ordine_oneshot(account_dir: str, epic: str, deal_id: str, label: str = "") -> bool:
    """Rimuove un Working Order OCO dal registro di OneShot dopo fill/cancellazione."""
    return _remove_id(account_dir, ONESHOT_ORDERS_FILENAME, "ONESHOT ORDINE OCO", epic, deal_id, label)


def get_tutti_ordini_oneshot_account(account_dir: str = None) -> set:
    """Restituisce tutti gli ID dei Working Orders OCO attivi di OneShot su questo conto."""
    return _all_ids(account_dir, ONESHOT_ORDERS_FILENAME)


def is_ordine_oneshot(account_dir: str, deal_id: str, epic: str = None) -> bool:
    """Verifica se un Working Order dealId appartiene a OneShot."""
    return _has_id(account_dir, ONESHOT_ORDERS_FILENAME, deal_id, epic=epic)


def filtra_ordini_esclusi_oneshot(ord_list: list, account_dir: str = None, epic: str = None) -> list:
    """Filtra i working orders escludendo categoricamente quelli registrati/marcati da OneShot (OS_)."""
    excluded_orders = get_tutti_ordini_oneshot_account(account_dir)
    out = []
    for o in (ord_list or []):
        m_epic = (o.get("marketData") or {}).get("epic")
        if epic is not None and m_epic != epic:
            continue
        wod = o.get("workingOrderData") or {}
        d_id = str(wod.get("dealId", "")).strip()
        d_ref = str(wod.get("dealReference", "")).strip()
        if d_id in excluded_orders or d_ref.startswith("OS_"):
            continue
        out.append(o)
    return out
