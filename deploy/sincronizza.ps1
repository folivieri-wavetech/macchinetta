param (
    [string]$MessaggioCommit = "Aggiornamento codice e sincronizzazione server"
)

Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "1. VERIFICA SINTASSI PYTHON" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
python -m py_compile Dashboard.py Motore.py Motore_Trend.py Motore_OneShot.py trend_trades_manager.py trend_deals_manager.py oneshot_deals_manager.py oneshot_tab.py goldfinger_tab.py goldfinger_engine.py goldrush_tab.py goldrush_engine.py goldrush_fx_tab.py goldrush_fx_engine.py modulo_chirurgico_dany_reale.py xtrader.py macchinetta_oneshot\__init__.py macchinetta_oneshot\config.py macchinetta_oneshot\state.py macchinetta_oneshot\orb_engine.py macchinetta_oneshot\ig_stream.py macchinetta_oneshot\ig_live.py
if ($LASTEXITCODE -ne 0) {
    Write-Host "Errore di sintassi Python. Sincronizzazione interrotta." -ForegroundColor Red
    exit 1
}
Write-Host "Sintassi Python OK." -ForegroundColor Green

Write-Host "`n==========================================" -ForegroundColor Cyan
Write-Host "2. GIT COMMIT E PUSH" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
git add .
$status = git status --porcelain
if ($status) {
    git commit -m "$MessaggioCommit"
    git push origin master
    Write-Host "Push su GitHub (master) completato." -ForegroundColor Green
} else {
    Write-Host "Nessun cambiamento da committare su Git." -ForegroundColor Yellow
}

Write-Host "`n==========================================" -ForegroundColor Cyan
Write-Host "3. COPIA FILE NELLA PVC KUBERNETES (/data)" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan

$ROOT = Resolve-Path "$PSScriptRoot\.."
$KUBECTL = "$ROOT\kubectl.exe"
$KUBECONFIG = "$ROOT\local.yaml"

$maxTentativi = 30
$attesaSecondi = 10
$POD_DASH = ""

for ($i = 1; $i -le $maxTentativi; $i++) {
    $errFile = [System.IO.Path]::GetTempFileName()
    $out = (& $KUBECTL --kubeconfig=$KUBECONFIG get pod -n macchinetta -l component=dashboard --field-selector=status.phase=Running -o jsonpath="{.items[0].metadata.name}" 2>$errFile)
    if ("$out".Trim() -match '^macchinetta-dashboard-[a-z0-9-]+$') {
        $POD_DASH = "$out".Trim()
        Remove-Item $errFile -ErrorAction SilentlyContinue
        break
    }
    
    # Fallback se in fase di rollout
    $outFallback = (& $KUBECTL --kubeconfig=$KUBECONFIG get pod -n macchinetta -l component=dashboard -o jsonpath="{.items[0].metadata.name}" 2>>$errFile)
    if ("$outFallback".Trim() -match '^macchinetta-dashboard-[a-z0-9-]+$') {
        $POD_DASH = "$outFallback".Trim()
        Remove-Item $errFile -ErrorAction SilentlyContinue
        break
    }

    $errTxt = Get-Content $errFile -Raw -ErrorAction SilentlyContinue
    Remove-Item $errFile -ErrorAction SilentlyContinue
    if ($errTxt -match "Unauthorized|provide credentials") {
        Write-Host "Token kubeconfig scaduto (401). Serve nuovo KubeConfig da Rancher." -ForegroundColor Red
        exit 1
    }
    if ($errTxt -match "Forbidden") {
        Write-Host "Server in fase di allineamento sessione/cache (tentativo $i di $maxTentativi). Attendo $attesaSecondi secondi..." -ForegroundColor Yellow
    } else {
        Write-Host "In attesa disponibilità pod Dashboard (tentativo $i di $maxTentativi)..." -ForegroundColor Yellow
    }
    Start-Sleep -Seconds $attesaSecondi
}

if (-not $POD_DASH) {
    Write-Host "Nessun pod Dashboard trovato nel namespace macchinetta dopo $maxTentativi tentativi." -ForegroundColor Red
    exit 1
}
Write-Host "Trovato pod Dashboard: $POD_DASH" -ForegroundColor Yellow

