"""update_price_surgical contra o SQL que a tela do ERP mandou ao banco.

Referência: tráfego do ERP para o MariaDB capturado em 14/12/2026 no servidor da loja.
- Kit Boneca 354138, sem linha A VISTA, salvo a 19,99 com custo 18,99:
    INSERT INTO Preco_produto_tipo_pagamento SET ... PRECO=19.9900, ID_USUARIO_INSERCAO=8,
      DATA_INSERCAO='2026-12-14', ID_USUARIO_EDICAO=null, DATA_EDICAO=null, MARKUP=5.2660,
      MARGEM=0, CUSTO_FINAL=18.9900, PRECO_ATACADO=0, QTD_ATACADO=0, COMISSAO=0
    CALL proc_atualizar_custo_e_preco_associado(354138,1,1,18.9900,19.9900)
    UPDATE estoque_produto ... VALOR_VENDA_PRINCIPAL=19.9900 ... where id_filial = 1 and id_produto = 354138
    CALL proc_atualizar_custo_e_preco_associado(354138,1,null,18.9900,19.9900)
- Indaiá 354669, com linha A VISTA, salvo a 2,48 com custo 0,97:
    UPDATE preco_produto_tipo_pagamento SET ... PRECO=2.4800, ID_USUARIO_EDICAO=8,
      DATA_EDICAO='2026-12-14', MARKUP=155.6700, CUSTO_FINAL=0.9700 ... WHERE id=22587
  e a mesma sequência de CALL / UPDATE do estoque.
"""
from decimal import Decimal

import pytest

from app.worker.config import config
from app.worker.repositories.mariadb_repository import MariaDBRepository, markup_g3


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
        if sql.startswith("SELECT COUNT(*), MAX(CUSTO_FINAL) FROM estoque_produto"):
            self._ultimo = (self.conn.n_estoque, self.conn.custo)
        elif sql.startswith("SELECT COUNT(*) FROM preco_produto_tipo_pagamento"):
            self._ultimo = (self.conn.n_pptp,)

    def fetchone(self):
        return self._ultimo

    def close(self):
        pass


class FakeConn:
    def __init__(self, n_estoque=1, n_pptp=1, custo=Decimal("18.990000"), erro=None, erro_em="UPDATE", linhas_insert=1):
        self.n_estoque, self.n_pptp, self.custo = n_estoque, n_pptp, custo
        self.erro, self.erro_em, self.linhas_insert = erro, erro_em, linhas_insert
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

    def escritas(self):
        """Comandos que gravam, na ordem: INSERT/UPDATE pela tabela, CALL pelo tipo de pagamento."""
        out = []
        for s, p in self.sqls:
            if s.startswith(("INSERT", "UPDATE")):
                out.append(" ".join(s.split()[:3]) if s.startswith("INSERT") else " ".join(s.split()[:2]))
            elif s.startswith("CALL"):
                out.append(f"CALL associado tipo={p[1]}")
        return out

    def params(self, prefixo):
        [p] = [p for s, p in self.sqls if s.startswith(prefixo)]
        return p


def repo(conn):
    r = MariaDBRepository()
    r.connection = conn
    return r


def test_markup_igual_ao_da_tela():
    assert markup_g3(Decimal("19.99"), Decimal("18.99")) == Decimal("5.266")
    assert markup_g3(Decimal("2.49"), Decimal("0.97")) == Decimal("156.701")
    assert markup_g3(Decimal("2.48"), Decimal("0.97")) == Decimal("155.670")
    assert markup_g3(Decimal("2.48"), Decimal("0")) is None


def test_cria_a_linha_como_a_tela_kit_boneca():
    conn = FakeConn(n_pptp=0, custo=Decimal("18.990000"))
    assert repo(conn).update_price_surgical(354138, 19.99, inserir_linha_a_vista=True, id_usuario=8) is True
    assert conn.escritas() == [
        "INSERT INTO preco_produto_tipo_pagamento",
        "CALL associado tipo=1",
        "UPDATE estoque_produto",
        "CALL associado tipo=None",
    ]
    [(sql, params)] = [(s, p) for s, p in conn.sqls if s.startswith("INSERT")]
    assert "VALUES (%s, 1, 1, %s, 0, %s, CURDATE(), NULL, NULL, %s, 0, %s, 0, 0)" in sql
    assert params == (354138, Decimal("19.99"), 8, Decimal("5.266"), Decimal("18.99"))
    assert [p for s, p in conn.sqls if s.startswith("CALL")] == [
        (354138, 1, Decimal("18.99"), Decimal("19.99")),
        (354138, None, Decimal("18.99"), Decimal("19.99")),
    ]
    assert conn.params("UPDATE estoque_produto") == (Decimal("19.99"), 354138)
    assert conn.fim == "commit"


