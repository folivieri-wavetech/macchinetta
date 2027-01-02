# Regole Operative Progetto Macchinetta IG

## 🔄 1. Sincronizzazione e Deploy Server Kubernetes (Produzione)
- **DIVIETO DI DEPLOY AUTOMATICO SENZA CONFERMA:** Non avviare MAI la sincronizzazione/deploy in autonomia dopo una modifica al codice. Chiedi SEMPRE preventivamente conferma all'utente ("Vuoi che sincronizzi il server ora?"). Un riavvio intempestivo dei pod mentre una candela M5 (o altro TF) è in corso di chiusura può causare disallineamenti operativi gravi.
- **Raggruppamento Modifiche (Batching):** Possiamo accumulare modifiche multiple in locale, verificarle con i test unitari e la compilazione, e sincronizzare il server in un unico passaggio solo quando l'utente decide di rilasciare il pacchetto.
- **Autorizzazione Implicita al Deploy:** Solo quando l'utente dice esplicitamente "sincronizza server" (o simile, oppure risponde affermativamente alla richiesta di deploy), si procede all'istante: il server è attivo, operativo e i permessi sul namespace `macchinetta` sono abilitati al 100%.
- **Metodo Ufficiale di Deploy:** Non si usa Docker (la virtualizzazione non è attiva sul PC ed è stata concordata e confermata la modalità diretta PVC/Kubernetes). I pod eseguono il codice direttamente dal volume condiviso Longhorn (`/data`).
- **"sincronizza server" vs "sincronizza xtrader":**
  - `sincronizza server` -> aggiornamento COMPLETO con `deploy\sincronizza.ps1` (commit, copia, riavvio pod, health check).
  - `sincronizza xtrader` -> SOLO copia di `XTrader.xlsx` (e `xtrader.py`) nella PVC, nessun commit, nessun riavvio:
    ```powershell
    powershell -ExecutionPolicy Bypass -File .\deploy\sincronizza_xtrader.ps1
    ```
    Si esegue subito, senza chiedere conferma.
- **Comando Unico di Sincronizzazione:**
  Per aggiornare il server, eseguire sempre:
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\deploy\sincronizza.ps1 -MessaggioCommit "Descrizione modifiche"
  ```
  Questo script si occupa in automatico di:
  1. Verificare la sintassi Python (`py_compile`).
  2. Eseguire commit e push su GitHub (`master`).
  3. Copiare i file modificati (`Dashboard.py`, `Motore.py`, `Motore_Trend.py`, `goldfinger_tab.py`, `macchinetta_trend/`, `Sistema/`, ecc.) nella PVC `/data/` tramite `kubectl cp`.
  4. Riavviare i deployment (`kubectl rollout restart`).
  5. Eseguire l'health check HTTP su `https://macchinetta.wavetech.it`.

---

## 🔑 2. Gestione Token Profilo "marco" (`local.yaml`)
- Il kubeconfig si trova in `local.yaml` e usa il token associato all'utente **`marco`** (`u-659xm`).
- **Scadenza o Invalidazione del Token (Unauthorized / 401):**  
  Se un comando `kubectl` fallisce per token scaduto (`Unauthorized`, `401`):
  - Chiedi **direttamente ed esclusivamente all'utente** di inviarti la nuova configurazione / nuovo token per `local.yaml`.
  - L'utente accede a Rancher, fa "Copy KubeConfig" e te lo manda immediatamente senza scomodare nessun altro.
  - Una volta fornito dall'utente, sovrascrivi `local.yaml` con il nuovo contenuto e procedi subito con la sincronizzazione.

---

## 🛑 3. Disciplina Operativa Assoluta
- **DIVIETO DI CONGETTURE O TEORIE:**
  - Nessuna supposizione, discussione o congettura su server, ruoli, permessi o architettura.
  - L'amministratore sa esattamente cosa fare e ha impostato i permessi necessari: l'assistente esegue rigorosamente e celermente quanto ordinato dall'utente.

---

