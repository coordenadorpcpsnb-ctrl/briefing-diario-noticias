#!/usr/bin/env bash
# Diagnostico TEMPORARIO do travamento no CI Windows (Fase 1B.1A.3).
#
# Uso: diagnostico_windows_etapa.sh ROTULO ATRASO_AMOSTRA_S comando [args...]
#
# - Emite marcadores constantes [diag-windows] INICIO/FIM/SAIDA_DO_PASSO com
#   horario UTC, duracao e codigo de saida do comando (sem ocultar falhas: o
#   script termina com o mesmo codigo).
# - Se o comando ainda estiver em execucao apos ATRASO_AMOSTRA_S segundos,
#   registra uma AMOSTRA dos processos Python (PID, PPID, nome, inicio,
#   categoria) enquanto o possivel travamento acontece.
# - Ao terminar o comando, registra os processos Python remanescentes.
#   Se o log mostrar "SAIDA_DO_PASSO" mas o passo do Actions nao terminar,
#   o passo esta sendo mantido por outro processo (ex.: descendente que herdou
#   a saida do passo).
# O comando e passado como argumentos (sem eval, sem interpolacao em shell).
set -u
rotulo="${1:-}"
atraso="${2:-}"
case "$rotulo" in ""|*[!A-Za-z0-9_]*) echo "[diag-windows] rotulo invalido" >&2; exit 2 ;; esac
case "$atraso" in ""|*[!0-9]*) echo "[diag-windows] atraso invalido" >&2; exit 2 ;; esac
shift 2
[ "$#" -ge 1 ] || { echo "[diag-windows] comando ausente" >&2; exit 2; }

dir_script="$(cd "$(dirname "$0")" && pwd)"
ps1="$dir_script/diagnostico_windows_processos.ps1"
coletar() {
  if command -v pwsh >/dev/null 2>&1; then
    pwsh -NoProfile -NonInteractive -File "$ps1" -Rotulo "$1" || echo "[diag-windows] coleta de processos falhou ($1)"
  else
    echo "[diag-windows] pwsh indisponivel; coleta de processos nao realizada ($1)"
  fi
}

bandeira="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/diag-${rotulo}.XXXXXX")"
rm -f "$bandeira"
echo "[diag-windows] INICIO $rotulo $(date -u +%Y-%m-%dT%H:%M:%SZ)"
(
  i=0
  while [ "$i" -lt "$atraso" ]; do
    [ -e "$bandeira" ] && exit 0
    sleep 1
    i=$((i + 1))
  done
  echo "[diag-windows] AMOSTRA $rotulo ainda em execucao apos ${atraso}s $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  coletar "durante_$rotulo"
) &
amostrador=$!
inicio=$SECONDS
"$@"
rc=$?
touch "$bandeira"
wait "$amostrador" 2>/dev/null
rm -f "$bandeira"
echo "[diag-windows] FIM $rotulo rc=$rc duracao_s=$((SECONDS - inicio)) $(date -u +%Y-%m-%dT%H:%M:%SZ)"
coletar "apos_$rotulo"
echo "[diag-windows] SAIDA_DO_PASSO $rotulo rc=$rc $(date -u +%Y-%m-%dT%H:%M:%SZ)"
exit "$rc"
