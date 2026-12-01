import pandas as pd

from handlers.nfe_parser import NFeParser
from services.nfe_processor import NFeProcessorETL

CONFIG_FALSO = {"host": "x", "port": 5432, "dbname": "x", "user": "x", "password": "x"}


def _det(n_item, descricao="ARROZ 5KG", valor="25.00"):
    return f"""
    <det nItem="{n_item}">
      <prod><cProd>1</cProd><cEAN>7896005800010</cEAN><xProd>{descricao}</xProd><NCM>10063021</NCM>
        <CFOP>5102</CFOP><uCom>UN</uCom><qCom>1.0000</qCom><vProd>{valor}</vProd>
        <cEANTrib>7896005800010</cEANTrib><uTrib>UN</uTrib><qTrib>1.0000</qTrib><vUnTrib>{valor}</vUnTrib></prod>
      <imposto><ICMS><ICMS00><CST>00</CST><vBC>0</vBC><pICMS>0</pICMS><vICMS>0</vICMS></ICMS00></ICMS></imposto>
    </det>"""


def _xml(*dets):
    return f"""<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe"><NFe>
      <infNFe Id="NFe35260300000000000000550010000000011000000010">{''.join(dets)}</infNFe>
    </NFe></nfeProc>"""


def test_parser_guarda_numero_do_item_e_mantem_itens_iguais():
    itens = NFeParser().parse_items(_xml(_det(1), _det(2), _det(3, "FEIJAO", "8.00")))
    assert [i["numero_item"] for i in itens] == [1, 2, 3]
    # dois itens idênticos na mesma nota continuam sendo dois itens
    assert itens[0]["descricao"] == itens[1]["descricao"]
    assert itens[0]["valor_total"] == itens[1]["valor_total"]


class _EtlSemBanco(NFeProcessorETL):
    """Simula 250 notas pendentes que falham sempre."""

    def __init__(self):
        super().__init__(CONFIG_FALSO)
        self.pendentes = [f"chave{i}" for i in range(250)]
        self.consultas = 0

    def extract_unprocessed_xmls(self, limit=100, ignorar=()):
        self.consultas += 1
        assert self.consultas < 10, "run_etl entrou em loop"
        chaves = [c for c in self.pendentes if c not in set(ignorar)][:limit]
        return pd.DataFrame({"chave": chaves, "arquivo_xml": [b"x"] * len(chaves)})

    def process_and_load(self, df_xmls):
        return 0


def test_run_etl_nao_entra_em_loop_com_notas_que_sempre_falham(monkeypatch):
    monkeypatch.setattr("services.nfe_processor.time.sleep", lambda _: None)
    etl = _EtlSemBanco()
    etl.run_etl()
    assert etl.consultas == 3  # lotes de 100, 100 e 50, cada nota tentada uma vez
