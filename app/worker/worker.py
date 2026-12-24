import os
import time
import sentry_sdk
from dotenv import load_dotenv
from app.worker.redis_consumer import RedisConsumer
from app.worker.utils.logger import get_logger

load_dotenv()
sentry_sdk.init(
    dsn=os.getenv("SENTRY_DSN"),
    send_default_pii=True,
)

logger = get_logger()

def main():
    logger.info("Inicializando sistemas do Worker Local Uniplus...")
    
    # Instancia o consumidor e inicia o loop. Qualquer exceção que escape do
    # loop recomeça aqui: o agendador do Windows não religa o processo quando
    # ele sai com erro, e a fila parava até o gatilho diário.
    while True:
        try:
            RedisConsumer().start_consuming()
        except KeyboardInterrupt:
            raise
        except Exception:
            logger.exception("Worker caiu; recomeçando em 10 segundos.")
            time.sleep(10)

if __name__ == "__main__":
    main()
