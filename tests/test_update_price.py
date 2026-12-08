import pytest

from app.worker.repositories.mariadb_repository import MariaDBRepository


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._ultimo = None

    def execute(self, sql, params=None):
        sql = " ".join(sql.split())
        self.conn.sqls.append((sql, params))
        if self.conn.erro and sql.startswith("UPDATE"):
            raise self.conn.erro
        if sql.startswith("SELECT COUNT(*) FROM estoque_produto"):
            self._ultimo = (self.conn.n_estoque,)
        elif sql.startswith("SELECT COUNT(*) FROM preco_produto_tipo_pagamento"):
            self._ultimo = (self.conn.n_pptp,)

    def fetchone(self):
        return self._ultimo

    def close(self):
        pass


class FakeConn:
    def __init__(self, n_estoque=1, n_pptp=1, erro=None):
        self.n_estoque, self.n_pptp, self.erro = n_estoque, n_pptp, erro
        self.sqls = []
        self.fim = None

    def is_connected(self):
        return True

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.fim = "commit"

    def rollback(self):
        self.fim = "rollback"

    def updates(self):
        return [s.split(" SET")[0] for s, _ in self.sqls if s.startswith("UPDATE")]


def repo(conn):
    r = MariaDBRepository()
    r.connection = conn
    return r


def test_com_as_duas_linhas_atualiza_as_duas():
    conn = FakeConn(n_estoque=1, n_pptp=1)
    assert repo(conn).update_price_surgical(354094, 45.0) is True
    assert conn.updates() == ["UPDATE estoque_produto", "UPDATE preco_produto_tipo_pagamento"]
    assert conn.fim == "commit"


def test_sem_linha_de_preco_por_pagamento_atualiza_so_o_estoque():
    # Granplast 354094 em 07/12/2026: o INNER JOIN afetava 0 linhas e dava ROLLBACK.
    conn = FakeConn(n_estoque=1, n_pptp=0)
    assert repo(conn).update_price_surgical(354094, 45.0) is True
    assert conn.updates() == ["UPDATE estoque_produto"]
    assert conn.fim == "commit"


def test_nunca_insere():
    conn = FakeConn(n_estoque=1, n_pptp=0)
    repo(conn).update_price_surgical(354094, 45.0)
    assert not any("INSERT" in s.upper() for s, _ in conn.sqls)


@pytest.mark.parametrize("n_estoque,n_pptp", [(0, 1), (0, 0), (2, 1), (1, 2)])
def test_contagem_inesperada_nao_atualiza(n_estoque, n_pptp):
    conn = FakeConn(n_estoque=n_estoque, n_pptp=n_pptp)
    assert repo(conn).update_price_surgical(354094, 45.0) is False
    assert conn.updates() == []
    assert conn.fim == "rollback"


def test_contagem_trava_as_linhas_antes_do_update():
    conn = FakeConn()
    repo(conn).update_price_surgical(354094, 45.0)
    selects = [s for s, _ in conn.sqls if s.startswith("SELECT")]
    assert len(selects) == 2 and all(s.endswith("FOR UPDATE") for s in selects)


def test_erro_no_update_desfaz():
    conn = FakeConn(erro=RuntimeError("lock wait timeout"))
    assert repo(conn).update_price_surgical(354094, 45.0) is False
    assert conn.fim == "rollback"
