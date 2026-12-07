-- precificacao: chave única por item da nota (issue #5).
--
-- A chave antiga (descricao, valor_total, chave_nfe) rejeita notas com dois itens
-- iguais, o que é legítimo numa NF-e. A nova chave usa o nItem do XML.
--
-- Rodar no banco_mercado ANTES de subir o código: o ETL passa a inserir a coluna
-- numero_item. Idempotente. Linhas antigas ficam com numero_item NULL, que a
-- chave única aceita. No dry run (150 mil linhas) levou 0,44 s.
--
--   psql "$MERCADO_URL" -f migrations/20261201_precificacao_numero_item.sql

BEGIN;

SET LOCAL lock_timeout = '5s';

ALTER TABLE public.precificacao
    ADD COLUMN IF NOT EXISTS numero_item integer;  -- nItem do XML (1..N na nota)

ALTER TABLE public.precificacao
    DROP CONSTRAINT IF EXISTS unique_descricao_valor_nfe;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'precificacao_chave_nfe_numero_item_key') THEN
        ALTER TABLE public.precificacao
            ADD CONSTRAINT precificacao_chave_nfe_numero_item_key UNIQUE (chave_nfe, numero_item);
    END IF;
END $$;

COMMIT;
