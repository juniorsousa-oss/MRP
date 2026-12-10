-- Persistência separada para resíduos de Produtos por Projeto.
-- NULL: sem classificação; -1: resíduo integral já existente; >0: abate parcial.
-- Aplicar antes de publicar o app que consulta residuo_quantidade.
alter table public.mrp_project_product_treatments
  add column residuo_quantidade numeric;

alter table public.mrp_project_product_treatments
  add constraint mrp_prod_residuo_quantidade_check
  check (residuo_quantidade is null or residuo_quantidade = -1
    or (residuo_quantidade > 0 and residuo_quantidade < 'Infinity'::numeric));

-- Conserva apenas a condição exata que já zerava o produto na regra antiga.
-- Nenhuma observação é apagada, e textos de relatórios não são reinterpretados.
update public.mrp_project_product_treatments
   set residuo_quantidade = -1
 where upper(translate(btrim(obs), 'íÍ', 'iI')) = 'RESIDUO';

comment on column public.mrp_project_product_treatments.residuo_quantidade
  is 'NULL sem classificação, -1 legado integral, número positivo quantidade a abater.';


notify pgrst, 'reload schema';