$bundleRel = ".tmp_macchinetta_sync.zip"
Push-Location $ROOT
try {
    $packPy = @'
import json, os, sys, zipfile

zip_path = sys.argv[1]
required_files = [
    "Dashboard.py",
    "Motore.py",
    "Motore_Trend.py",
    "trend_trades_manager.py",
    "trend_deals_manager.py",
    "ig_request_manager.py",
]
optional_files = [
    "Motore_OneShot.py",
    "modulo_chirurgico_dany_reale.py",
    "goldfinger_engine.py",
    "goldfinger_tab.py",
    "goldrush_engine.py",
    "goldrush_tab.py",
    "goldrush_fx_engine.py",
    "goldrush_fx_tab.py",
    "xtrader.py",
    "XTrader.xlsx",
    "oneshot_deals_manager.py",
    "oneshot_tab.py",
    "hull_trend.json",
    "DANY_REALE/.env",
    "FIORDOK_REALE/.env",
]
folder_dirs = ["macchinetta_oneshot", "macchinetta_trend", "Sistema"]

to_pack = []
for f in required_files:
    if not os.path.isfile(f):
        raise FileNotFoundError(f"File obbligatorio mancante: {f}")
    to_pack.append((f, f))
for f in optional_files:
    if os.path.isfile(f):
        to_pack.append((f, f))
for d in folder_dirs:
    if os.path.isdir(d):
        for name in sorted(os.listdir(d)):
            fp = os.path.join(d, name)
            if os.path.isfile(fp):
                to_pack.append((fp, f"{d}/{name}"))

with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
    for src, arc in to_pack:
        zf.write(src, arcname=arc)
    zf.writestr("_sync_manifest.json", json.dumps([arc for _, arc in to_pack], indent=2))

with zipfile.ZipFile(zip_path, "r") as zf:
    bad = zf.testzip()
    if bad is not None:
        raise RuntimeError(f"Archivio ZIP corrotto su: {bad}")

kb = os.path.getsize(zip_path) / 1024.0
print(f"Pacchetto sync pronto: {len(to_pack)} file ({kb:.1f} KB compressi)")
'@
    $packB64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($packPy))
    python -c "import base64, sys; exec(base64.b64decode(sys.argv[1]).decode('utf-8'))" "$packB64" "$bundleRel"
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Errore nella creazione del pacchetto ZIP locale. Sincronizzazione interrotta." -ForegroundColor Red
        exit 1
    }

    & $KUBECTL --kubeconfig=$KUBECONFIG cp "$bundleRel" "macchinetta/${POD_DASH}:/tmp/macchinetta_sync.zip"
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Errore durante il trasferimento del pacchetto su Kubernetes. Nessun file modificato su /data." -ForegroundColor Red
        exit 1
    }

    $applyPy = @'
import glob, json, os, shutil, sys, uuid, zipfile

zip_path = "/tmp/macchinetta_sync.zip"
data_root = "/data"
if not os.path.isfile(zip_path):
    raise FileNotFoundError(zip_path)

with zipfile.ZipFile(zip_path, "r") as zf:
    bad = zf.testzip()
    if bad is not None:
        raise RuntimeError(f"ZIP trasferito corrotto su: {bad}")
    names = [n for n in zf.namelist() if n != "_sync_manifest.json"]
    for arc in names:
        rel = arc.replace("\\", "/").lstrip("/")
        if not rel or ".." in rel.split("/"):
            raise ValueError(f"Percorso non valido nello ZIP: {arc}")
        dst = os.path.join(data_root, rel)
        parent = os.path.dirname(dst)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_dst = f"{dst}.tmp.{os.getpid()}_{uuid.uuid4().hex[:8]}"
        with zf.open(arc, "r") as src_f, open(tmp_dst, "wb") as out_f:
            shutil.copyfileobj(src_f, out_f)
        os.replace(tmp_dst, dst)

try:
    os.remove(zip_path)
except Exception:
    pass

arch_dir = os.path.join(data_root, "Archivio_Hyper")
os.makedirs(arch_dir, exist_ok=True)
for hp in glob.glob(os.path.join(data_root, "hyper_*.py")):
    try:
        shutil.move(hp, os.path.join(arch_dir, os.path.basename(hp)))
    except Exception:
        pass

hull_src = os.path.join(data_root, "hull_trend.json")
if os.path.isfile(hull_src):
    for acc in ("FIORDOK_DEMO", "DANY_DEMO", "BONGIOLO_DEMO", "FIORDOK_REALE", "Logs_e_Cache"):
        acc_dir = os.path.join(data_root, acc)
        os.makedirs(acc_dir, exist_ok=True)
        shutil.copy2(hull_src, os.path.join(acc_dir, "hull_trend.json"))

