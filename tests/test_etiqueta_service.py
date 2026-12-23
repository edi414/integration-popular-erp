import socket
import threading
from decimal import Decimal

import pytest

from app.worker.services.etiqueta_service import (
    ACBrClient,
    ACBrError,
    EtiquetaService,
    montar_comandos,
)

# Etiqueta que a tela do ERP mandou ao ACBrMonitor em 22/12/2026 15:20 (LOG.TXT),
# repetida por fora da tela às 19:06 e conferida na impressora.
PASSPORT_LOG = [
    "ETQ.Desativar",
    "ETQ.SetTemperatura(8)",
    "ETQ.SetMargemEsquerda(0)",
    "ETQ.SetAvanco(600)",
    "ETQ.SetPorta(LPT8)",
    "ETQ.SetDPI(0)",
    "ETQ.SetOrigem(0)",
    "ETQ.SetBackFeed(0)",
    "ETQ.SetUnidade(0)",
    "ETQ.Ativar",
    "ETQ.IniciarEtiqueta",
    'ETQ.ImprimirTexto(0,3,2,3,0,5,"PASSPORT WHISKY ESCOCES 1L",0, 0)',
    'ETQ.ImprimirTexto(0,1,1,2,8,48,"Varejo",0, 0)',
    'ETQ.ImprimirTexto(0,5,1,2,11,48,"R$46,99",0, 0)',
    'ETQ.ImprimirBarras(0,0,4,3,8,5,"7891050000101",10, 1)',
    'ETQ.ImprimirTexto(0,1,2,2,21,5,"(CI: 1078)",0, 0)',
    "ETQ.Imprimir(1,600)",
]


def test_passport_sai_igual_ao_log_do_erp():
    # No G3 a descrição tem acento ("ESCOCÊS"); a tela manda sem.
    cmds = montar_comandos(1078, "PASSPORT WHISKY ESCOCÊS 1L", Decimal("46.990000"), "7891050000101", 1)
    assert cmds == PASSPORT_LOG


@pytest.mark.parametrize(
    "descricao, fonte",
    [
        ("PRIMOR MARGARINA 1KG", 2),  # 20, fonte 2 no log
        ("BETANIA CREME DE LEITE 200ML", 1),  # 28, fonte 1 no log
        ("GARNIER NUTRISSE CREME TINTURA PERMANENTE 71 LOURO ESPLÊNDIDO 1UND", 1),
    ],
)
def test_fonte_da_descricao_segue_o_tamanho(descricao, fonte):
    cmd = montar_comandos(1, descricao, Decimal(1), "7891050000101", 1)[11]
    assert cmd.startswith(f"ETQ.ImprimirTexto(0,3,{fonte},3,0,5,")


def test_aspas_da_descricao_nao_quebram_o_comando():
    cmd = montar_comandos(12561, 'TRAMONTINA TESOURA USO GERAL EXTRACORT 7" 1UND', Decimal("9.9"), "7891112027015", 1)[11]
    assert cmd.count('"') == 2 and "EXTRACORT 7' 1UND" in cmd


def test_quantidade_vai_nas_copias_e_preco_com_virgula():
    cmds = montar_comandos(1, "X", Decimal("7.2"), "7891050000101", 3)
    assert cmds[-1] == "ETQ.Imprimir(3,600)"
    assert '"R$7,20"' in cmds[13]


class FakeACBr:
    """Servidor TCP que responde como o ACBrMonitor e guarda os comandos recebidos."""

    def __init__(self, resposta=lambda cmd: "OK:"):
        self.resposta = resposta
        self.recebidos = []
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        conn, _ = self.srv.accept()
        with conn:
            conn.sendall(b"ACBrMonitorPLUS Ver. 1.4.0.511\r\nEsperando por comandos.\x03")
            buf = b""
            while True:
                data = conn.recv(4096)
                if not data:
                    return
                buf += data
                while b"\r\n.\r\n" in buf:
                    cmd, buf = buf.split(b"\r\n.\r\n", 1)
                    cmd = cmd.decode("cp1252")
                    self.recebidos.append(cmd)
                    conn.sendall(self.resposta(cmd).encode("cp1252") + b"\x03")


