import redis
import json
import time
import logging
import requests
from traceback import format_exc

from app.worker.config import config
from app.worker.utils.logger import get_logger, log_event_to_file
from app.worker.utils import sinal_de_vida
from app.worker.handlers.price_update_handler import handle_price_update
from app.worker.handlers.gtin_update_handler import handle_gtin_update
from app.worker.handlers.etiqueta_handler import handle_imprimir_etiqueta

logger = get_logger()

QUEUE_NAME = "price_updates"
# Resposta da etiqueta para quem pediu (serviço produtos do dashboard), que espera
# com BLPOP em etiqueta_resultado:<id_pedido>. Sem id_pedido, só o webhook.
RESULTADO_ETIQUETA = "etiqueta_resultado:{}"
RESULTADO_TTL_SEGUNDOS = 600
# BRPOP com timeout=0 numa conexão que caiu em silêncio (rede da loja à noite)
# espera para sempre: em 23/12/2026 o worker ficou vivo e surdo das 21h às 9h,
# com uma troca de preço parada na fila. Agora o BRPOP volta a cada 30 s e a
# leitura do socket estoura em 45 s, o que derruba a conexão morta e cai no
# reconnect do laço.
BRPOP_TIMEOUT_SEGUNDOS = 30
SOCKET_TIMEOUT_SEGUNDOS = 45

class RedisConsumer:
    def __init__(self):
        self.redis_client = None

    def connect(self):
        """Conecta no Redis."""
        while True:
            sinal_de_vida.bater()  # sem rede ainda é vida: religar não resolve
            try:
                self.redis_client = redis.Redis(
                    host=config.REDIS_HOST,
                    port=config.REDIS_PORT,
                    db=config.REDIS_DB,
                    password=config.REDIS_PASSWORD,
                    decode_responses=True, # Facilita pegando string direto
                    socket_timeout=SOCKET_TIMEOUT_SEGUNDOS,
                    socket_connect_timeout=10,
                    socket_keepalive=True,
                    health_check_interval=60,
                )
                self.redis_client.ping()
                logger.info(f"Conectado ao Redis com sucesso (Host: {config.REDIS_HOST}:{config.REDIS_PORT}). Escutando fila: '{QUEUE_NAME}'.")
                break
            # TimeoutError não é subclasse de ConnectionError no redis-py: em
            # 23/12/2026 17:52 um timeout de conexão (rede da loja oscilou) matou
            # o worker, e a fila ficou parada até o dia seguinte.
            except (redis.exceptions.RedisError, OSError) as e:
                logger.error(f"Não foi possível conectar ao Redis. Retentando em 5 segundos... Erro: {str(e)}")
                time.sleep(5)

    def _notify_webhook(self, payload: dict):
        """Webhook de notificação após processamento."""
        try:
            logger.info(f"Enviando notificação para webhook: {config.WEBHOOK_URL}")
            response = requests.post(config.WEBHOOK_URL, json=payload, timeout=10)
            logger.info(f"Webhook enviado com sucesso. Status: {response.status_code}")
        except Exception as e:
            logger.error(f"Erro ao enviar webhook: {str(e)}")

    def _responder_etiqueta(self, event: dict, result: dict):
        id_pedido = event.get("id_pedido")
        if not id_pedido:
            return
        try:
            chave = RESULTADO_ETIQUETA.format(id_pedido)
            self.redis_client.lpush(chave, json.dumps(result, ensure_ascii=False))
            self.redis_client.expire(chave, RESULTADO_TTL_SEGUNDOS)
        except Exception as e:
            logger.error(f"Erro ao devolver o resultado da etiqueta {id_pedido}: {str(e)}")

    def start_consuming(self):
        """Bloqueia esperando eventos usando BRPOP."""
        if not self.redis_client:
            self.connect()

        logger.info("Worker pronto. Aguardando eventos de n8n...")

        while True:
            sinal_de_vida.bater()
            try:
                # O redis_client garante '0' como infinitivo p/ bloquear e esperar até chegar evento 
                # Retorna tupla: (nome_da_fila, msg) = brpop("price_updates", 0)
                result = self.redis_client.brpop(QUEUE_NAME, timeout=BRPOP_TIMEOUT_SEGUNDOS)
                
                if result:
                    _, data = result
                    
                    try:
                        event = json.loads(data)
                        
                        # Se o n8n ou o script mandarem uma string JSON dentro de outra string, tratamos aqui
                        if isinstance(event, str):
                            event = json.loads(event)
                            
                        logger.info("Evento recebido enfileirado no Redis. Iniciando rotina.")

                        # Simples roteador:
                        event_type = event.get("type")
                        
                        if event_type == "update_price":
                            handle_price_update(event)
                            self._notify_webhook(event)
                        elif event_type == "update_gtin":
                            result = handle_gtin_update(event)
                            self._notify_webhook({**event, **result})
                        elif event_type == "imprimir_etiqueta":
                            result = handle_imprimir_etiqueta(event)
                            self._responder_etiqueta(event, result)
                            self._notify_webhook({**event, **result})
                        else:
                            msg = f"Tipo de evento '{event_type}' desconhecido. Mensagem ignorada."
                            logger.warning(msg)
                            log_event_to_file(msg, level=logging.WARNING)

                    except json.JSONDecodeError:
                        msg = f"Falha ao desserializar JSON recebido do Redis: {data}"
                        logger.error(msg)
                        log_event_to_file(msg, level=logging.ERROR)
            
            except Exception as e:
                logger.error(f"Erro fatal no loop do RedisConsumer:\n{format_exc()}")
                log_event_to_file(f"Erro fatal tentando ler a fila. Reconectando ao Redis... \n{str(e)}", level=logging.ERROR)
                # Pausa antes da reconexão
                time.sleep(3)
                self.connect()