def test_atualiza_a_linha_como_a_tela_indaia():
    conn = FakeConn(n_pptp=1, custo=Decimal("0.970000"))
    assert repo(conn).update_price_surgical(354669, 2.48, id_usuario=8) is True
    assert conn.escritas() == [
        "UPDATE preco_produto_tipo_pagamento",
        "CALL associado tipo=1",
        "UPDATE estoque_produto",
        "CALL associado tipo=None",
    ]
    sql, params = [(s, p) for s, p in conn.sqls if s.startswith("UPDATE preco_produto_tipo_pagamento")][0]
    assert "SET preco = %s, CUSTO_FINAL = %s, ID_USUARIO_EDICAO = %s, DATA_EDICAO = CURDATE() , MARKUP = %s" in sql
    assert params == (Decimal("2.48"), Decimal("0.97"), 8, Decimal("155.670"), 354669)
    assert conn.fim == "commit"


def test_update_com_custo_zero_atualiza_sem_mexer_no_markup():
    # 1.906 produtos com linha A VISTA têm custo 0 (14/12/2026); o worker já atualizava o preço deles.
    conn = FakeConn(n_pptp=1, custo=Decimal("0"))
    assert repo(conn).update_price_surgical(354669, 2.48, id_usuario=8) is True
    sql, params = [(s, p) for s, p in conn.sqls if s.startswith("UPDATE preco_produto_tipo_pagamento")][0]
    assert "MARKUP" not in sql
    assert params == (Decimal("2.48"), Decimal("0"), 8, 354669)


@pytest.mark.parametrize("custo", [Decimal("0"), None])
def test_sem_custo_nao_cria_a_linha(custo):
    # A tela não salva a linha sem custo (a Indaiá precisou de 0,97 digitado).
    conn = FakeConn(n_pptp=0, custo=custo)
    assert repo(conn).update_price_surgical(354669, 2.49, inserir_linha_a_vista=True) is False
    assert conn.escritas() == []
    assert conn.fim == "rollback"


def test_flag_desligada_atualiza_so_o_estoque():
    conn = FakeConn(n_pptp=0)
    assert repo(conn).update_price_surgical(354138, 19.99, inserir_linha_a_vista=False) is True
    assert conn.escritas() == ["UPDATE estoque_produto", "CALL associado tipo=None"]
    assert conn.fim == "commit"


def test_flag_vem_desligada_da_config(monkeypatch):
    monkeypatch.setattr(config, "G3_INSERIR_LINHA_A_VISTA", False)
    conn = FakeConn(n_pptp=0)
    repo(conn).update_price_surgical(354138, 19.99)
    assert "INSERT INTO preco_produto_tipo_pagamento" not in conn.escritas()


def test_flag_e_usuario_vem_da_config(monkeypatch):
    monkeypatch.setattr(config, "G3_INSERIR_LINHA_A_VISTA", True)
    monkeypatch.setattr(config, "G3_ID_USUARIO_EDICAO", 5)
    conn = FakeConn(n_pptp=0)
    assert repo(conn).update_price_surgical(354138, 19.99) is True
    assert conn.params("INSERT")[2] == 5


@pytest.mark.parametrize("linhas", [0, 2])
def test_insert_com_contagem_inesperada_desfaz(linhas):
    conn = FakeConn(n_pptp=0, linhas_insert=linhas)
    assert repo(conn).update_price_surgical(354138, 19.99, inserir_linha_a_vista=True) is False
    assert "UPDATE estoque_produto" not in conn.escritas()
    assert conn.fim == "rollback"


def test_erro_no_insert_desfaz_tudo():
    # Ex.: a linha foi criada pela tela entre a contagem e o INSERT (índice unique_preco).
    conn = FakeConn(n_pptp=0, erro=RuntimeError("Duplicate entry"), erro_em="INSERT")
    assert repo(conn).update_price_surgical(354138, 19.99, inserir_linha_a_vista=True) is False
    assert conn.fim == "rollback"


def test_erro_no_update_desfaz():
    conn = FakeConn(erro=RuntimeError("lock wait timeout"))
    assert repo(conn).update_price_surgical(354094, 45.0) is False
    assert conn.fim == "rollback"


@pytest.mark.parametrize("preco", [0, -1.0, None])
def test_preco_invalido_nao_grava_nada(preco):
    conn = FakeConn(n_pptp=0)
    assert repo(conn).update_price_surgical(354138, preco, inserir_linha_a_vista=True) is False
    assert conn.sqls == []


@pytest.mark.parametrize("n_estoque,n_pptp", [(0, 1), (0, 0), (2, 1), (2, 0), (1, 2)])
def test_contagem_inesperada_nao_grava(n_estoque, n_pptp):
    conn = FakeConn(n_estoque=n_estoque, n_pptp=n_pptp)
    assert repo(conn).update_price_surgical(354094, 45.0, inserir_linha_a_vista=True) is False
    assert conn.escritas() == []
    assert conn.fim == "rollback"


def test_contagem_trava_as_linhas_antes_de_gravar():
    conn = FakeConn()
    repo(conn).update_price_surgical(354094, 45.0)
    selects = [s for s, _ in conn.sqls if s.startswith("SELECT")]
    assert len(selects) == 2 and all(s.endswith("FOR UPDATE") for s in selects)