def test_cliente_manda_um_comando_por_vez_e_aceita_ok():
    srv = FakeACBr()
    ACBrClient("127.0.0.1", srv.port, timeout=5).enviar(PASSPORT_LOG)
    assert srv.recebidos == PASSPORT_LOG


def test_cliente_para_no_primeiro_erro_do_acbr():
    srv = FakeACBr(lambda cmd: "ERRO: Porta nao aberta" if cmd == "ETQ.Ativar" else "OK:")
    with pytest.raises(ACBrError, match="ETQ.Ativar => ERRO"):
        ACBrClient("127.0.0.1", srv.port, timeout=5).enviar(PASSPORT_LOG)
    assert srv.recebidos[-1] == "ETQ.Ativar"


class FakeRepo:
    def __init__(self, produto=None, erro=None):
        self.produto, self.erro = produto, erro

    def get_produto_etiqueta(self, gtin):
        if self.erro:
            raise self.erro
        return self.produto


class FakeClient:
    def __init__(self, erro=None):
        self.erro, self.enviados = erro, []

    def enviar(self, comandos):
        if self.erro:
            raise self.erro
        self.enviados.append(comandos)


def produto(**over):
    base = {"ID": 1078, "DESCRICAOPDV": "PASSPORT WHISKY ESCOCÊS 1L", "BALANCA": 0, "EXCLUIDO": 0, "PRECO": Decimal("46.99")}
    return {**base, **over}


def test_imprime_com_dados_do_g3():
    acbr = FakeClient()
    r = EtiquetaService(FakeRepo(produto()), acbr).imprimir("7891050000101", 1)
    assert r.status == "sucesso" and r.preco == "R$46,99" and r.id_produto == 1078
    assert acbr.enviados == [PASSPORT_LOG]


@pytest.mark.parametrize(
    "prod, gtin, qtd, motivo",
    [
        (None, "7891050000101", 1, "Nenhum produto"),
        (produto(BALANCA=1), "7891050000101", 1, "balança"),
        (produto(EXCLUIDO=1), "7891050000101", 1, "excluído"),
        (produto(PRECO=None), "7891050000101", 1, "sem preço"),
        (produto(PRECO=Decimal(0)), "7891050000101", 1, "sem preço"),
        (produto(), "", 1, "GTIN"),
        (produto(), "789105000010X", 1, "GTIN"),
        (produto(), "7891050000101", 0, "Quantidade"),
        (produto(), "7891050000101", 21, "Quantidade"),
        (produto(), "7891050000101", "2", "Quantidade"),
    ],
)
def test_rejeita_sem_mandar_nada_a_impressora(prod, gtin, qtd, motivo):
    acbr = FakeClient()
    r = EtiquetaService(FakeRepo(prod), acbr).imprimir(gtin, qtd)
    assert r.status == "rejeitado" and motivo in r.motivo
    assert acbr.enviados == []


def test_acbr_fora_do_ar_vira_erro():
    r = EtiquetaService(FakeRepo(produto()), FakeClient(ConnectionRefusedError("recusado"))).imprimir("7891050000101")
    assert r.status == "erro" and "ACBrMonitor" in r.motivo


def test_erro_de_banco_vira_erro():
    r = EtiquetaService(FakeRepo(erro=RuntimeError("caiu")), FakeClient()).imprimir("7891050000101")
    assert r.status == "erro" and "banco" in r.motivo


def test_previa_traz_preco_do_g3_sem_imprimir():
    acbr = FakeClient()
    r = EtiquetaService(FakeRepo(produto()), acbr).imprimir("7891050000101", 2, previa=True)
    assert r.status == "previa" and r.preco == "R$46,99" and r.qtd == 2
    assert acbr.enviados == []


def test_previa_ja_avisa_a_recusa():
    r = EtiquetaService(FakeRepo(produto(PRECO=None)), FakeClient()).imprimir("7891050000101", 1, previa=True)
    assert r.status == "rejeitado" and "sem preço" in r.motivo
