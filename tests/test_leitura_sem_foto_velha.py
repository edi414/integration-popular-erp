"""As leituras do repositório não podem deixar transação aberta.

A conexão tem autocommit desligado e o G3 roda em REPEATABLE READ: o primeiro
SELECT abre uma transação e, enquanto ela não termina, toda leitura seguinte vê
o banco como estava naquele instante. Em 26/12/2026 a primeira etiqueta do dia
(11:46) abriu a foto; a Coca-Cola foi para R$ 11,99 às 12:39 (log_pptp) e a
etiqueta das 12:41 saiu a R$ 9,99, o preço da foto.
"""

import pytest

from app.worker.repositories.mariadb_repository import MariaDBRepository


class FakeCursor:
    def __init__(self, conn, linha):
        self.conn = conn
        self.linha = linha
        self.rowcount = 1

    def execute(self, sql, params=None):
        self.conn.transacao_aberta = True

    def fetchone(self):
        return self.linha

    def fetchall(self):
        return [self.linha] if self.linha else []

    def close(self):
        pass


class FakeConn:
    def __init__(self, linha):
        self.linha = linha
        self.transacao_aberta = False

    def is_connected(self):
        return True

    def cursor(self, dictionary=False):
        return FakeCursor(self, self.linha)

    def rollback(self):
        self.transacao_aberta = False

    def commit(self):
        self.transacao_aberta = False


def repo_com(linha):
    repo = MariaDBRepository()
    repo.connection = FakeConn(linha)
    return repo


LEITURAS = [
    ("get_produto_etiqueta", ("7894900701517",), {"ID": 4473, "PRECO": 11.99}),
    ("get_produto_by_gtin", ("7894900701517",), {"ID": 4473}),
    ("find_produtos_com_codigo", ("7894900701517", 1), {"ID": 4473}),
    ("get_id_produto_by_gtin", ("7894900701517",), (4473,)),
]


@pytest.mark.parametrize("metodo, args, linha", LEITURAS, ids=[m for m, _, _ in LEITURAS])
def test_leitura_termina_a_transacao(metodo, args, linha):
    repo = repo_com(linha)
    getattr(repo, metodo)(*args)
    assert not repo.connection.transacao_aberta


def test_leitura_que_falha_tambem_termina_a_transacao():
    repo = repo_com({"ID": 1})

    def explode(sql, params=None):
        repo.connection.transacao_aberta = True
        raise RuntimeError("caiu")

    original = repo.connection.cursor

    def cursor(dictionary=False):
        c = original(dictionary)
        c.execute = explode
        return c

    repo.connection.cursor = cursor
    with pytest.raises(RuntimeError):
        repo.get_produto_etiqueta("7894900701517")
    assert not repo.connection.transacao_aberta
