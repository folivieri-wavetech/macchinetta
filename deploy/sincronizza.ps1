param (
    [string]$MessaggioCommit = "Aggiornamento codice e sincronizzazione server"
)

Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "1. VERIFICA SINTASSI PYTHON" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
python -m py_compile Dashboard.py Motore.py Motore_Trend.py trend_trades_manager.py trend_deals_manager.py goldfinger_tab.py goldfinger_engine.py goldrush_tab.py goldrush_engine.py goldrush_fx_tab.py goldrush_fx_engine.py modulo_chirurgico_dany_reale.py xtrader.py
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
    & $KUBECTL --kubeconfig=$KUBECONFIG exec -n macchinetta $POD_DASH -- sh -c "mkdir -p /data/Archivio_Hyper && mv /data/hyper_*.py /data/Archivio_Hyper/ 2>/dev/null || true"
    if (Test-Path "xtrader.py") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp xtrader.py "macchinetta/${POD_DASH}:/data/xtrader.py"
    }
    if (Test-Path "XTrader.xlsx") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp "XTrader.xlsx" "macchinetta/${POD_DASH}:/data/XTrader.xlsx"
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
        foreach ($acc in @("FIORDOK_DEMO", "DANY_DEMO", "BONGIOLO_DEMO", "Logs_e_Cache")) {
            & $KUBECTL --kubeconfig=$KUBECONFIG cp "hull_trend.json" "macchinetta/${POD_DASH}:/data/$acc/hull_trend.json"
        }
    }
    if (Test-Path "DANY_REALE/.env") {
        & $KUBECTL --kubeconfig=$KUBECONFIG cp "DANY_REALE/.env" "macchinetta/${POD_DASH}:/data/DANY_REALE/.env"
    }
    Write-Host "File propagati correttamente nella PVC condivisa (/data)." -ForegroundColor Green
} finally {
    Pop-Location
}

Write-Host "`n==========================================" -ForegroundColor Cyan
Write-Host "4. ROLLOUT RESTART DEI DEPLOYMENT" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan
& $KUBECTL --kubeconfig=$KUBECONFIG apply -f deploy/motore.yaml -n macchinetta
& $KUBECTL --kubeconfig=$KUBECONFIG rollout restart deploy/macchinetta-dashboard -n macchinetta
& $KUBECTL --kubeconfig=$KUBECONFIG rollout restart deploy/macchinetta-motore-bongiolo deploy/macchinetta-motore-dany deploy/macchinetta-motore-fiordok -n macchinetta
& $KUBECTL --kubeconfig=$KUBECONFIG rollout status deploy/macchinetta-dashboard -n macchinetta --timeout=120s
& $KUBECTL --kubeconfig=$KUBECONFIG rollout status deploy/macchinetta-motore-dany -n macchinetta --timeout=120s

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
