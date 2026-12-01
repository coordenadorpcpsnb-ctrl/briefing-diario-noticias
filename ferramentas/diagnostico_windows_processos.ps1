# Diagnostico TEMPORARIO do travamento no CI Windows (Fase 1B.1A.3).
# Lista SOMENTE processos Python/pip: PID, PPID, nome, nome do pai, inicio
# (UTC) e uma CATEGORIA derivada da linha de comando. A linha de comando e as
# variaveis de ambiente NUNCA sao impressas. Somente leitura: nao encerra
# nenhum processo.
param([string]$Rotulo = "coleta")
$ErrorActionPreference = "Stop"
$seguro = [regex]'[^A-Za-z0-9_.-]'
$rot = $seguro.Replace($Rotulo, "_")
if ($rot.Length -gt 60) { $rot = $rot.Substring(0, 60) }
$todos = @(Get-CimInstance -ClassName Win32_Process -OperationTimeoutSec 30)
$porPid = @{}
foreach ($p in $todos) { $porPid[[int]$p.ProcessId] = $p }
$alvos = @($todos | Where-Object { $_.Name -match '^(python|pythonw|py|pip)[0-9.]*\.exe$' })
Write-Output ("[diag-windows] PROCESSOS {0} total_sistema={1} python={2}" -f $rot, $todos.Count, $alvos.Count)
foreach ($p in $alvos) {
  $cl = [string]$p.CommandLine
  $cat = "outro"
  if ($cl -match 'sintetico') { $cat = "pytest_sintetico" }
  elseif ($cl -match '\s-I\s+-c\s') { $cat = "auxiliar_python_-I_-c" }
  elseif ($cl -match 'pytest') { $cat = "pytest" }
  elseif ($cl -match '\bpip\b') { $cat = "pip" }
  $pai = $porPid[[int]$p.ParentProcessId]
  $nomePai = "(encerrado)"
  if ($pai) { $nomePai = $seguro.Replace([string]$pai.Name, "_") }
  $ini = "?"
  if ($p.CreationDate) { $ini = $p.CreationDate.ToUniversalTime().ToString("HH:mm:ss") }
  Write-Output ("[diag-windows] PID={0} PPID={1} nome={2} pai={3} inicio_utc={4} categoria={5}" -f `
    $p.ProcessId, $p.ParentProcessId, $seguro.Replace([string]$p.Name, "_"), $nomePai, $ini, $cat)
}
