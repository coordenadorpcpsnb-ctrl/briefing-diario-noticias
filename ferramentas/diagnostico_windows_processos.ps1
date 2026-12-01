# Diagnostico TEMPORARIO do travamento no CI Windows (Fases 1B.1A.3/1B.1A.4).
# Lista processos Python/pip e, se -RaizPid for informado, TODOS os
# descendentes desse PID (por PPID). Para cada processo: PID, PPID, nome,
# nome do pai, inicio (UTC e epoch), categoria derivada da linha de comando e
# se descende da raiz. A linha de comando e as variaveis de ambiente NUNCA sao
# impressas. Somente leitura: nao encerra nenhum processo.
param([string]$Rotulo = "coleta", [int]$RaizPid = 0)
$ErrorActionPreference = "Stop"
$seguro = [regex]'[^A-Za-z0-9_.-]'
$rot = $seguro.Replace($Rotulo, "_")
if ($rot.Length -gt 60) { $rot = $rot.Substring(0, 60) }
$todos = @(Get-CimInstance -ClassName Win32_Process -OperationTimeoutSec 20)
$porPid = @{}
$filhos = @{}
foreach ($p in $todos) {
  $porPid[[int]$p.ProcessId] = $p
  $pp = [int]$p.ParentProcessId
  if (-not $filhos.ContainsKey($pp)) { $filhos[$pp] = New-Object System.Collections.ArrayList }
  [void]$filhos[$pp].Add([int]$p.ProcessId)
}
$descendentes = @{}
if ($RaizPid -gt 0) {
  $fila = New-Object System.Collections.Queue
  $fila.Enqueue($RaizPid)
  while ($fila.Count -gt 0) {
    $atual = [int]$fila.Dequeue()
    if ($filhos.ContainsKey($atual)) {
      foreach ($f in $filhos[$atual]) {
        if ($f -ne $atual -and -not $descendentes.ContainsKey($f)) { $descendentes[$f] = $true; $fila.Enqueue($f) }
      }
    }
  }
}
$alvos = @($todos | Where-Object { $_.Name -match '^(python|pythonw|py|pip)[0-9.]*\.exe$' -or $descendentes.ContainsKey([int]$_.ProcessId) -or [int]$_.ProcessId -eq $RaizPid })
Write-Output ("[diag-windows] PROCESSOS {0} raiz={1} total_sistema={2} listados={3} descendentes_da_raiz={4}" -f $rot, $RaizPid, $todos.Count, $alvos.Count, $descendentes.Count)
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
  $epoch = 0
  if ($p.CreationDate) {
    $ini = $p.CreationDate.ToUniversalTime().ToString("HH:mm:ss")
    $epoch = [int64](([DateTimeOffset]$p.CreationDate.ToUniversalTime()).ToUnixTimeSeconds())
  }
  $papel = "fora_da_etapa"
  if ([int]$p.ProcessId -eq $RaizPid) { $papel = "raiz" } elseif ($descendentes.ContainsKey([int]$p.ProcessId)) { $papel = "descendente" }
  Write-Output ("[diag-windows] PID={0} PPID={1} nome={2} pai={3} inicio_utc={4} inicio_epoch={5} categoria={6} papel={7}" -f `
    $p.ProcessId, $p.ParentProcessId, $seguro.Replace([string]$p.Name, "_"), $nomePai, $ini, $epoch, $cat, $papel)
}