## ✍️ 4. Regola di Formattazione Testo: NESSUN Carattere Speciale LaTeX o Formule con Dollaro ($)
- **DIVIETO ASSOLUTO DI SINTASSI LATEX**: Non usare MAI `$ ... $` o `$$ ... $$` per formule, espressioni matematiche, pip o frecce.
  - **NO ASSOLUTO:** `$\text{TK} \pm 50\text{ pip}$`, `$\pm 5\text{ pip}$`, `$\ge$`, `$\le$`, `$\rightarrow$`
  - **USA SOLO TESTO NORMALE O BACKTICK:**
    - Scrivi: `TK +/- 50 pip` oppure **TK +/- 50 pip**
    - Scrivi: `+/- 5 pip` oppure **+/- 5 pip**
    - Scrivi: `>= 40 pip`, `<= 20 pip`
    - Scrivi: `->` oppure `➡️`
- L'utente vuole leggere testo pulito e naturale, senza artefatti di rendering o simboli del dollaro.

---

## 🚨 5. Parola Chiave di Sblocco Immediato: "REGOLE SERVER"
Se l'utente mi scrive semplicemente:
**`REGOLE SERVER`**

Alla ricezione di questo comando, devo:
1. **Zittirmi immediatamente** su qualsiasi commento o teoria.
2. **Riapplicare all'istante le regole**:
   - Regola 1: Il server è attivo e si sincronizza con `deploy\sincronizza.ps1`.
   - Regola 2: Se il token scade (401), si chiede solo all'utente.
   - Regola 3: Massima disciplina operativa senza congetture.
3. **Eseguire subito `deploy\sincronizza.ps1`** senza fare ulteriori domande o commenti inutili.

---

## 🛑 6. Distinzione Chiamate API IG: Operatività vs Dati Storici
- **OPERATIVITÀ A MERCATO (LIBERA):** Sei assolutamente libero e autorizzato a eseguire tutte le chiamate API necessarie per la normale operatività di trading: apertura/chiusura ordini a mercato, modifica stop loss, take profit, lettura posizioni aperte, streaming prezzi tick-by-tick.
- **DATI STORICI E CANDELE (DIVIETO ASSOLUTO SENZA AUTORIZZAZIONE):** Non sei ASSOLUTAMENTE libero di fare chiamate REST a IG per scaricare dati storici, candele, prezzi passati (`/gateway/deal/prices`) o qualsiasi richiesta che consumi quota dati e rischi di mandare il conto in errore 403 (allowance overflow).
- **PROCEDURA OBBLIGATORIA PER DATI STORICI:**
  1. L'assistente chiede preventivamente l'autorizzazione all'utente ("Posso richiedere dati storici candele a IG?").
  2. L'utente fa fare una verifica preventiva delle quote.
  3. Solo dopo l'esplicita autorizzazione dell'utente si può procedere; **altrimenti si sta fermi**.
- **UNICO CONTO AUTORIZZATO:** Quando autorizzato, l'unico ed esclusivo conto da utilizzare è **FIORDOK_DEMO** (MAI `DANY_DEMO` o altri conti). Nessun rischio di 403, poiché IG contatta direttamente l'utente via telefono.

---

## 📊 7. Parametri Ichimoku Ufficiali del Progetto: KJ 55 e TK 21
- **DIVIETO VALORI STANDARD 9 e 26:** Non menzionare MAI più i valori teorici standard (9 e 26). Nel contesto di questo progetto non esistono.
- **VALORI ESCLUSIVI DEL PROGETTO:**
  - **KJ (Kijun-sen)**: è **SEMPRE a 55 periodi** (`KJ55`).
  - **TK (Tenkan-sen)**: è **SEMPRE a 21 periodi** (`TK21`).

---

## 📶 8. Promemoria Locale PC: "Cosa devo fare con USB-WIFI?" (Topologia & Piste Escluse)
Se l'utente chiede **"Cosa devo fare con USB-WIFI?"** o segnala nuove cadute Wi-Fi su questo PC Windows:
- **Topologia fisica fissa (NON modificabile — NON proporre cavi Ethernet, scheda interna o controllo porte posteriori dietro la scrivania):**
  - **Router Sky WiFi** lontano + **2° Hotspot Sky intermedio** -> (porta aperta + muro) -> **1° Hotspot Sky** -> **`20 cm`** -> **`TP-Link Wireless USB Adapter`** (`USB\VID_2357&PID_012E`, Realtek `RTL8812BU`) collegata su **prolunga USB** del PC sotto scrivania (vista dal sistema su hub `USB\VID_05E3&PID_0610` `Genesys Logic USB2.1 Hub` condiviso con HID `USB\VID_2B89&PID_0043`).
