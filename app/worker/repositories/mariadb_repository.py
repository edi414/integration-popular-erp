from decimal import ROUND_HALF_UP, Decimal

import mysql.connector
from app.worker.config import config
from app.worker.utils.logger import get_logger

logger = get_logger()


def markup_g3(preco: Decimal, custo: Decimal) -> Decimal | None:
    """Markup como a tela do G3 grava: (preço / custo − 1) × 100, 3 casas. None sem custo."""
    if custo <= 0:
        return None
    return ((preco / custo - 1) * 100).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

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
        finally:
            self._fim_da_leitura()

    def _fim_da_leitura(self):
        """Termina a transação que o SELECT abriu.

        Com autocommit desligado e o G3 em REPEATABLE READ, o primeiro SELECT abre
        uma transação e as leituras seguintes veem o banco como estava naquele
        instante, até um COMMIT ou ROLLBACK. Sem isto a conexão da etiqueta ficava
        com a foto da primeira leitura do dia: em 26/12/2026 a Coca-Cola foi para
        R$ 11,99 às 12:39 e a etiqueta das 12:41 saiu a R$ 9,99.
        """
        try:
            self.connection.rollback()
        except Exception as e:
            logger.warning(f"Falha ao encerrar a leitura no MariaDB: {e}")

    def update_price_surgical(self, id_produto: int, new_price: float,
                              inserir_linha_a_vista: bool | None = None, id_usuario: int | None = None):
        """
        Atualiza o preço de venda do produto no G3, com o mesmo SQL da tela do ERP.

        O preço fica em dois lugares: estoque_produto.VALOR_VENDA_PRINCIPAL e
        preco_produto_tipo_pagamento.preco (tipo 1, emitente 1, a linha "A VISTA").
        Sem a linha A VISTA o caixa diz "produto não encontrado" mesmo com preço no
        estoque (86 produtos ativos assim em 14/12/2026).

        A sequência copia o que a tela grava, capturado no tráfego do ERP para o
        banco em 14/12/2026 (Indaiá 354669 e Kit Boneca 354138):
          1. preco_produto_tipo_pagamento: UPDATE da linha A VISTA (preço, custo,
             markup, usuário e data de edição) ou, se ela falta, INSERT com
             usuário e data de inserção;
          2. CALL proc_atualizar_custo_e_preco_associado(id, 1, 1, custo, preço);
          3. UPDATE estoque_produto.VALOR_VENDA_PRINCIPAL;
          4. CALL proc_atualizar_custo_e_preco_associado(id, 1, NULL, custo, preço).
        O histórico (log_pptp) e a fila dos caixas (pendentes_de_sincronizacao,
        perfil 0) são gravados por trigger do banco: a tela não manda esses INSERTs
        e as linhas aparecem do mesmo jeito.

        O custo é o CUSTO_FINAL do estoque, igual ao da linha A VISTA em todos os
        22.555 produtos que têm as duas (14/12/2026). Markup = (preço / custo − 1)
        × 100 com 3 casas, como a tela (19,99 sobre 18,99 → 5,266).

        A tela não salva a linha sem custo. Por isso a linha só é criada com custo
        > 0 (25 dos 86 produtos sem a linha têm custo 0). No UPDATE, custo 0 não
        bloqueia, porque 1.906 produtos com a linha A VISTA têm custo 0 e o worker
        já atualizava o preço deles; nesse caso o markup fica como está.

        A linha nunca nasce do preço que já está no estoque: nesses produtos ele é
        igual ao custo (a nota grava assim). Só uma resposta de preço cria a linha.
        A criação fica atrás de G3_INSERIR_LINHA_A_VISTA; desligada, só o estoque é
        atualizado, como no PR #12.

        As linhas são contadas e travadas (FOR UPDATE) antes de gravar, porque o
        rowcount do MariaDB conta só linhas alteradas: preço igual ao atual dava 0 e
        caía em ROLLBACK como se fosse erro. O índice único `unique_preco`
        (id_produto, id_emitente, id_tipopagamento) impede a linha duplicada.
        """
        if inserir_linha_a_vista is None:
            inserir_linha_a_vista = config.G3_INSERIR_LINHA_A_VISTA
        if id_usuario is None:
            id_usuario = config.G3_ID_USUARIO_EDICAO

        if new_price is None or new_price <= 0:
            logger.warning(f"Preço inválido para ID {id_produto}: {new_price}. Nada gravado.")
            return False
        preco = Decimal(str(new_price))

        if not self.connection or not self.connection.is_connected():
            self.connect()

        if not self.connection:
            return False

        cursor = self.connection.cursor()
        try:
            cursor.execute("START TRANSACTION;")

            cursor.execute(
                """
                SELECT COUNT(*), MAX(CUSTO_FINAL) FROM estoque_produto
                WHERE id_produto = %s AND id_filial = 1 AND ATIVO = 1
                FOR UPDATE
                """,
                (id_produto,),
            )
            n_estoque, custo = cursor.fetchone()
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

            custo = Decimal(str(custo or 0))
            markup = markup_g3(preco, custo)

            if n_pptp == 0 and inserir_linha_a_vista and markup is None:
                self.connection.rollback()
                logger.warning(
                    f"ROLLBACK: ID {id_produto} sem linha A VISTA e com custo {custo} no estoque. "
                    "A tela do ERP não salva sem custo; precisa de alguém na Tabela de Preços."
                )
                return False

            if n_pptp == 1:
                cursor.execute(
                    f"""
                    UPDATE preco_produto_tipo_pagamento
                    SET preco = %s, CUSTO_FINAL = %s, ID_USUARIO_EDICAO = %s, DATA_EDICAO = CURDATE()
                        {", MARKUP = %s" if markup is not None else ""}
                    WHERE id_produto = %s AND id_tipopagamento = 1 AND id_emitente = 1
                    """,
                    (preco, custo, id_usuario) + ((markup,) if markup is not None else ()) + (id_produto,),
                )
                self._preco_associado(cursor, id_produto, 1, custo, preco)
            elif inserir_linha_a_vista:
                cursor.execute(
                    """
                    INSERT INTO preco_produto_tipo_pagamento
                        (id_produto, id_emitente, id_tipopagamento, preco, preco_atacado,
                         id_usuario_insercao, data_insercao, id_usuario_edicao, data_edicao,
                         MARKUP, MARGEM, CUSTO_FINAL, qtd_atacado, comissao)
                    VALUES (%s, 1, 1, %s, 0, %s, CURDATE(), NULL, NULL, %s, 0, %s, 0, 0)
                    """,
                    (id_produto, preco, id_usuario, markup, custo),
                )
                if cursor.rowcount != 1:
                    self.connection.rollback()
                    logger.warning(
                        f"ROLLBACK: INSERT da linha A VISTA do ID {id_produto} afetou {cursor.rowcount} linhas (esperado 1)."
                    )
                    return False
                self._preco_associado(cursor, id_produto, 1, custo, preco)

            cursor.execute(
                """
                UPDATE estoque_produto SET VALOR_VENDA_PRINCIPAL = %s
                WHERE id_produto = %s AND id_filial = 1 AND ATIVO = 1
                """,
                (preco, id_produto),
            )
            self._preco_associado(cursor, id_produto, None, custo, preco)

            self.connection.commit()
            if n_pptp == 1:
                logger.info(f"COMMIT: Preço atualizado para ID {id_produto} no MariaDB ({preco})")
            elif inserir_linha_a_vista:
                logger.info(
                    f"COMMIT: Preço atualizado para ID {id_produto} ({preco}) e linha A VISTA criada em "
                    "preco_produto_tipo_pagamento; o produto vai ao caixa na próxima sincronização."
                )
            else:
                logger.info(
                    f"COMMIT: Preço atualizado para ID {id_produto} só em estoque_produto ({preco}); "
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

    @staticmethod
    def _preco_associado(cursor, id_produto: int, id_tipopagamento, custo: Decimal, preco: Decimal):
        """Mesma chamada que a tela faz depois de gravar: repassa custo e preço aos produtos associados."""
        cursor.execute(
            "CALL proc_atualizar_custo_e_preco_associado(%s, 1, %s, %s, %s)",
            (id_produto, id_tipopagamento, custo, preco),
        )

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
            self._fim_da_leitura()

    def get_produto_etiqueta(self, gtin: str):
        """ID, DESCRICAOPDV, BALANCA, EXCLUIDO e o preço A VISTA (PRECO, ou None) do produto com esse GTIN."""
        self._ensure_connection()
        cursor = self.connection.cursor(dictionary=True)
        try:
            cursor.execute(
                """
                SELECT p.ID, p.DESCRICAOPDV, p.BALANCA, p.EXCLUIDO, pptp.preco AS PRECO
                FROM produto p
                LEFT JOIN preco_produto_tipo_pagamento pptp
                  ON pptp.id_produto = p.ID AND pptp.id_tipopagamento = 1 AND pptp.id_emitente = 1
                WHERE p.GTIN = %s
                """,
                (gtin,),
            )
            return cursor.fetchone()
        finally:
            cursor.close()
            self._fim_da_leitura()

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
            self._fim_da_leitura()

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
