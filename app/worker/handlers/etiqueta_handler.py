import json

from app.worker.services.etiqueta_service import EtiquetaService
from app.worker.utils.logger import get_logger

logger = get_logger()

etiqueta_service = EtiquetaService()


def handle_imprimir_etiqueta(event_data: dict) -> dict:
    """
    Evento 'imprimir_etiqueta' da fila.
    Payload: { "type": "imprimir_etiqueta", "gtin": "...", "qtd": 1 }
    Retorna o resultado (status, motivo, id_produto, descricao, preco, qtd) para o webhook.
    """
    logger.info(f"Impressão de etiqueta recebida na fila! Payload: {json.dumps(event_data)}")
    return etiqueta_service.imprimir(event_data.get("gtin"), event_data.get("qtd", 1)).to_dict()
