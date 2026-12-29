import json
import logging
import os
import time

logger = logging.getLogger("OneShotDealsManager")
if not logger.handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

ONESHOT_DEALS_FILENAME = "oneshot_active_deals.json"


def get_oneshot_deals_file(account_dir: str = None) -> str:
    """Restituisce il percorso del file di stato persistente dei deal registrati da OneShot."""
    if account_dir:
        return os.path.join(account_dir, ONESHOT_DEALS_FILENAME)
    return ONESHOT_DEALS_FILENAME


def carica_deal_oneshot(account_dir: str = None) -> dict:
    """Carica il dizionario {epic: [deal_id, ...]} dal file persistente di OneShot."""
    fpath = get_oneshot_deals_file(account_dir)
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


def salva_deal_oneshot(account_dir: str, data: dict) -> bool:
    """Salva il dizionario dei deal OneShot in modo atomico su disco."""
    fpath = get_oneshot_deals_file(account_dir)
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


def registra_deal_oneshot(account_dir: str, epic: str, deal_id: str, label: str = "") -> bool:
    """Registra un dealId aperto da OneShot per isolarlo da Range e Trend."""
    if not epic or not deal_id:
        return False
    deal_s = str(deal_id).strip()
    epic_s = str(epic).strip()
    data = carica_deal_oneshot(account_dir)
    if epic_s not in data or not isinstance(data[epic_s], list):
        data[epic_s] = []
    if deal_s not in data[epic_s]:
        data[epic_s].append(deal_s)
        if salva_deal_oneshot(account_dir, data):
            logger.info(
                f"🎯 [ONESHOT MARCHIO REGISTRATO] Conto: {account_dir} | Epic: {epic_s} | dealId: {deal_s} | {label}"
            )
            return True
        return False
    return True


def rimuovi_deal_oneshot(account_dir: str, epic: str, deal_id: str, label: str = "") -> bool:
    """Rimuove un dealId dal registro di OneShot alla chiusura della posizione."""
    if not deal_id:
        return False
    deal_s = str(deal_id).strip()
    epic_s = str(epic).strip() if epic else None
    data = carica_deal_oneshot(account_dir)
    modificato = False

    if epic_s and epic_s in data:
        if deal_s in data[epic_s]:
            data[epic_s].remove(deal_s)
            modificato = True
        if not data[epic_s]:
            del data[epic_s]
    else:
        for ep, d_list in list(data.items()):
            if isinstance(d_list, list) and deal_s in d_list:
                d_list.remove(deal_s)
                modificato = True
                if not d_list:
                    del data[ep]

    if modificato:
        if salva_deal_oneshot(account_dir, data):
            logger.info(f"🎯 [ONESHOT MARCHIO RIMOSSO] Conto: {account_dir} | dealId: {deal_s} | {label}")
            return True
    return False


def get_tutti_deal_oneshot_account(account_dir: str = None) -> set:
    """Restituisce l'insieme di tutti i dealId attivi appartenenti a OneShot su questo conto."""
    data = carica_deal_oneshot(account_dir)
    tutti = set()
    for deals in data.values():
        if isinstance(deals, list):
            for d in deals:
                if d:
                    tutti.add(str(d).strip())
    return tutti


def is_deal_oneshot(account_dir: str, deal_id: str, epic: str = None) -> bool:
    """Verifica se un dealId appartiene al motore OneShot."""
    if not deal_id:
        return False
    deal_s = str(deal_id).strip()
    data = carica_deal_oneshot(account_dir)
    if epic:
        return deal_s in data.get(str(epic).strip(), [])
    return deal_s in get_tutti_deal_oneshot_account(account_dir)
