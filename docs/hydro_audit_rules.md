# Regras Hidrológicas, Jurídicas & Fundiárias (`docs/hydro_audit_rules.md`)

> Parâmetros mutáveis residem exclusivamente em `configs/project_config.yaml`.

## 1. Ingestão Local Prioritária (`EPSG:31983`)
- **Ottobacias BHO Nível 6**: `geoft_bho_ach_otto_nivel_06.gpkg` (`wts_cd_pfafstetterbasin -> cobacia`, `wts_gm_area -> area_km2`). Âncora `Point(-44.636, -13.343)` (WGS84) extrai prefixo de **3 dígitos (`764`)** -> `531` sub-bacias (`34.712,7 km²`) + `cobacia_n4 = cobacia[:4]`.
- **Hidrografia Perene IBGE (BC250)**: `data/raw/external/hidrografia_bho_764.gpkg` (`EPSG:31983`, `2.322` trechos de drenagem recortados na BHO `764`), utilizada na cartografia executiva com hierarquia por atributo `nome` (`"nome" ILIKE 'Rio %'` para rios principais vs. drenagem secundária/córregos).
- **Pivôs ANA 2022**: `ANA_PivosCentrais_2022_BR_env.shp` recortado em `ottobacias + 2 km`, preservando `Hectares`, `MUNIC_NOME`, `din_classF`, deduplicado via `STRtree` (`overlap > 0.25`, sem `unary_union`).
- **Outorgas (Domínio Duplo, `ottobacias + 3 km`)**:
  - Subterrânea (`outorgas_estaduais_subterraneas.shp`): `flow_m3_h = int_qt_vaz`, `vigente = (out_dt_out >= 2025-08-01) | isna`.
  - Superficial (`outorgas_superficiais_ana.gpkg`): `flow_m3_h = int_qt_vazaomedia`, `vigente = (outorga_valida == 1)`.
  - **Filtro de Deferimento**: mantém apenas `tsp_ds in ["Outorgado", "Uso Insignificante"]` (descarta `Indeferido` / `Inválido`). Deduplicação a `1 m + tipo_captacao` priorizando `vigente = True`.
  - Layers geradas: `outorgas`, `outorgas_irrigacao` (vigentes: `652` / `355.348,1 m³/h`), `outorgas_irrigacao_vencidas` (`159`).

## 2. Pós-Filtro Zonal ESA WorldCover 10m (v200, 2021)
- Download HTTP streaming local em `data/interim/worldcover/` (tiles 3°×3° da bacia `764`, sem `/vsicurl/`).
- **Veto 1 (Absoluto)**: descarta se `80 (Água) + 90 (Wetlands) + 50 (Urbano) > 25%`.
- **Veto 2 (Dolinas/Cerrado Seco)**: se `iou_ana_max < 0.10` e `40 (Cropland) < 15%`: descarta se `(INATIVO_POUSIO e conf < 0.86)` ou `(ndvi_mean < 0.22 e 10+20+30 > 70%)`; marca `conversao_nativa_pos2021 = True` se `ATIVO_IRRIGANDO`, `conf >= 0.75` e `area_ha >= 15.0`.

## 3. Enriquecimento SICAR / CEFIR-BA (`enrich_with_sicar`)
- Schema `AREA_IMOVEL`: `cod_imovel`, `municipio`, `ind_status` (`AT`/`PE` regulares; `SU`/`CA` alerta), `num_area`.
- Interseção de `geometry.buffer(100)` contra outorgas vigentes e vencidas (tolerância de margem de rio).
- **Anti-Gleba-Mãe & Invariante `1:1`**: escolhe matrícula operacional (`num_area >= area_ha * 0.7`) de menor `num_area`; só herda `car_tem_outorga_vigente` de sobrepostos se `num_area <= 80.000 ha` (salvo se único). Obrigatório `assert len(out) == len(in)`.

## 4. Demanda `NDVI -> Kc`, Classificação (6 Níveis) & LGPD
- **Demanda (apenas `ATIVO_IRRIGANDO`)**: lâmina líquida linear `2.5 mm/dia` (`ndvi = 0.32`) a `5.8 mm/dia` (`ndvi >= 0.72`), dividida por eficiência `0.85`, em `20 h/dia` (`INATIVO_POUSIO = 0`).
- **6 Níveis**: `REGULAR_DIRETO` (`<=500m`), `REGULAR_ADUCAO_MESMO_CAR` (`>2km` com outorga vigente no CAR), `POSSIVEL_ADUCAO_CURTA` (`0.5–2km`), `POSSIVEL_ADUCAO_LONGA` (`2–5km`), `OUTORGA_VENCIDA_PROXIMA` (`<=3km` de vencida), `FORTE_INDICIO_SEM_OUTORGA` (`>5km` e sem outorga no CAR).
- **LGPD**: mascarar hashes (`BA-2909307-11E1****CE92`) em saídas públicas e citar hipótese residual de condomínio agrícola entre matrículas contíguas.
