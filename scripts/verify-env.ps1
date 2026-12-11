Write-Host "=== Convera Backend Environment Check ===" -ForegroundColor Cyan

$tools = @(
    @{ Name = "Node.js"; Cmd = { node -v } },
    @{ Name = "npm"; Cmd = { npm -v } },
    @{ Name = "Git"; Cmd = { git --version } },
    @{ Name = "Docker CLI"; Cmd = { docker --version } },
    @{ Name = "Docker Daemon"; Cmd = { docker info --format "{{.ServerVersion}}" } },
    @{ Name = "Python"; Cmd = { python --version } }
)

foreach ($t in $tools) {
    try {
        $out = & $t.Cmd 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
            Write-Host ("[OK]   {0,-15} : {1}" -f $t.Name, ($out | Select-Object -First 1)) -ForegroundColor Green
        } else {
            Write-Host ("[MISS] {0,-15} : Not installed or daemon stopped" -f $t.Name) -ForegroundColor Yellow
        }
    } catch {
        Write-Host ("[MISS] {0,-15} : Not available" -f $t.Name) -ForegroundColor Yellow
    }
}
