import pytest

from app.worker.config import config
from app.worker.repositories.mariadb_repository import MariaDBRepository


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self._ultimo = None
        self.rowcount = -1

    def execute(self, sql, params=None):
        sql = " ".join(sql.split())
        self.conn.sqls.append((sql, params))
        if self.conn.erro and sql.startswith(self.conn.erro_em):
            raise self.conn.erro
        if sql.startswith("INSERT"):
            self.rowcount = self.conn.linhas_insert
        if sql.startswith("SELECT COUNT(*) FROM estoque_produto"):
            self._ultimo = (self.conn.n_estoque,)
        elif sql.startswith("SELECT COUNT(*) FROM preco_produto_tipo_pagamento"):
            self._ultimo = (self.conn.n_pptp,)

    def fetchone(self):
        return self._ultimo

    def close(self):
        pass


class FakeConn:
    def __init__(self, n_estoque=1, n_pptp=1, erro=None, erro_em="UPDATE", linhas_insert=1):
        self.n_estoque, self.n_pptp, self.erro, self.erro_em = n_estoque, n_pptp, erro, erro_em
        self.linhas_insert = linhas_insert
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

    def inserts(self):
        return [(s, p) for s, p in self.sqls if s.startswith("INSERT")]


def repo(conn):
    r = MariaDBRepository()
    r.connection = conn
    return r


def test_com_as_duas_linhas_atualiza_as_duas():
    conn = FakeConn(n_estoque=1, n_pptp=1)
    assert repo(conn).update_price_surgical(354094, 45.0) is True
    assert conn.updates() == ["UPDATE estoque_produto", "UPDATE preco_produto_tipo_pagamento"]
    assert conn.fim == "commit"


def test_sem_linha_a_vista_e_flag_desligada_atualiza_so_o_estoque():
    # Granplast 354094 em 07/12/2026: o INNER JOIN afetava 0 linhas e dava ROLLBACK.
    conn = FakeConn(n_estoque=1, n_pptp=0)
    assert repo(conn).update_price_surgical(354094, 45.0, inserir_linha_a_vista=False) is True
    assert conn.updates() == ["UPDATE estoque_produto"]
    assert conn.inserts() == []
    assert conn.fim == "commit"


def test_flag_vem_desligada_da_config(monkeypatch):
    monkeypatch.setattr(config, "G3_INSERIR_LINHA_A_VISTA", False)
    conn = FakeConn(n_estoque=1, n_pptp=0)
    repo(conn).update_price_surgical(354094, 45.0)
    assert conn.inserts() == []


def test_sem_linha_a_vista_e_flag_ligada_cria_a_linha(monkeypatch):
    # Issue #15: sem a linha A VISTA o caixa diz "produto não encontrado".
    monkeypatch.setattr(config, "G3_INSERIR_LINHA_A_VISTA", True)
    monkeypatch.setattr(config, "G3_ID_USUARIO_EDICAO", 5)
    conn = FakeConn(n_estoque=1, n_pptp=0)
    assert repo(conn).update_price_surgical(354094, 45.0) is True
    assert conn.updates() == ["UPDATE estoque_produto"]
    [(sql, params)] = conn.inserts()
    assert sql.startswith("INSERT INTO preco_produto_tipo_pagamento")
    # A linha é a A VISTA (emitente 1, tipo 1), com o preço da pessoa, o custo do estoque e o usuário.
    assert "SELECT id_produto, 1, 1, %s, CUSTO_FINAL, %s, CURDATE() FROM estoque_produto" in sql
    assert "id_filial = 1 AND ATIVO = 1" in sql
    assert params == (45.0, 5, 354094)
    assert conn.fim == "commit"


def test_com_linha_a_vista_nao_insere_mesmo_com_flag():
    conn = FakeConn(n_estoque=1, n_pptp=1)
    repo(conn).update_price_surgical(354094, 45.0, inserir_linha_a_vista=True)
    assert conn.inserts() == []
    assert conn.updates() == ["UPDATE estoque_produto", "UPDATE preco_produto_tipo_pagamento"]


@pytest.mark.parametrize("linhas", [0, 2])
def test_insert_com_contagem_inesperada_desfaz(linhas):
    conn = FakeConn(n_estoque=1, n_pptp=0, linhas_insert=linhas)
    assert repo(conn).update_price_surgical(354094, 45.0, inserir_linha_a_vista=True) is False
    assert conn.fim == "rollback"


def test_erro_no_insert_desfaz_o_update_do_estoque():
    # Ex.: a linha foi criada pela tela entre a contagem e o INSERT (índice unique_preco).
    conn = FakeConn(n_estoque=1, n_pptp=0, erro=RuntimeError("Duplicate entry"), erro_em="INSERT")
    assert repo(conn).update_price_surgical(354094, 45.0, inserir_linha_a_vista=True) is False
    assert conn.updates() == ["UPDATE estoque_produto"]
    assert conn.fim == "rollback"


@pytest.mark.parametrize("preco", [0, -1.0, None])
def test_preco_invalido_nao_grava_nada(preco):
    conn = FakeConn(n_estoque=1, n_pptp=0)
    assert repo(conn).update_price_surgical(354094, preco, inserir_linha_a_vista=True) is False
    assert conn.sqls == []


@pytest.mark.parametrize("n_estoque,n_pptp", [(0, 1), (0, 0), (2, 1), (2, 0), (1, 2)])
def test_contagem_inesperada_nao_atualiza(n_estoque, n_pptp):
    conn = FakeConn(n_estoque=n_estoque, n_pptp=n_pptp)
    assert repo(conn).update_price_surgical(354094, 45.0, inserir_linha_a_vista=True) is False
    assert conn.updates() == []
    assert conn.inserts() == []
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