- **Fatti acquisiti e piste GIÀ ESCLUSE (DIVIETO DI RIPROPORLE):**
  1. **NO band-steering (`Auto` vs `5 GHz`):** forzare `IEEE 802.11a/n/ac` (solo `5 GHz`) è già stato provato e **cadeva uguale** (lasciare `Auto`).
  2. **NO ponte Sky / router:** durante il blocco del PC, gli altri dispositivi in casa (es. telefono sullo stesso Wi-Fi) **continuano a funzionare** -> il problema è **100% lato chiavetta TP-Link / USB / driver su questo PC** (NON serve riavviare lo Spot Sky quando cade solo il PC).
  3. **NO risparmio energetico Windows:** `Sospensione selettiva USB` già `Disabilitata`, `Modalità risparmio energia` wireless già su `Prestazioni massime` (`0x0`), `PnPCapabilities = 24`.
- **Stato driver & azioni utili / ripristino rapido (controlli sola lettura: `Get-NetAdapter`, `Get-WinEvent` su `WLAN-AutoConfig/Operational` `ID 8003/4003/11004`):**
  1. **Sblocco immediato al volo:** staccare e reinserire fisicamente la chiavetta TP-Link dalla prolunga USB.
  2. **Pista driver ancora aperta (stato aggiornato al `02/01/2027`):** il precedente driver `Realtek 1030.52.1216.2025` (`09/01/2026`, `oem3.inf`) generava frequenti **`ID 8003` ("Rete disconnessa dal driver")** / **`ID 4003`** (e blocchi da `80s` in rimozione dispositivo). Il **`02/01/2027`** è stato ripristinato il driver ufficiale **`TP-Link Technologies 1030.52.1105.2025` (`08/12/2025`, `oem25.inf`)**, bloccati gli aggiornamenti automatici driver di Windows Update (`ExcludeWUDriversInQualityUpdate = 1`), e `sincronizza.ps1` ora usa 1 unico `.zip` invece di `~45` `kubectl cp`. Se ricompaiono `ID 8003` con il driver `TP-Link 1030.52.1105.2025`, valutare **`Realtek 1030.44.1001.2024` (`oem27.inf`)**.
  3. **Nota fisica prolunga/vicinanza:** se mai persistessero cadute anche cambiando driver, verificare che il problema non dipenda dall'hub USB `Genesys` / prolunga USB stessa o dalla saturazione da vicinanza estrema (`20 cm` dallo Spot Sky).

---

