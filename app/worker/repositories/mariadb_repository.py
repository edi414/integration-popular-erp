import mysql.connector
from app.worker.config import config
from app.worker.utils.logger import get_logger

logger = get_logger()

class MariaDBRepository:
    """
    Handler para conexão e manipulação direta com MariaDB (G3Tech).
    Utiliza as transações cirúrgicas solicitadas pelo usuário.
    """
    def __init__(self):
        self.config = {
            'host': config.MARIADB_HOST,
            'port': config.MARIADB_PORT,
            'user': config.MARIADB_USER,
            'password': config.MARIADB_PASSWORD,
            'database': config.MARIADB_DB,
            'autocommit': False  # Importante para controle manual de transação
        }
        self.connection = None

    def connect(self):
        try:
            self.connection = mysql.connector.connect(**self.config)
            logger.info(f"Conectado ao MariaDB {config.MARIADB_HOST} com sucesso.")
        except Exception as e:
            logger.error(f"Erro ao conectar no MariaDB: {str(e)}")
            self.connection = None

    def get_id_produto_by_gtin(self, ean: str):
        """Busca o ID interno na tabela produto usando o GTIN."""
        if not self.connection or not self.connection.is_connected():
            self.connect()
        
        if not self.connection:
            return None

        try:
            cursor = self.connection.cursor()
            query = "SELECT ID FROM produto WHERE gtin = %s AND EXCLUIDO = 0 LIMIT 1"
            cursor.execute(query, (ean,))
            result = cursor.fetchone()
            cursor.close()
            return result[0] if result else None
        except Exception as e:
            logger.error(f"Erro ao buscar ID do produto EAN {ean}: {str(e)}")
            return None

    def update_price_surgical(self, id_produto: int, new_price: float,
                              inserir_linha_a_vista: bool | None = None, id_usuario: int | None = None):
        """
        Atualiza o preço de venda do produto no G3.

        O preço fica em dois lugares: estoque_produto.VALOR_VENDA_PRINCIPAL e
        preco_produto_tipo_pagamento.preco (tipo 1, emitente 1, a linha "A VISTA").
        Há produtos sem a linha A VISTA (87 ativos em 14/12/2026), e sem ela o
        caixa diz "produto não encontrado" mesmo com preço no estoque.

        Quando a linha falta e `inserir_linha_a_vista` está ligado
        (G3_INSERIR_LINHA_A_VISTA), ela é criada como a tela Tabela de Preços
        cria (vinho 352302, 08/12/2026): preço da pessoa, CUSTO_FINAL copiado do
        estoque e o resto no default da tabela. A tela só faz esse INSERT; os 94
        produtos sem a linha em 14/12 já estavam todos em
        pendentes_de_sincronizacao, e o produto vai ao caixa na próxima
        sincronização. Desligado, só o estoque é atualizado, como no PR #12.

        A linha nunca nasce do preço que já está no estoque: nesses
        produtos ele é igual ao custo (a nota grava assim), e criar a linha com
        ele poria o produto à venda pelo custo.

        As linhas são contadas e travadas (FOR UPDATE) antes de gravar, porque o
        rowcount do MariaDB conta só linhas alteradas: preço igual ao atual dava
        0 e caía em ROLLBACK como se fosse erro. O índice único `unique_preco`
        (id_produto, id_emitente, id_tipopagamento) impede a linha duplicada.
        """
        if inserir_linha_a_vista is None:
            inserir_linha_a_vista = config.G3_INSERIR_LINHA_A_VISTA
        if id_usuario is None:
            id_usuario = config.G3_ID_USUARIO_EDICAO

        if new_price is None or new_price <= 0:
            logger.warning(f"Preço inválido para ID {id_produto}: {new_price}. Nada gravado.")
            return False

        if not self.connection or not self.connection.is_connected():
            self.connect()

        if not self.connection:
            return False

        cursor = self.connection.cursor()
        try:
            cursor.execute("START TRANSACTION;")

            cursor.execute(
                """
                SELECT COUNT(*) FROM estoque_produto
                WHERE id_produto = %s AND id_filial = 1 AND ATIVO = 1
                FOR UPDATE
                """,
                (id_produto,),
            )
            n_estoque = cursor.fetchone()[0]
            cursor.execute(
                """
                SELECT COUNT(*) FROM preco_produto_tipo_pagamento
                WHERE id_produto = %s AND id_tipopagamento = 1 AND id_emitente = 1
                FOR UPDATE
                """,
                (id_produto,),
            )
            n_pptp = cursor.fetchone()[0]

            if n_estoque != 1 or n_pptp > 1:
                self.connection.rollback()
                logger.warning(
                    f"ROLLBACK: ID {id_produto} tem {n_estoque} linha(s) ativas em estoque_produto (esperado 1) "
                    f"e {n_pptp} em preco_produto_tipo_pagamento (esperado 0 ou 1)."
                )
                return False

            cursor.execute(
                """
                UPDATE estoque_produto SET VALOR_VENDA_PRINCIPAL = %s
                WHERE id_produto = %s AND id_filial = 1 AND ATIVO = 1
                """,
                (new_price, id_produto),
            )
            if n_pptp == 1:
                cursor.execute(
                    """
                    UPDATE preco_produto_tipo_pagamento SET preco = %s
                    WHERE id_produto = %s AND id_tipopagamento = 1 AND id_emitente = 1
                    """,
                    (new_price, id_produto),
                )
            elif inserir_linha_a_vista:
                cursor.execute(
                    """
                    INSERT INTO preco_produto_tipo_pagamento
                        (id_produto, id_emitente, id_tipopagamento, preco, CUSTO_FINAL,
                         id_usuario_insercao, data_insercao)
                    SELECT id_produto, 1, 1, %s, CUSTO_FINAL, %s, CURDATE()
                    FROM estoque_produto
                    WHERE id_produto = %s AND id_filial = 1 AND ATIVO = 1
                    """,
                    (new_price, id_usuario, id_produto),
                )
                if cursor.rowcount != 1:
                    self.connection.rollback()
                    logger.warning(
                        f"ROLLBACK: INSERT da linha A VISTA do ID {id_produto} afetou {cursor.rowcount} linhas (esperado 1)."
                    )
                    return False

            self.connection.commit()
            if n_pptp == 1:
                logger.info(f"COMMIT: Preço atualizado para ID {id_produto} no MariaDB ({new_price})")
            elif inserir_linha_a_vista:
                logger.info(
                    f"COMMIT: Preço atualizado para ID {id_produto} ({new_price}) e linha A VISTA criada em "
                    "preco_produto_tipo_pagamento; o produto vai ao caixa na próxima sincronização."
                )
            else:
                logger.info(
                    f"COMMIT: Preço atualizado para ID {id_produto} só em estoque_produto ({new_price}); "
                    "sem linha A VISTA em preco_produto_tipo_pagamento, o caixa segue sem vender "
                    "(G3_INSERIR_LINHA_A_VISTA desligado)."
                )
            return True

        except Exception as e:
            self.connection.rollback()
            logger.error(f"Erro fatal no update cirúrgico ID {id_produto}: {str(e)}")
            return False
        finally:
            cursor.close()

    def _ensure_connection(self):
        """Garante conexão aberta; levanta erro se não conseguir (usado pelos métodos de GTIN)."""
        if not self.connection or not self.connection.is_connected():
            self.connect()
        if not self.connection:
            raise ConnectionError("Sem conexão com o MariaDB do G3")

    def get_produto_by_gtin(self, gtin: str):
        """Retorna ID, GTIN, EAN, BALANCA e EXCLUIDO do produto com esse GTIN, ou None."""
        self._ensure_connection()
        cursor = self.connection.cursor(dictionary=True)
        try:
            cursor.execute(
                "SELECT ID, GTIN, EAN, BALANCA, EXCLUIDO FROM produto WHERE GTIN = %s",
                (gtin,),
            )
            return cursor.fetchone()
        finally:
            cursor.close()

    def find_produtos_com_codigo(self, codigo: str, exceto_id: int):
        """Outros produtos que já usam o código em GTIN, EAN ou GTIN_2."""
        self._ensure_connection()
        cursor = self.connection.cursor(dictionary=True)
        try:
            cursor.execute(
                """
                SELECT ID, GTIN, EAN, GTIN_2 FROM produto
                WHERE ID <> %s AND (GTIN = %s OR EAN = %s OR GTIN_2 = %s)
                """,
                (exceto_id, codigo, codigo, codigo),
            )
            return cursor.fetchall()
        finally:
            cursor.close()

    def update_gtin_surgical(self, id_produto: int, gtin_atual: str, gtin_novo: str, id_usuario_edicao: int) -> bool:
        """
        Troca GTIN e EAN do produto (docs/g3_troca_gtin.md).
        `GTIN = gtin_atual` na cláusula WHERE é trava otimista contra edição concorrente.
        COMMIT apenas se exatamente 1 linha for afetada.
        """
        self._ensure_connection()
        cursor = self.connection.cursor()
        try:
            cursor.execute("START TRANSACTION;")
            cursor.execute(
                """
                UPDATE produto
                SET GTIN = %s,
                    EAN = %s,
                    DATA_EDICAO = NOW(),
                    ID_USUARIO_EDICAO = %s
                WHERE ID = %s
                  AND GTIN = %s
                  AND BALANCA = 0
                """,
                (gtin_novo, gtin_novo, id_usuario_edicao, id_produto, gtin_atual),
            )
            if cursor.rowcount == 1:
                self.connection.commit()
                logger.info(f"COMMIT: GTIN do produto ID {id_produto} trocado {gtin_atual} -> {gtin_novo}")
                return True
            self.connection.rollback()
            logger.warning(f"ROLLBACK: troca de GTIN ID {id_produto} afetou {cursor.rowcount} linhas (esperado 1).")
            return False
        except Exception:
            self.connection.rollback()
            raise
        finally:
            cursor.close()

    def close(self):
        if self.connection and self.connection.is_connected():
            self.connection.close()
            logger.info("Conexão com MariaDB fechada.")
