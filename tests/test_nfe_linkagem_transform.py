import pandas as pd
import pytest

from services.nfe_linkagem import NfeLinkagemETL

CONFIG_FALSO = {"host": "x", "port": 5432, "dbname": "x", "user": "x", "password": "x"}


def _linha(**sobrescritas):
    linha = {
        "chave": "35260300000000000000550010000000011000000010",
        "id_tipo_pagamento": 1,
        "descricao_produto_ne": "ARROZ 5KG",
        "ncm_produto_ne": "10063021",
        "cfop_produto_ne": "1102",
        "unidade_produto_ne": "UN",
        "quantidade_produto_ne": "10.000000",
        "valor_icms_produto_ne": "0.000000",
        "valor_total_produto_ne": "250.000000",
        "valor_unitario_produto_ne": "25.000000",
        "fator_multiplicativo_ne": "1.000000",
        "quantidade_total_produto_fatorado_ne": "10.000000",
        "valor_unitario_produto_fatorado_ne": "25.000000",
        "id_produto": 123,
        "notLinkado": 0,
        "cfop_xml": "5102",
        "codigo_produto_cad": "123",
        "numero_item": 1,
        "cean_produto_ne": "7896005800010",
        "codigo_produto_ne": "ABC-01",
    }
    linha.update(sobrescritas)
    return linha


@pytest.fixture
def etl():
    return NfeLinkagemETL(CONFIG_FALSO, CONFIG_FALSO)


def _transformar(etl, *linhas):
    return etl.transform_data(pd.DataFrame(list(linhas)))


def test_novas_colunas_saem_no_resultado(etl):
    linha = _transformar(etl, _linha()).iloc[0]
    assert linha["cean_produto_ne"] == "7896005800010"
    assert linha["numero_item"] == 1
    assert isinstance(linha["numero_item"], int)
    assert linha["codigo_produto_ne"] == "ABC-01"


@pytest.mark.parametrize("cean", ["SEM GTIN", "sem gtin", " SEM GTIN ", "", "   ", None])
def test_cean_sem_codigo_vira_null(etl, cean):
    assert _transformar(etl, _linha(cean_produto_ne=cean)).iloc[0]["cean_produto_ne"] is None


def test_cean_preserva_zeros_a_esquerda_e_tira_espacos(etl):
    linha = _transformar(etl, _linha(cean_produto_ne=" 00012345678905 ")).iloc[0]
    assert linha["cean_produto_ne"] == "00012345678905"


def test_item_ausente_no_left_join_vira_null_e_nao_string_none(etl):
    linha = _transformar(
        etl, _linha(numero_item=None, cean_produto_ne=None, codigo_produto_ne=None)
    ).iloc[0]
    assert linha["numero_item"] is None
    assert linha["cean_produto_ne"] is None
    assert linha["codigo_produto_ne"] is None
