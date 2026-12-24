import json

from app.worker.redis_consumer import RedisConsumer


class FakeRedis:
    def __init__(self):
        self.listas, self.ttl = {}, {}

    def lpush(self, chave, valor):
        self.listas.setdefault(chave, []).insert(0, valor)

    def expire(self, chave, segundos):
        self.ttl[chave] = segundos


def consumer():
    c = RedisConsumer()
    c.redis_client = FakeRedis()
    return c


def test_resultado_volta_para_quem_pediu():
    c = consumer()
    c._responder_etiqueta({"type": "imprimir_etiqueta", "id_pedido": "abc"}, {"status": "sucesso"})
    assert [json.loads(v) for v in c.redis_client.listas["etiqueta_resultado:abc"]] == [{"status": "sucesso"}]
    assert c.redis_client.ttl["etiqueta_resultado:abc"] == 600


def test_sem_id_pedido_nao_grava_nada():
    c = consumer()
    c._responder_etiqueta({"type": "imprimir_etiqueta"}, {"status": "sucesso"})
    assert c.redis_client.listas == {}


def test_conexao_morta_nao_trava_o_worker(monkeypatch):
    """23/12/2026: BRPOP com timeout=0 numa conexão morta travou o worker a noite toda."""
    import app.worker.redis_consumer as rc

    criados = {}

    class RedisFalso:
        def __init__(self, **kw):
            criados.update(kw)

        def ping(self):
            return True

        def lmove(self, *a):
            return None

    monkeypatch.setattr(rc.redis, "Redis", RedisFalso)
    RedisConsumer().connect()
    assert criados["socket_timeout"] > rc.BRPOP_TIMEOUT_SEGUNDOS > 0
    assert criados["socket_keepalive"] is True


def test_timeout_ao_reconectar_nao_mata_o_worker(monkeypatch):
    """23/12/2026 17:52: TimeoutError no ping da reconexão escapou do connect() e o processo morreu."""
    import app.worker.redis_consumer as rc

    tentativas = []

    class RedisFalso:
        def __init__(self, **kw):
            pass

        def ping(self):
            tentativas.append(1)
            if len(tentativas) < 3:
                raise rc.redis.exceptions.TimeoutError("Timeout connecting to server")
            return True

        def lmove(self, *a):
            return None

    monkeypatch.setattr(rc.redis, "Redis", RedisFalso)
    monkeypatch.setattr(rc.time, "sleep", lambda s: None)
    c = RedisConsumer()
    c.connect()
    assert len(tentativas) == 3 and c.redis_client is not None