## 🎯 9. Checklist Obbligatoria Pre-Passaggio OneShot da `OMBRA_SIM` a `DEMO_IG` / `REALE`
Prima di abilitare ordini reali IG su OneShot (`DEMO_IG`, e poi `REALE`), eseguire e verificare **obbligatoriamente** questi passaggi (punto `3.1` già implementato in `Dashboard.py` / `trend_deals_manager.py`):
- **3.1 (Già predisposto su Trend):** `Dashboard.py` -> `chiudi_posizioni_trend_su_ig` usa `filtra_posizioni_trend_ig` (match esatto su `epic`, whitelist `trend_active_deals.json` + ticket in `posizioni_core`/`posizioni_incr`, esclusione `oneshot_active_deals.json`).
- **3.2 Fallback conferma in `Motore_Trend.py` (`invia_ordine_mercato`):** Nel fallback `GET /positions` (quando `confirms/{ref}` non ha restituito subito il `dealId`), escludere categoricamente i `dealId` presenti in `oneshot_active_deals.json` (`get_tutti_deal_oneshot_account(None)`) e introdurre `dealReference` parlanti dedicati (`TR_...` vs `OS_...`).
- **3.3 Riconoscimento OneShot in Pfoglio (`Dashboard.py`):** Integrare `is_deal_oneshot(conto, deal_id)` / `oneshot_active_deals.json` (e anagrafica `oneshot_config.json`) dentro `calcola_ruolo_posizione` e `chiudi_singola_posizione_ig` (e nella tabella `Pfoglio`), così le posizioni reali OneShot su IG siano riconosciute e chiudibili chirurgicamente (anche su EPIC diversi da `CONFIG_STRUMENTI` di Trend/Range, es. `Spot Gold ($1)` / `US 500 Cash (1$)`).
- **3.4 Protezione Working Orders OCO per Range (`Motore.py`):** Quando coesisteranno Range + OneShot sullo stesso conto IG (specie su EPIC condivisi, es. Forex), filtrare `ordini_totali` / `pendenti` e `pulisci_mercato` in `Motore.py` escludendo gli ID dei Working Order OCO aperti da OneShot (censiti su registro persistente dedicato).
- **3.5 Motore esecuzione `DEMO_IG` in `Motore_OneShot.py` (Regole confermate dall'utente il 30/12/2026):**
  - **Unico blocco rigoroso a priori sul conto:** **tetto Margine Totale max `70%`** (con cap `35%` singola posizione). Non si supera mai `70%` di margine impegnato.
  - **Regola invio Working Orders OCO su IG (`NO` skip preventivo sui pendenti vicini):** disattivare il blocco preventivo sui pendenti per distanza (`require_min_working_dist = False`) e **inviare l'ordine su IG fino a un massimo di `3` tentativi** (spaziati `2-3s` per rispettare il rate limiter); solo se IG rifiuta tutte e `3` le volte registrare `skip`.
  - **Ordini IG & tracciamento:** invio/cancellazione `/workingorders/otc` con `"forceOpen": True`, registrazione immediata in `oneshot_active_deals.json` (e registro Working Orders OCO), riconciliazione bidirezionale con IG.
  - **Minimi reali verificati su IG Italia (`29-30/12/2026`):** `DAX 40` `minDealSize = 0.5` (`minStop` notturno `8.0` / diurno `5.0`), `Spot Gold ($1)` `minDealSize = 0.1` (`minStop = 1.0`), `US 500 Cash (1$)` `minDealSize = 1.0` (`minStop = 2.0`). Regola tolleranza utente `-20%` applicata in `v12`: `0.8 / 4.0 / 4.0` (`DAX / Gold / US500`).
  - **Architettura target su `FIORDOK_REALE` e conti condivisi (`01/01/2027`):** su **`FIORDOK_REALE`** (obiettivo `15.000 €` complessivi: **`10.000 €` dedicati a Trend + `5.000 €` dedicati a OneShot**) gireranno insieme **`Trend + OneShot`** sullo stesso conto IG. Il dimensionamento OneShot (rischio `0,80%`, `Capitalizzazione utili` disattiva di default = `Capitale Fisso`, margine `35%`/`70%`) si basa sempre sul solo parametro editabile **`Capitale OneShot` (`capital_eur`)** (sommato al `P/L` OneShot solo se **`Capitalizzazione utili`** è attivo, mai sull'intero saldo conto condiviso con Trend), abbinato a verifica di sicurezza del margine disponibile reale su IG. Quando `Capitale OneShot = 5.000 €`, impostare su `FIORDOK_REALE` i `min_size` dedicati **`0.5` DAX 40 / `1.3` Spot Gold / `1.3` US 500 Cash** con **`Capitale Fisso`** (oppure **`0.5 / 1.0 / 1.0`** se **`Capitalizzazione utili`** è attiva — comunque sempre entro i minimi reali IG `0.5` DAX / `0.1` Spot Gold / `1.0` US 500 Cash) invece di `0.8 / 4.0 / 4.0` (pensati per `15.000 €`). In `v12` parametri OneShot battezzati e verificati su `12/12` mesi reali IG `2026` completi (`Gen–Dic 2026`): `DAX 07-19 H2`, `Spot Gold 00-22 H2` (rollover feriale fino alle `00:02`), `US 500 13-22 H2`, `TRAIL_0.5` su chiusura oraria `H1` post-entry e `Max 1 loss/gg per strumento`.

---

## 📅 10. Promemoria Scarico Storico IG Residuo su `FIORDOK_DEMO` (OneShot)
- **Stato archivio 4 mesi già presente (`01/09/2026 -> 29/12/2026`, `Logs_e_Cache/candele_oneshot_bt_*_HOUR.json`):**
  - `DAX 40` (`IX.D.DAX.IFMM.IP`): `2.015` candele H1 (`01/09 -> 29/12`).
  - `Spot Gold` (`$1`, `CS.D.CFEGOLD.CEB.IP`): `1.911` candele H1 (`01/09 -> 29/12`).
  - `US 500 Cash` (`1$`, `IX.D.SPTRD.IEB.IP`): `1.967` candele H1 (`01/09 -> 29/12`).
- **Quota residua verificata su `FIORDOK_DEMO` (`29/12/2026`):** `4.108 / 10.000`, con reset automatico settimanale stimato al **`04/01/2027` ore `05:31 CET`** (`allowanceExpiry = 452.059s`).
- **Azione proattiva richiesta dall'utente al/dopo il `04/01/2027` (`Piano 4 + 4 + 4 = Anno 2026 Completo`):**
  - Ricordare subito all'utente che la quota dati storici IG di **`FIORDOK_DEMO`** si è azzerata a `10.000` punti e chiedere conferma (Regola 6) per scaricare in sicurezza la tranche **`Mag–Giu–Lug–Ago 2026`** (`2026-05-01 -> 2026-08-31`, ~`6.000` punti totali = `~60%` quota su `DAX 40`, `Spot Gold ($1)`, `US 500 Cash (1$)`) -> raggiungendo **`8` mesi completi** con ~`4.000` punti di margine residuo.
  - Settimana successiva (`~11/01/2027`, dopo reset e verifica quota): scaricare sempre **SOLO su `FIORDOK_DEMO`** la tranche **`Gen–Feb–Mar–Apr 2026`** (`2026-01-01 -> 2026-04-30`, ~`6.000` punti) -> completando **tutto l'anno `2026` (`12` mesi)**.
  - **DIVIETO ASSOLUTO:** Non toccare MAI `DANY_DEMO` o `BONGIOLO_DEMO` per scaricare `/prices`.
- **Piano completo di revisione e aggiustamenti da proporre subito dopo lo scarico dei `+4` mesi (`8` mesi -> e poi `12` mesi completi `2026` + giorni live `H2`):**
  1. **Analisi girato live `OMBRA_SIM` in `H2` (`30/12 -> 04/01` su `DANY_DEMO`):** confrontare i trade reali tick-by-tick registrati in `oneshot_state.json` / `oneshot_journal.jsonl` (es. spread reali, falsi breakout notturni, tenuta trailing `TRAIL_0.5`, chiusura EOD `22:00`) con il backtest OHLC sugli stessi giorni.
  2. **Verifica orari e timeframe su `8–12` mesi reali IG (includendo i mesi primaverili/estivi `Mag–Ago 2026`):**
     - **`US 500 Cash (1$)`:** verificare su `8–12` mesi IG se `13–22 H2` confermi la superiorità vista sui `2` anni Yahoo rispetto a `09–22 H2` e `15–21 H1`, includendo anche il confronto con chiusura anticipata **`13–21 H2`**.
     - **`Spot Gold ($1)`:** verificare che `01–22 H2` resti profittevole e con DD controllato anche nei mesi `Mag–Ago`, confrontandolo con **`01–15 H2`** (solo Asia/Europa) ed eventuale esclusione della finestra delle **`05:00`**.
     - **`DAX 40`:** confrontare su `8–12` mesi `07–17 H2` (attuale) vs `08–22 H2` e `07–19 H2`.
     - Confronto `RIPARTENZA` (`B1`) vs `MAX 1/GG` su `8–12` mesi continui IG.
  3. **Scansione `min_size` e tolleranza `-20%`:** rieseguire il test su portafoglio combinato e singoli strumenti (`DAX`: `0.5 / 0.8 / 1.0 / 1.5`; `Spot Gold ($1)` e `US 500 Cash (1$)`: `1.0 / 4.0 / 5.0 / 6.0 / 7.0`) per verificare se mantenere `1.0 / 5.0 / 5.0` oppure applicare la tolleranza `-20%` fino a **`4.0`** (mai sotto `4.0`).
  4. **Micro-filtro anti-candele strette (`Range Min`):** rivalutare su `8–12` mesi IG `H2` + live `30/12 -> 04/01` se introdurre `min_range_pts` (es. `4 / 6 / 8` punti su `Spot Gold`, `4 / 6` su `US 500 Cash`). **Nota implementativa obbligatoria:** se approvato, implementarlo come parametro dedicato `min_range_pts` (controllo solo su `H - L`) e **NON** tramite `min_stop_dist` (`Min Stop IG`), per non bloccare in live ordini pendenti vicini al prezzo su candele larghe.
  5. **Trailing Stop (`TRAIL_0.5`) su `H2` già al primo cambio candela:** rimuovere in `apply_trailing_bar` il salto cieco della barra `H2` d'ingresso (`bar_ts <= entry_ts`, che su `H2` costringe ad attendere fino a `3h53'`, es. ingresso `17:07` -> primo TS alle `21:00`), tracciando l'`MFE` dai soli tick successivi a `entry_ts` così che la posizione attivi/aggiorni il `TS` **già alla chiusura della candela `H2` d'ingresso** (es. cambio candela delle `19:00`). Sui `8–12` mesi reali IG verificare prima di implementarlo il confronto con soglia `trail_activation_r` a `0.50R`, `0.75R` e `1.00R` (e controllo `TS` su `H2` al cambio candela vs `H1`).
  6. **Scansione `risk_per_trade_pct` (`0,20% -> 1,20%`) su `15.000 €`:** rieseguire sui `8–12` mesi reali IG (con e senza `compound`, analizzando `Rend/DD`, skip da `min_size` e blocchi da tetto margine `35%/70%`) la curva da `0,20%` a `1,20%` per confermare se `0,75%` resta il miglior punto d'equilibrio o se esiste una percentuale preferibile includendo i mesi estivi.
  7. **Scalatura `SL = 1/3` su candele B1 molto ampie (`max_range` -> `SL 1/3, TP 2R`):** verificare sui `8–12` mesi reali IG (con e senza `compound`, sia su portafoglio combinato sia per singolo strumento: `Spot Gold ($1)`, `DAX 40`, `US 500 Cash (1$)`) la regola senza skip: quando `range_pct >= soglia` (`0.8% / 1.0% / 1.2%`), ridurre `stop_range_mult` da `0.50` a **`1/3` (`0.333`)** (e confrontare `0.25`) mantenendo **`TP = 2.0R`** (`2/3` di B1) e `risk = 0.75%`. Controllare in particolare se differenziare la soglia tra `Spot Gold` (`0.8% / 1.0%`) e indici (`>= 1.0% / 1.2%`) per non aumentare il DD da pullback su `DAX`/`US 500` e verificare l'impatto dell'aumento size (`+50%`) sui tetti margine/nozionale.
  8. **Riduzione perdite in STOP (`Gross Loss` & `Max DD`, emersi dall'analisi del `31/12/2026`):** verificare sui `8–12` mesi reali IG (con e senza `compound`):
     - **Taglio fasce "trappola" su `Spot Gold`:** testare `01–15 H2` con esclusione della finestra delle **`05:00`** (sui `4` mesi ha tagliato `Gross Loss` da `-45.946 €` a `-36.717 €`, alzando `PF` da `1,55` a `1,72` e `WR` a `54,3%`, migliorando anche il netto).
     - **Freno giornaliero post-loss sullo stesso strumento ("anti-frullino"):** confrontare **rischio dimezzato (`0,375%`) dopo il `1°` loss giornaliero** sullo strumento e **`Max 1 loss/giorno` per strumento** (sui `4` mesi abbinati a `Gold 01–15 no 05` hanno ridotto `Gross Loss` del `-32% / -43%` e il `Max DD` da `-11,03%` a `-7,43% / -5,49%`).
     - *(Già verificato e scartato su `4` mesi IG: taglio `fakeout` a chiusura `H1`/`H2` e inversione contrarian su candele strette/ampie, entrambi peggiorativi su perdite e `PF`.)*
  9. **Decisione passaggi successivi:** solo dopo aver validato questi aggiustamenti sui `8–12` mesi, valutare l'eventuale implementazione dei punti `3.2–3.5` (Sezione 9) per il passaggio da `OMBRA_SIM` a `DEMO_IG`.

---

## 🚫 11. Regola Temporanea Strategie: Esclusione Completa di `FIORDOK_REALE`
- **FINO A NUOVA DISPOSIZIONE ESPLICITA DELL'UTENTE:** Nei ragionamenti, nelle analisi, nelle simulazioni, nei riepiloghi e in ogni proposta sulle strategie **NON** menzionare né considerare mai `FIORDOK_REALE` ("Fiordok Real", né il relativo taglio/ripartizione `5.000 €`).
- **Stato attivo dal `01/01/2027`:** Per tutto ciò che riguarda le strategie, `FIORDOK_REALE` non esiste finché non chiederai esplicitamente di cancellare questa regola.