dest = os.path.join(data_root, "FIORDOK_REALE")
src = os.path.join(data_root, "FIORDOK_DEMO")
os.makedirs(dest, exist_ok=True)
if not glob.glob(os.path.join(dest, "candele_*.json")) and os.path.isdir(src):
    for p in glob.glob(os.path.join(src, "candele_*.json")):
        shutil.copy2(p, os.path.join(dest, os.path.basename(p)))
    for extra in ("cache_ultimi_rilevamenti_kj.json", "radar_trend.json"):
        ep = os.path.join(src, extra)
        if os.path.exists(ep) and not os.path.exists(os.path.join(dest, extra)):
            shutil.copy2(ep, os.path.join(dest, extra))
if not os.path.exists(os.path.join(dest, "memoria_trend.json")):
    instruments = ["AUD/NZD","CAD/JPY","CHF/JPY","EUR/JPY","GBP/JPY","GBP/USD","USD/CAD","USD/CHF","USD/JPY","Spot Gold","US 500 Cash"]
    mem = {n: {"timeframe": "HOUR", "size": 4, "size_max": 10, "scala": 2, "auto_restart": False, "attivo": False, "comando_reset": False, "direzione": "", "stato": "FLAT", "tipo_strategia": "TREND", "posizioni_core": [], "posizioni_incr": [], "storico_wip_trend": []} for n in instruments}
    with open(os.path.join(dest, "memoria_trend.json"), "w", encoding="utf-8") as f:
        json.dump(mem, f, indent=4)
if not os.path.exists(os.path.join(dest, "memoria_parametri.json")):
    with open(os.path.join(dest, "memoria_parametri.json"), "w", encoding="utf-8") as f:
        json.dump({}, f, indent=4)
if not os.path.exists(os.path.join(dest, "storico_operazioni.csv")):
    with open(os.path.join(dest, "storico_operazioni.csv"), "w", encoding="utf-8") as f:
        f.write("Data Ora,Strumento,Operazione,Profitto EUR,Deal ID\n")

print(f"Estratti e allineati atomically {len(names)} file su /data.")
'@
    $applyB64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($applyPy))
    & $KUBECTL --kubeconfig=$KUBECONFIG exec -n macchinetta $POD_DASH -- python3 -c "import base64; exec(base64.b64decode('$applyB64').decode('utf-8'))"
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Errore durante l'estrazione del pacchetto su /data. Sincronizzazione interrotta." -ForegroundColor Red
        exit 1
    }
    Write-Host "File propagati correttamente nella PVC condivisa (/data)." -ForegroundColor Green
} finally {
    Remove-Item $bundleRel -Force -ErrorAction SilentlyContinue
    Pop-Location
}

Write-Host "`n==========================================" -ForegroundColor Cyan
Write-Host "4. ROLLOUT RESTART DEI DEPLOYMENT" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
& $KUBECTL --kubeconfig=$KUBECONFIG apply -f deploy/motore.yaml -n macchinetta
& $KUBECTL --kubeconfig=$KUBECONFIG rollout restart deploy/macchinetta-dashboard -n macchinetta
& $KUBECTL --kubeconfig=$KUBECONFIG rollout restart deploy/macchinetta-motore-bongiolo deploy/macchinetta-motore-dany deploy/macchinetta-motore-fiordok deploy/macchinetta-motore-fiordok-reale -n macchinetta
& $KUBECTL --kubeconfig=$KUBECONFIG rollout status deploy/macchinetta-dashboard -n macchinetta --timeout=120s
& $KUBECTL --kubeconfig=$KUBECONFIG rollout status deploy/macchinetta-motore-dany -n macchinetta --timeout=120s
& $KUBECTL --kubeconfig=$KUBECONFIG rollout status deploy/macchinetta-motore-fiordok -n macchinetta --timeout=120s

Write-Host "`n==========================================" -ForegroundColor Cyan
Write-Host "5. VERIFICA HEALTH CHECK" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
$health = curl.exe -k -s -o /dev/null -w "%{http_code}" https://macchinetta.wavetech.it/_stcore/health
if ($health -eq "200") {
    Write-Host "Dashboard attiva e raggiungibile con successo (HTTP 200) su https://macchinetta.wavetech.it" -ForegroundColor Green
    # Risveglio immediato sessione Dashboard
    & curl.exe -k -s -o /dev/null https://macchinetta.wavetech.it/
} else {
    Write-Host "Health check ha restituito HTTP $health (attendi qualche secondo)." -ForegroundColor Yellow
}
