"""
Etiqueta de gôndola pelo worker, repetindo o que a tela do ERP manda ao ACBrMonitor.

A sequência foi copiada do LOG.TXT do ACBrMonitorPLUS (porta 5758) com as
etiquetas que a tela imprimiu em 21 e 22/12/2026, e uma etiqueta de teste
mandada por fora da tela saiu na Elgin L42 PRO (issue edi414/dashboard_mercado#249).
"""

import logging
import socket
import unicodedata
from dataclasses import asdict, dataclass
from decimal import Decimal

from app.worker.config import config
from app.worker.repositories.mariadb_repository import MariaDBRepository
from app.worker.utils.logger import get_logger, log_event_to_file

logger = get_logger()

QTD_MAXIMA = 20
# Na tela, "PASSPORT WHISKY ESCOCES 1L" (26) sai em fonte 2 e
# "BETANIA CREME DE LEITE 200ML" (28) em fonte 1. Ninguém com 27 no log.
DESCRICAO_CURTA = 26

# Configuração que a tela manda antes de cada lote. A configuração ETQ do ACBr
# é global, então ela vai inteira a cada impressão, como o ERP faz.
CONFIGURACAO = [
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
]


@dataclass
class EtiquetaResult:
    status: str  # "sucesso" | "previa" | "rejeitado" | "erro"
    motivo: str
    id_produto: int | None = None
    descricao: str | None = None
    preco: str | None = None
    qtd: int | None = None

    @property
    def success(self) -> bool:
        return self.status == "sucesso"

    def to_dict(self) -> dict:
        return asdict(self)


def texto_etiqueta(texto: str) -> str:
    """Sem acento e sem aspas duplas, como a tela manda ("ESCOCÊS" sai "ESCOCES")."""
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    return " ".join(sem_acento.replace('"', "'").split()).upper()


def formatar_preco(preco: Decimal) -> str:
    return "R$" + f"{preco.quantize(Decimal('0.01')):.2f}".replace(".", ",")


def montar_comandos(id_produto: int, descricao: str, preco: Decimal, gtin: str, qtd: int) -> list[str]:
    descricao = texto_etiqueta(descricao)
    fonte = 2 if len(descricao) <= DESCRICAO_CURTA else 1
    return CONFIGURACAO + [
        f'ETQ.ImprimirTexto(0,3,{fonte},3,0,5,"{descricao}",0, 0)',
        'ETQ.ImprimirTexto(0,1,1,2,8,48,"Varejo",0, 0)',
        f'ETQ.ImprimirTexto(0,5,1,2,11,48,"{formatar_preco(preco)}",0, 0)',
        f'ETQ.ImprimirBarras(0,0,4,3,8,5,"{gtin}",10, 1)',
        f'ETQ.ImprimirTexto(0,1,2,2,21,5,"(CI: {id_produto})",0, 0)',
        f"ETQ.Imprimir({qtd},600)",
    ]


class ACBrError(Exception):
    pass


class ACBrClient:
    """Cliente TCP do ACBrMonitor: comando terminado em CRLF.CRLF, resposta terminada em chr(3)."""

    def __init__(self, host: str | None = None, port: int | None = None, timeout: float = 15):
        self.host = host or config.ACBR_ETQ_HOST
        self.port = port or config.ACBR_ETQ_PORT
        self.timeout = timeout

    def enviar(self, comandos: list[str]) -> None:
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as sock:
            self._ler(sock)  # banner "Esperando por comandos."
            for cmd in comandos:
                sock.sendall((cmd + "\r\n.\r\n").encode("cp1252"))
                resposta = self._ler(sock)
                if not resposta.startswith("OK"):
                    raise ACBrError(f"{cmd} => {resposta}")

    @staticmethod
    def _ler(sock) -> str:
        buf = bytearray()
        while True:
            b = sock.recv(1)
            if not b:
                raise ACBrError("ACBrMonitor fechou a conexão")
            if b == b"\x03":
                return buf.decode("cp1252", "replace").strip()
            buf += b


class EtiquetaService:
    def __init__(self, db=None, acbr=None):
        self.db = db or MariaDBRepository()
        self.acbr = acbr or ACBrClient()

    def imprimir(self, gtin, qtd=1, previa=False) -> EtiquetaResult:
        """previa=True faz as mesmas leituras e checagens, sem mandar nada à impressora:
        é o que o agente mostra na confirmação (descrição e preço do G3 na hora)."""
        result = self._imprimir(gtin, qtd, previa)
        msg = f"Etiqueta {gtin} x{qtd}{' (prévia)' if previa else ''}: {result.status.upper()} ({result.motivo})"
        level = logging.INFO if result.success else logging.WARNING if result.status == "rejeitado" else logging.ERROR
        logger.log(level, msg)
        log_event_to_file(msg, level=level)
        return result

    def _imprimir(self, gtin, qtd, previa=False) -> EtiquetaResult:
        if not isinstance(gtin, str) or not gtin.strip().isdigit():
            return EtiquetaResult("rejeitado", "GTIN ausente ou inválido")
        if not isinstance(qtd, int) or isinstance(qtd, bool) or not 1 <= qtd <= QTD_MAXIMA:
            return EtiquetaResult("rejeitado", f"Quantidade deve ser de 1 a {QTD_MAXIMA}")
        gtin = gtin.strip()

        try:
            p = self.db.get_produto_etiqueta(gtin)
        except Exception as e:
            logger.exception("Erro ao ler o produto da etiqueta")
            return EtiquetaResult("erro", f"Erro de banco: {e}")
        if not p:
            return EtiquetaResult("rejeitado", f"Nenhum produto com GTIN {gtin}")

        base = {"id_produto": p["ID"], "descricao": p["DESCRICAOPDV"], "qtd": qtd}
        if p["EXCLUIDO"]:
            return EtiquetaResult("rejeitado", "Produto excluído", **base)
        if p["BALANCA"]:
            return EtiquetaResult("rejeitado", "Produto de balança: modelo de etiqueta ainda não capturado", **base)
        preco = p["PRECO"]
        if preco is None or Decimal(preco) <= 0:
            return EtiquetaResult("rejeitado", "Produto sem preço à vista", **base)
        preco = Decimal(preco)
        base["preco"] = formatar_preco(preco)
        if previa:
            return EtiquetaResult("previa", "Pronta para imprimir", **base)

        try:
            self.acbr.enviar(montar_comandos(p["ID"], p["DESCRICAOPDV"], preco, gtin, qtd))
        except (OSError, ACBrError) as e:
            return EtiquetaResult("erro", f"ACBrMonitor: {e}", **base)
        return EtiquetaResult("sucesso", "Etiqueta enviada à impressora", **base)
