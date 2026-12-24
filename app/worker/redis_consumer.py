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
# Fila confiável (24/12/2026): o evento fica em PROCESSANDO até ser aplicado.
PROCESSANDO = "price_updates:processando"
TENTATIVAS = "price_updates:tentativas"
FALHAS = "price_updates:falhas"
MAX_TENTATIVAS = 3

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
                self.recuperar_em_processamento()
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

    def recuperar_em_processamento(self) -> int:
        """Devolve à fila o que ficou em PROCESSANDO: o worker morreu, foi morto
        pelo supervisor ou a conexão caiu entre o Redis entregar o evento e o
        worker receber. Roda a cada conexão (há um worker só).

        - Etiqueta recuperada é descartada: quem pediu esperou no máximo 30 s
          e já respondeu "não respondeu"; imprimir agora seria etiqueta repetida.
        - Evento que já voltou MAX_TENTATIVAS vezes vai para FALHAS, para um
          evento que derruba o worker não travar a fila para sempre.
        Trocar preço ou código de novo dá o mesmo resultado."""
        devolvidos = 0
        while True:
            data = self.redis_client.lmove(PROCESSANDO, QUEUE_NAME, "LEFT", "RIGHT")
            if data is None:
                return devolvidos
            try:
                tipo = json.loads(data).get("type")
            except (ValueError, AttributeError):
                tipo = None
            if tipo == "imprimir_etiqueta":
                self.redis_client.lrem(QUEUE_NAME, -1, data)
                logger.warning(f"Etiqueta recuperada descartada (pedido antigo): {data}")
                continue
            tentativas = self.redis_client.hincrby(TENTATIVAS, data, 1)
            if tentativas > MAX_TENTATIVAS:
                self.redis_client.lrem(QUEUE_NAME, -1, data)
                self.redis_client.lpush(FALHAS, data)
                self.redis_client.hdel(TENTATIVAS, data)
                logger.error(f"Evento voltou {MAX_TENTATIVAS} vezes e foi para {FALHAS}: {data}")
                log_event_to_file(f"Evento movido para {FALHAS}: {data}", level=logging.ERROR)
                continue
            devolvidos += 1
            logger.warning(f"Evento recuperado de {PROCESSANDO} (tentativa {tentativas}): {data}")

    def _processar(self, data: str) -> None:
        """Aplica um evento. Erro do handler é registrado e o evento sai da fila
        (não volta): só morte/travamento do worker deixa evento em PROCESSANDO."""
        try:
            event = json.loads(data)
            # Se o n8n ou o script mandarem uma string JSON dentro de outra string, tratamos aqui
            if isinstance(event, str):
                event = json.loads(event)
        except json.JSONDecodeError:
            msg = f"Falha ao desserializar JSON recebido do Redis: {data}"
            logger.error(msg)
            log_event_to_file(msg, level=logging.ERROR)
            return

        logger.info("Evento recebido enfileirado no Redis. Iniciando rotina.")
        event_type = event.get("type") if isinstance(event, dict) else None
        try:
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
        except Exception:
            msg = f"Erro ao processar evento {data}:\n{format_exc()}"
            logger.error(msg)
            log_event_to_file(msg, level=logging.ERROR)

    def start_consuming(self):
        """Fila confiável: BLMOVE leva o evento para PROCESSANDO, e ele só sai
        de lá depois de aplicado. Se o worker morrer ou travar no meio, a
        próxima conexão devolve o evento à fila (recuperar_em_processamento)."""
        if not self.redis_client:
            self.connect()

        logger.info("Worker pronto. Aguardando eventos de n8n...")

        while True:
            sinal_de_vida.bater()
            try:
                # Mesma ordem do BRPOP de antes: os produtores fazem LPUSH, o
                # worker tira da direita (o mais antigo primeiro).
                data = self.redis_client.blmove(
                    QUEUE_NAME, PROCESSANDO, BRPOP_TIMEOUT_SEGUNDOS, "RIGHT", "LEFT"
                )
                if data is not None:
                    self._processar(data)
                    self.redis_client.lrem(PROCESSANDO, 1, data)
                    self.redis_client.hdel(TENTATIVAS, data)
            except Exception as e:
                logger.error(f"Erro fatal no loop do RedisConsumer:\n{format_exc()}")
                log_event_to_file(f"Erro fatal tentando ler a fila. Reconectando ao Redis... \n{str(e)}", level=logging.ERROR)
                # Pausa antes da reconexão
                time.sleep(3)
                self.connect()
