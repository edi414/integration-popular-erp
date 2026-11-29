-- nfe_linkagem: EAN, número e código do fornecedor de cada item da nota.
--
-- Rodar no banco_mercado ANTES de subir o código que preenche estas colunas:
-- o ETL faz INSERT com a lista de colunas do DataFrame e falharia se elas não
-- existissem. Idempotente (IF NOT EXISTS) e sem reescrita de tabela (colunas
-- nullable sem default).
--
--   psql "$MERCADO_URL" -f migrations/20261129_nfe_linkagem_ean.sql

ALTER TABLE public.nfe_linkagem
    ADD COLUMN IF NOT EXISTS numero_item       integer,      -- nItem do XML (1..N na nota)
    ADD COLUMN IF NOT EXISTS cean_produto_ne   varchar(45),  -- cEAN do XML; NULL quando 'SEM GTIN'
    ADD COLUMN IF NOT EXISTS codigo_produto_ne varchar(60);  -- cProd: código do produto no fornecedor

-- Vínculo item da nota → produto por EAN exato.
CREATE INDEX IF NOT EXISTS nfe_linkagem_cean_produto_ne_idx
    ON public.nfe_linkagem (cean_produto_ne)
    WHERE cean_produto_ne IS NOT NULL;
