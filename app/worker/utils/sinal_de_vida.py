"""Sinal de vida do worker: um arquivo cuja data de modificação o supervisor
(app/worker/supervisor.py) acompanha. O worker atualiza a cada volta do loop do
BRPOP (no máximo 30 s) e a cada tentativa de reconexão; se o arquivo ficar
parado, o worker está vivo mas não está escutando a fila."""

from pathlib import Path

ARQUIVO = Path(__file__).resolve().parents[3] / "logs" / "worker.heartbeat"


def bater(arquivo: Path = ARQUIVO) -> None:
    try:
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        arquivo.touch()
    except OSError:
        pass  # sinal de vida nunca derruba o worker
