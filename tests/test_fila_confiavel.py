"""Fila confiável (24/12/2026): evento só sai do Redis depois de aplicado.

Redis em memória (fakeredis) com os mesmos comandos do servidor.
"""

import json

import fakeredis
import pytest

import app.worker.redis_consumer as rc

PRECO = json.dumps({"type": "update_price", "ean": "7891000000001", "preco": "9,99"})
GTIN = json.dumps({"type": "update_gtin", "gtin_atual": "7891000000001", "gtin_novo": "7891000000002"})
ETIQUETA = json.dumps({"type": "imprimir_etiqueta", "gtin": "7891000000001", "qtd": 1, "id_pedido": "x"})


@pytest.fixture
def consumidor(monkeypatch):
    aplicados = []
    monkeypatch.setattr(rc, "handle_price_update", lambda e: aplicados.append(("preco", e["ean"])))
    monkeypatch.setattr(rc, "handle_gtin_update", lambda e: aplicados.append(("gtin", e["gtin_novo"])) or {})
    monkeypatch.setattr(rc, "handle_imprimir_etiqueta", lambda e: aplicados.append(("etiqueta", e["gtin"])) or {"status": "sucesso"})
    monkeypatch.setattr(rc.RedisConsumer, "_notify_webhook", lambda self, p: None)
    c = rc.RedisConsumer()
    c.redis_client = fakeredis.FakeRedis(decode_responses=True)
    c.aplicados = aplicados
    return c


def uma_volta(c):
    """Uma volta do loop, como em start_consuming."""
    data = c.redis_client.blmove(rc.QUEUE_NAME, rc.PROCESSANDO, 1, "RIGHT", "LEFT")
    if data is not None:
        c._processar(data)
        c.redis_client.lrem(rc.PROCESSANDO, 1, data)
        c.redis_client.hdel(rc.TENTATIVAS, data)
    return data


def test_evento_aplicado_sai_de_tudo(consumidor):
    r = consumidor.redis_client
    r.lpush(rc.QUEUE_NAME, PRECO)
    uma_volta(consumidor)
    assert consumidor.aplicados == [("preco", "7891000000001")]
    assert r.llen(rc.QUEUE_NAME) == 0 and r.llen(rc.PROCESSANDO) == 0


def test_ordem_continua_do_mais_antigo_para_o_mais_novo(consumidor):
    r = consumidor.redis_client
    r.lpush(rc.QUEUE_NAME, PRECO)  # chegou primeiro
    r.lpush(rc.QUEUE_NAME, GTIN)
    uma_volta(consumidor), uma_volta(consumidor)
    assert [a[0] for a in consumidor.aplicados] == ["preco", "gtin"]


def test_worker_morto_no_meio_devolve_o_evento_e_ele_sai_primeiro(consumidor):
    r = consumidor.redis_client
    r.lpush(rc.QUEUE_NAME, PRECO)
    r.blmove(rc.QUEUE_NAME, rc.PROCESSANDO, 1, "RIGHT", "LEFT")  # PRECO em mãos, worker morre
    r.lpush(rc.QUEUE_NAME, GTIN)  # chega outro enquanto estava parado
    consumidor.recuperar_em_processamento()
    uma_volta(consumidor), uma_volta(consumidor)
    assert [a[0] for a in consumidor.aplicados] == ["preco", "gtin"]


def test_etiqueta_recuperada_e_descartada_para_nao_imprimir_repetida(consumidor):
    r = consumidor.redis_client
    r.lpush(rc.QUEUE_NAME, ETIQUETA)
    r.blmove(rc.QUEUE_NAME, rc.PROCESSANDO, 1, "RIGHT", "LEFT")
    assert consumidor.recuperar_em_processamento() == 0
    assert r.llen(rc.QUEUE_NAME) == 0 and r.llen(rc.PROCESSANDO) == 0
    assert uma_volta(consumidor) is None and consumidor.aplicados == []


def test_evento_que_sempre_derruba_o_worker_vai_para_falhas(consumidor):
    r = consumidor.redis_client
    r.lpush(rc.QUEUE_NAME, PRECO)
    for _ in range(rc.MAX_TENTATIVAS):
        r.blmove(rc.QUEUE_NAME, rc.PROCESSANDO, 1, "RIGHT", "LEFT")  # pega e "morre"
        assert consumidor.recuperar_em_processamento() == 1
    r.blmove(rc.QUEUE_NAME, rc.PROCESSANDO, 1, "RIGHT", "LEFT")
    assert consumidor.recuperar_em_processamento() == 0
    assert r.lrange(rc.FALHAS, 0, -1) == [PRECO]
    assert r.llen(rc.QUEUE_NAME) == 0 and r.llen(rc.PROCESSANDO) == 0


def test_erro_do_handler_nao_devolve_o_evento(consumidor, monkeypatch):
    def quebra(e):
        raise RuntimeError("G3 fora")
    monkeypatch.setattr(rc, "handle_price_update", quebra)
    r = consumidor.redis_client
    r.lpush(rc.QUEUE_NAME, PRECO)
    uma_volta(consumidor)
    assert r.llen(rc.QUEUE_NAME) == 0 and r.llen(rc.PROCESSANDO) == 0


def test_conectar_recupera(monkeypatch):
    falso = fakeredis.FakeRedis(decode_responses=True)
    falso.lpush(rc.PROCESSANDO, PRECO)
    monkeypatch.setattr(rc.redis, "Redis", lambda **kw: falso)
    c = rc.RedisConsumer()
    c.connect()
    assert falso.lrange(rc.QUEUE_NAME, 0, -1) == [PRECO] and falso.llen(rc.PROCESSANDO) == 0
