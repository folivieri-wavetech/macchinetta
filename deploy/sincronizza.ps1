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

Push-Location $ROOT
try {
    & $KUBECTL --kubeconfig=$KUBECONFIG cp Dashboard.py "macchinetta/${POD_DASH}:/data/Dashboard.py"
    & $KUBECTL --kubeconfig=$KUBECONFIG cp Motore.py "macchinetta/${POD_DASH}:/data/Motore.py"
    & $KUBECTL --kubeconfig=$KUBECONFIG cp Motore_Trend.py "macchinetta/${POD_DASH}:/data/Motore_Trend.py"
    if (Test-Path "Motore_OneShot.py") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp Motore_OneShot.py "macchinetta/${POD_DASH}:/data/Motore_OneShot.py"
    }
    & $KUBECTL --kubeconfig=$KUBECONFIG cp trend_trades_manager.py "macchinetta/${POD_DASH}:/data/trend_trades_manager.py"
    & $KUBECTL --kubeconfig=$KUBECONFIG cp trend_deals_manager.py "macchinetta/${POD_DASH}:/data/trend_deals_manager.py"
    & $KUBECTL --kubeconfig=$KUBECONFIG cp ig_request_manager.py "macchinetta/${POD_DASH}:/data/ig_request_manager.py"
    if (Test-Path "modulo_chirurgico_dany_reale.py") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp modulo_chirurgico_dany_reale.py "macchinetta/${POD_DASH}:/data/modulo_chirurgico_dany_reale.py"
    }
    if (Test-Path "goldfinger_engine.py") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp goldfinger_engine.py "macchinetta/${POD_DASH}:/data/goldfinger_engine.py"
    }
    if (Test-Path "goldfinger_tab.py") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp goldfinger_tab.py "macchinetta/${POD_DASH}:/data/goldfinger_tab.py"
    }
    if (Test-Path "goldrush_engine.py") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp goldrush_engine.py "macchinetta/${POD_DASH}:/data/goldrush_engine.py"
    }
    if (Test-Path "goldrush_tab.py") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp goldrush_tab.py "macchinetta/${POD_DASH}:/data/goldrush_tab.py"
    }
    if (Test-Path "goldrush_fx_engine.py") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp goldrush_fx_engine.py "macchinetta/${POD_DASH}:/data/goldrush_fx_engine.py"
    }
    if (Test-Path "goldrush_fx_tab.py") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp goldrush_fx_tab.py "macchinetta/${POD_DASH}:/data/goldrush_fx_tab.py"
    }
    & $KUBECTL --kubeconfig=$KUBECONFIG exec -n macchinetta $POD_DASH -- sh -c "mkdir -p /data/Archivio_Hyper /data/FIORDOK_REALE && mv /data/hyper_*.py /data/Archivio_Hyper/ 2>/dev/null || true"
    if (Test-Path "xtrader.py") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp xtrader.py "macchinetta/${POD_DASH}:/data/xtrader.py"
    }
    if (Test-Path "XTrader.xlsx") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp "XTrader.xlsx" "macchinetta/${POD_DASH}:/data/XTrader.xlsx"
    }
    if (Test-Path "oneshot_deals_manager.py") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp oneshot_deals_manager.py "macchinetta/${POD_DASH}:/data/oneshot_deals_manager.py"
    }
    if (Test-Path "oneshot_tab.py") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp oneshot_tab.py "macchinetta/${POD_DASH}:/data/oneshot_tab.py"
    }
    if (Test-Path "macchinetta_oneshot") {
        & $KUBECTL --kubeconfig=$KUBECONFIG exec -n macchinetta $POD_DASH -- sh -c "mkdir -p /data/macchinetta_oneshot"
        Get-ChildItem -Path "macchinetta_oneshot" -File | ForEach-Object {
            $fname = $_.Name
            & $KUBECTL --kubeconfig=$KUBECONFIG cp "macchinetta_oneshot/$fname" "macchinetta/${POD_DASH}:/data/macchinetta_oneshot/$fname"
        }
    }
    Get-ChildItem -Path "macchinetta_trend" -File | ForEach-Object {
        $fname = $_.Name
        & $KUBECTL --kubeconfig=$KUBECONFIG cp "macchinetta_trend/$fname" "macchinetta/${POD_DASH}:/data/macchinetta_trend/$fname"
    }
    Get-ChildItem -Path "Sistema" -File | ForEach-Object {
        $fname = $_.Name
        & $KUBECTL --kubeconfig=$KUBECONFIG cp "Sistema/$fname" "macchinetta/${POD_DASH}:/data/Sistema/$fname"
    }
    if (Test-Path "hull_trend.json") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp "hull_trend.json" "macchinetta/${POD_DASH}:/data/hull_trend.json"
        foreach ($acc in @("FIORDOK_DEMO", "DANY_DEMO", "BONGIOLO_DEMO", "FIORDOK_REALE", "Logs_e_Cache")) {
            & $KUBECTL --kubeconfig=$KUBECONFIG cp "hull_trend.json" "macchinetta/${POD_DASH}:/data/$acc/hull_trend.json"
        }
    }
    if (Test-Path "DANY_REALE/.env") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp "DANY_REALE/.env" "macchinetta/${POD_DASH}:/data/DANY_REALE/.env"
    }
    if (Test-Path "FIORDOK_REALE/.env") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp "FIORDOK_REALE/.env" "macchinetta/${POD_DASH}:/data/FIORDOK_REALE/.env"
    }
    $seedFiordokReale = @'
import os, glob, shutil, json, sys
dest = "/data/FIORDOK_REALE"
src = "/data/FIORDOK_DEMO"
os.makedirs(dest, exist_ok=True)
if not glob.glob(os.path.join(dest, "candele_*.json")) and os.path.isdir(src):
    for p in glob.glob(os.path.join(src, "candele_*.json")):
        shutil.copy2(p, os.path.join(dest, os.path.basename(p)))
    for extra in ("cache_ultimi_rilevamenti_kj.json", "radar_trend.json"):
        ep = os.path.join(src, extra)
        if os.path.exists(ep) and not os.path.exists(os.path.join(dest, extra)):
            shutil.copy2(ep, os.path.join(dest, extra))
if not os.path.exists(os.path.join(dest, "memoria_trend.json")):
    sys.path.insert(0, "/data")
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
'@
    $seedB64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($seedFiordokReale))
    & $KUBECTL --kubeconfig=$KUBECONFIG exec -n macchinetta $POD_DASH -- python3 -c "import base64; exec(base64.b64decode('$seedB64').decode())"
    Write-Host "File propagati correttamente nella PVC condivisa (/data)." -ForegroundColor Green
} finally {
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
