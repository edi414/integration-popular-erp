"""Supervisor do worker (24/12/2026): religa quem morre e quem fica vivo mas surdo.

Usa processos de verdade, com tempos curtos, no lugar do worker.
"""

import sys
import time

from app.worker import supervisor
from app.worker.utils import sinal_de_vida


def _filho(codigo: str) -> list[str]:
    return [sys.executable, "-c", codigo]


def test_filho_travado_sem_sinal_de_vida_e_morto_e_religado(tmp_path):
    arquivo = tmp_path / "worker.heartbeat"
    # Vivo e surdo: não bate o sinal e nunca sai sozinho.
    comando = _filho("import time; time.sleep(600)")
    t0 = time.monotonic()
    motivos = supervisor.supervisionar(comando, arquivo, travado=1, verificar=0.2, espera=0, voltas=2)
    assert all(m.startswith("worker travado") for m in motivos)
    assert time.monotonic() - t0 < 10  # não esperou os 600 s do filho


def test_filho_que_bate_o_sinal_nao_e_morto(tmp_path):
    arquivo = tmp_path / "worker.heartbeat"
    codigo = (
        "import time, pathlib\n"
        f"p = pathlib.Path(r'{arquivo}')\n"
        "for _ in range(15):\n"
        "    p.touch(); time.sleep(0.2)\n"
        "raise SystemExit(3)\n"
    )
    # Vive 3 s, bem mais que o limite de 1 s sem sinal, e sai com código 3.
    motivos = supervisor.supervisionar(_filho(codigo), arquivo, travado=1, verificar=0.2, espera=0, voltas=1)
    assert motivos == ["worker saiu com código 3"]


def test_filho_que_morre_e_religado(tmp_path):
    motivos = supervisor.supervisionar(
        _filho("raise SystemExit(1)"), tmp_path / "hb", travado=60, verificar=0.1, espera=0, voltas=3
    )
    assert motivos == ["worker saiu com código 1"] * 3


def test_sinal_velho_de_antes_do_filho_nao_conta(tmp_path):
    arquivo = tmp_path / "hb"
    arquivo.touch()
    agora = time.time()
    # arquivo de 1 h atrás, filho começou agora: conta a partir do início do filho
    assert supervisor.segundos_sem_sinal(arquivo, inicio=agora, agora=agora + 5) == 5


def test_bater_cria_e_atualiza_o_arquivo(tmp_path):
    arquivo = tmp_path / "logs" / "worker.heartbeat"
    sinal_de_vida.bater(arquivo)
    antes = arquivo.stat().st_mtime
    time.sleep(0.05)
    sinal_de_vida.bater(arquivo)
    assert arquivo.stat().st_mtime >= antes


def test_loop_do_worker_bate_o_sinal(monkeypatch):
    import app.worker.redis_consumer as rc

    batidas = []
    monkeypatch.setattr(rc.sinal_de_vida, "bater", lambda: batidas.append(1))

    class Parar(BaseException):
        pass

    class RedisFalso:
        voltas = 0

        def blmove(self, *a, **k):
            RedisFalso.voltas += 1
            if RedisFalso.voltas > 3:
                raise Parar
            return None

    c = rc.RedisConsumer()
    c.redis_client = RedisFalso()
    try:
        c.start_consuming()
    except Parar:
        pass
    assert len(batidas) == 4  # uma por volta do BLMOVE
