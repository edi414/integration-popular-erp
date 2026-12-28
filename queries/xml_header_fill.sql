-- Preenche o cabeçalho da nota a partir do XML quando o monitor do G3 o trouxe vazio.
-- Desde mar/2026, ~65-70% das notas chegam do dfe_server_log_monitor_notas sem dhEmi,
-- xNome e vNF, mas o procNFe já está em arquivo_xml. Só preenche campo vazio: valor que
-- já existe não é tocado.
WITH x AS (
    SELECT chave,
           convert_from(arquivo_xml, 'UTF8')::xml AS d,
           ARRAY[ARRAY['n', 'http://www.portalfiscal.inf.br/nfe']] AS ns
    FROM public.notas_fiscais
    WHERE arquivo_xml IS NOT NULL
      AND (data_emissao IS NULL OR COALESCE(valor, 0) = 0 OR COALESCE(fornecedor, '') = ''
           OR COALESCE(cpnj_cpf, '') = '' OR COALESCE(codigo, '') = '')
), h AS (
    SELECT chave,
           ((xpath('//n:ide/n:dhEmi/text()', d, ns))[1]::text)::timestamptz AT TIME ZONE 'America/Recife' AS data_emissao,
           (xpath('//n:ide/n:nNF/text()', d, ns))[1]::text AS codigo,
           (xpath('//n:emit/n:xNome/text()', d, ns))[1]::text AS fornecedor,
           COALESCE((xpath('//n:emit/n:CNPJ/text()', d, ns))[1]::text,
                    (xpath('//n:emit/n:CPF/text()', d, ns))[1]::text) AS cpnj_cpf,
           ((xpath('//n:total/n:ICMSTot/n:vNF/text()', d, ns))[1]::text)::numeric AS valor,
           (xpath('//n:ide/n:natOp/text()', d, ns))[1]::text AS natureza_operacao
    FROM x
)
UPDATE public.notas_fiscais n SET
    data_emissao      = COALESCE(n.data_emissao, h.data_emissao),
    codigo            = COALESCE(NULLIF(n.codigo, ''), h.codigo),
    fornecedor        = COALESCE(NULLIF(n.fornecedor, ''), h.fornecedor),
    cpnj_cpf          = COALESCE(NULLIF(n.cpnj_cpf, ''), h.cpnj_cpf),
    valor             = COALESCE(NULLIF(n.valor, 0), h.valor),
    natureza_operacao = COALESCE(NULLIF(n.natureza_operacao, ''), h.natureza_operacao)
FROM h
WHERE n.chave = h.chave;
