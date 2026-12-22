import os
from dotenv import load_dotenv

# Carrega variáveis do arquivo .env se existir
load_dotenv()

class Config:
    # Redis (Suporte para variáveis do Railway)
    REDIS_HOST = os.getenv("REDISHOST", os.getenv("REDIS_HOST", "localhost"))
    REDIS_PORT = int(os.getenv("REDISPORT", os.getenv("REDIS_PORT", 6379)))
    REDIS_DB = int(os.getenv("REDIS_DB", 0))
    REDIS_PASSWORD = os.getenv("REDISPASSWORD", os.getenv("REDIS_PASSWORD", None))

    # API Uniplus
    UNIPLUS_API_BASE_URL = os.getenv("UNIPLUS_API_BASE_URL", "https://localhost:8443")
    UNIPLUS_API_CLIENT_ID = os.getenv("UNIPLUS_API_CLIENT_ID", "uniplus")
    UNIPLUS_API_CLIENT_SECRET = os.getenv("UNIPLUS_API_CLIENT_SECRET", "l4gtr1ck2rspr3ngcl3ent")

    # DB (MariaDB - para uso futuro nos handlers de alteração direta)
    MARIADB_HOST = os.getenv("G3_HOST", "localhost")
    MARIADB_PORT = int(os.getenv("G3_PORT", 3306))
    MARIADB_USER = os.getenv("G3_USER", "root")
    MARIADB_PASSWORD = os.getenv("G3_PASSWORD", "")
    MARIADB_DB = os.getenv("G3_DB", "gtech-gestao")
    # Usuário gravado em produto.ID_USUARIO_EDICAO nas trocas de GTIN e em
    # preco_produto_tipo_pagamento.id_usuario_insercao na linha A VISTA (5 = EDIVALDO)
    G3_ID_USUARIO_EDICAO = int(os.getenv("G3_ID_USUARIO_EDICAO", 5))
    # Cria a linha A VISTA em preco_produto_tipo_pagamento quando ela falta (issue #15).
    # Desligado por padrão: ligar com G3_INSERIR_LINHA_A_VISTA=1 para o piloto.
    G3_INSERIR_LINHA_A_VISTA = os.getenv("G3_INSERIR_LINHA_A_VISTA", "") == "1"

    # ACBrMonitorPLUS que a tela de gôndola do ERP usa para imprimir etiqueta (issue #249)
    ACBR_ETQ_HOST = os.getenv("ACBR_ETQ_HOST", "127.0.0.1")
    ACBR_ETQ_PORT = int(os.getenv("ACBR_ETQ_PORT", 5758))

    # Webhook
    WEBHOOK_URL = os.getenv("WEBHOOK_URL", "https://n8n.supermercadopopular.org/webhook-test/e4eee32b-4e62-471b-858b-65cd58484143")

config = Config()
