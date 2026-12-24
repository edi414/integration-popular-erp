"""Supervisor do worker da loja: religa o worker se ele morrer ou travar.

Por que existe: o agendador do Windows não religa um processo que sai com erro
(o RestartCount só vale quando a tarefa falha ao iniciar), e o worker já ficou
vivo mas surdo uma noite inteira (23/12/2026). Este processo não usa rede nem
banco: só acompanha o filho e o arquivo de sinal de vida
(app/worker/utils/sinal_de_vida.py). Mesmo padrão do clip_buffer do
watchdog-pdv com o ffmpeg: o filho cai, espera e sobe outro.

- Filho morreu → espera ESPERA_RELIGAR_SEGUNDOS e sobe outro.
- Sinal de vida parado há mais de TRAVADO_SEGUNDOS → mata o filho (com a árvore
  de processos, por causa do lançador do venv no Windows) e sobe outro.

A tarefa agendada roda `python -m app.worker.supervisor`.
"""

import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from app.worker.utils import sinal_de_vida

RAIZ = Path(__file__).resolve().parents[2]
COMANDO = [sys.executable, "-u", "-m", "app.worker.worker"]
# O loop bate a cada 30 s no máximo (BLMOVE) e um evento leva segundos: o G3 é
# local, o ACBr desiste em 15 s, o webhook em 10 s. 2 min parado é travamento.
TRAVADO_SEGUNDOS = 120
VERIFICAR_SEGUNDOS = 15
ESPERA_RELIGAR_SEGUNDOS = 10


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} - supervisor - {msg}", flush=True)


def segundos_sem_sinal(arquivo: Path, inicio: float, agora: float) -> float:
    """Desde o último sinal, contando do início do filho: um arquivo velho de
    antes deste filho não conta como travamento."""
    try:
        ultimo = max(arquivo.stat().st_mtime, inicio)
    except OSError:
        ultimo = inicio
    return agora - ultimo


def matar(processo: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(processo.pid), "/T", "/F"], capture_output=True)
    else:
        processo.kill()
    try:
        processo.wait(timeout=30)
    except subprocess.TimeoutExpired:
        log(f"filho {processo.pid} não terminou em 30 s depois do kill")


def supervisionar(
    comando=COMANDO,
    arquivo: Path = sinal_de_vida.ARQUIVO,
    travado: float = TRAVADO_SEGUNDOS,
    verificar: float = VERIFICAR_SEGUNDOS,
    espera: float = ESPERA_RELIGAR_SEGUNDOS,
    voltas: int | None = None,
) -> list[str]:
    """Roda para sempre (voltas=None). Devolve o motivo de cada religada (testes)."""
    motivos: list[str] = []
    while voltas is None or len(motivos) < voltas:
        try:
            processo = subprocess.Popen(comando, cwd=RAIZ)
        except OSError as e:
            log(f"não consegui iniciar o worker: {e}; tentando de novo em {espera:.0f} s")
            time.sleep(espera)
            continue
        inicio = time.time()
        log(f"worker iniciado (pid {processo.pid})")
        while True:
            time.sleep(verificar)
            if processo.poll() is not None:
                motivo = f"worker saiu com código {processo.returncode}"
                break
            parado = segundos_sem_sinal(arquivo, inicio, time.time())
            if parado > travado:
                motivo = f"worker travado: sem sinal de vida há {parado:.0f} s"
                matar(processo)
                break
        motivos.append(motivo)
        log(f"{motivo}; religando em {espera:.0f} s")
        time.sleep(espera)
    return motivos


def main() -> None:
    log(f"supervisor no ar: religa se o worker morrer ou ficar {TRAVADO_SEGUNDOS} s sem sinal de vida")
    while True:
        try:
            supervisionar()
        except KeyboardInterrupt:
            raise
        except Exception as e:  # nunca deixar o supervisor morrer
            log(f"erro no supervisor: {e!r}; recomeçando em {ESPERA_RELIGAR_SEGUNDOS} s")
            time.sleep(ESPERA_RELIGAR_SEGUNDOS)


if __name__ == "__main__":
    main()
