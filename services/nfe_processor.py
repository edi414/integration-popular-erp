import pandas as pd
import time
from typing import Dict, Iterable
from psycopg2.extras import execute_values
from handlers.db_connection import DatabaseConnection
from handlers.log_handler import setup_logger
from handlers.nfe_parser import NFeParser


class NFeProcessorETL:
    def __init__(self, target_config: Dict):
        self.target_connection = DatabaseConnection(target_config)
        self.logger = setup_logger("nfe_processor_etl", log_file="logs/nfe_processor_etl.log")
        self.parser = NFeParser()

    def extract_unprocessed_xmls(self, limit: int = 100, ignorar: Iterable[str] = ()) -> pd.DataFrame:
        """
        Notas com XML ainda sem itens em precificacao ou sem cabeçalho em nfes_informations.

        O critério olha o resultado (itens gravados), não o flag `processed`: esse flag é
        sobrescrito pelo ETL de notas_fiscais a cada execução e não é confiável.
        `ignorar` são as chaves já tentadas nesta execução, para que notas que falham
        sempre não voltem no lote seguinte e prendam o run_etl em loop.
        """
        query = f"""
            SELECT nf.chave, nf.arquivo_xml
            FROM notas_fiscais nf
            WHERE nf.arquivo_xml IS NOT NULL
              AND (
                NOT EXISTS (SELECT 1 FROM precificacao p WHERE p.chave_nfe = nf.chave)
                OR NOT EXISTS (SELECT 1 FROM nfes_informations ni WHERE ni.chave_nfe = nf.chave)
              )
              AND NOT (nf.chave = ANY(%s::text[]))
            ORDER BY nf.data_emissao DESC NULLS LAST
            LIMIT {int(limit)}
        """
        try:
            return self.target_connection.get_data(query, (list(ignorar),))
        except Exception as e:
            self.logger.error(f"Erro ao extrair XMLs pendentes: {str(e)}")
            return pd.DataFrame()

    def _persist_note(self, chave: str, summary: Dict, items: list) -> None:
        """
        Cabeçalho, itens e flag da nota numa única transação: se qualquer passo falhar,
        nada é gravado e a nota continua pendente para a próxima execução.
        """
        self.target_connection.connect()
        conn = self.target_connection.connection
        try:
            with conn.cursor() as cur:
                cols = list(summary)
                update_cols = [c for c in cols if c != "chave_nfe"]
                cur.execute(
                    f"INSERT INTO public.nfes_informations ({', '.join(cols)}) "
                    f"VALUES ({', '.join(['%s'] * len(cols))}) "
                    f"ON CONFLICT (chave_nfe) DO UPDATE SET "
                    + ", ".join(f"{c} = EXCLUDED.{c}" for c in update_cols),
                    [summary[c] for c in cols],
                )
                cur.execute("DELETE FROM public.precificacao WHERE chave_nfe = %s", (chave,))
                if items:
                    records = pd.DataFrame(items).to_dict("records")
                    item_cols = list(records[0])
                    execute_values(
                        cur,
                        f"INSERT INTO public.precificacao ({', '.join(item_cols)}) VALUES %s",
                        [tuple(r[c] for c in item_cols) for r in records],
                    )
                cur.execute("UPDATE public.notas_fiscais SET processed = 'true' WHERE chave = %s", (chave,))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            self.target_connection.disconnect()

    def process_and_load(self, df_xmls: pd.DataFrame) -> int:
        """
        Processa cada XML e carrega nas tabelas de informações e precificação.
        Retorna a quantidade de notas processadas com sucesso.
        """
        if df_xmls.empty:
            return 0

        success_count = 0
        for _, row in df_xmls.iterrows():
            chave = row['chave']
            try:
                xml_binary = row['arquivo_xml']
                if not xml_binary:
                    continue
                xml_content = bytes(xml_binary).decode('utf-8')

                summary = self.parser.parse_summary(xml_content)
                items = self.parser.parse_items(xml_content)
                self._persist_note(chave, summary, items)

                success_count += 1
                self.logger.info(f"Sucesso: {chave} ({len(items)} itens)")
            except Exception as ex:
                self.logger.error(f"Erro ao processar {chave}: {str(ex)}")
                continue

        return success_count

    def run_etl(self) -> None:
        """
        Ponto de entrada do serviço.
        Processa em lotes até que não restem mais notas pendentes.
        """
        try:
            self.logger.info("Iniciando rotina de refinamento NFe Processor...")
            total_processed = 0
            batch_limit = 100
            tentadas = set()

            while True:
                df_xmls = self.extract_unprocessed_xmls(limit=batch_limit, ignorar=tentadas)
                if df_xmls.empty:
                    break

                self.logger.info(f"Processando lote de {len(df_xmls)} XMLs...")
                processed_in_batch = self.process_and_load(df_xmls)
                total_processed += processed_in_batch
                tentadas.update(df_xmls['chave'])

                self.logger.info(f"Lote finalizado. Total acumulado: {total_processed}")

                # Pequena pausa para aliviar o banco
                time.sleep(1)

                # Se o lote não veio cheio, significa que chegamos ao fim
                if len(df_xmls) < batch_limit:
                    break

            falhas = len(tentadas) - total_processed
            self.logger.info(f"Rotina NFe Processor finalizada. Total refinado: {total_processed}. Falhas: {falhas}")

        except Exception as e:
            self.logger.error(f"Falha na rotina NFe Processor: {str(e)}")
            raise
