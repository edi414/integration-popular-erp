"""Cabeçalho da nota (data, número, fornecedor, valor): o monitor do G3 o manda vazio na
maioria das notas desde mar/2026. Vazio não pode virar dado nem apagar o que o XML preencheu."""
import logging
from unittest.mock import MagicMock

import pandas as pd

import handlers.db_connection as dbc
from services.notas_fiscais import CABECALHO, NotasFiscaisETL


def _etl():
    etl = object.__new__(NotasFiscaisETL)  # sem certificado nem conexão
    etl.logger = logging.getLogger("teste")
    return etl


def _linha(**kw):
    base = {"codigo": None, "chave_nfe": "2" * 44, "data_emissao": "", "fornecedor": "", "cpnj_cpf": "",
            "valor": 0, "natureza_operacao": "", "processed": False, "data_hora_entrada": "14/12/2026 19:21:14",
            "status_processamento": "Processado Total", "manifestacao": 1, "status_xml": "XML Disponível",
            "id_usuario_insercao": 7}
    return {**base, **kw}


def test_cabecalho_vazio_do_g3_vira_null_e_nao_zero_ou_texto_vazio():
    df = _etl().transform_data(pd.DataFrame([_linha()]))
    r = df.iloc[0]
    assert r["valor"] is None and r["fornecedor"] is None and r["cpnj_cpf"] is None
    assert r["data_emissao"] is None and r["natureza_operacao"] is None


def test_cabecalho_preenchido_passa_igual():
    df = _etl().transform_data(pd.DataFrame([_linha(
        codigo="1010152", data_emissao="14/12/2026 12:16:00", fornecedor="NUTRANE NUTRICAO ANIMAL LTDA",
        cpnj_cpf="04591114000104", valor="7124.63", natureza_operacao="VENDA")]))
    r = df.iloc[0]
    assert r["valor"] == 7124.63 and r["fornecedor"] == "NUTRANE NUTRICAO ANIMAL LTDA"
    assert str(r["data_emissao"]).startswith("2026-12-14 12:16")


def test_upsert_nao_apaga_cabecalho_com_null(monkeypatch):
    conn = dbc.DatabaseConnection({"host": "x", "port": 5432, "dbname": "x", "user": "x", "password": "x"})
    conn.connect = lambda: None
    conn.disconnect = lambda: None
    conn.connection = MagicMock()
    consultas = []
    monkeypatch.setattr(dbc, "execute_values", lambda cur, q, batch: consultas.append(q))
    conn.upsert("notas_fiscais", [{"chave": "1", "valor": None, "fornecedor": None, "status_xml": "XML Disponível",
                                   "data_emissao": None}],
                unique_columns=["chave"], keep_existing=CABECALHO)
    q = consultas[0]
    assert "valor = COALESCE(EXCLUDED.valor, notas_fiscais.valor)" in q
    assert "fornecedor = COALESCE(EXCLUDED.fornecedor, notas_fiscais.fornecedor)" in q
    assert "data_emissao = COALESCE(EXCLUDED.data_emissao, notas_fiscais.data_emissao)" in q
    assert "status_xml = EXCLUDED.status_xml" in q  # o resto continua sendo atualizado pelo G3


def test_upsert_sem_keep_existing_continua_igual(monkeypatch):
    conn = dbc.DatabaseConnection({"host": "x", "port": 5432, "dbname": "x", "user": "x", "password": "x"})
    conn.connect = lambda: None
    conn.disconnect = lambda: None
    conn.connection = MagicMock()
    consultas = []
    monkeypatch.setattr(dbc, "execute_values", lambda cur, q, batch: consultas.append(q))
    conn.upsert("contas_a_pagar", [{"id": 1, "valor": None}], unique_columns=["id"])
    assert "valor = EXCLUDED.valor" in consultas[0] and "COALESCE" not in consultas[0]
