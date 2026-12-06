# Pacote QGIS & Pranchas Cartográficas (`docs/qgis_and_maps.md`)

## 1. Camadas do GeoPackage Final (`data/outputs/correntina_pivot_audit.gpkg`, `EPSG:31983`)
- **`pivos_auditados`**: polígonos pós-WorldCover (`1.061` feições) com `pivot_id`, `area_ha`, `confidence`, `polsby_popper`, `ndvi_mean`, `ndvi_p75`, `status_operacional`, `iou_ana_max`, `novo_pos_ana`, `conversao_nativa_pos2021`, `lamina_liquida_mm_dia`, `lamina_bruta_mm_dia`, `demanda_estimada_m3_h`, `dist_outorga_m`, `status_auditoria`, `cod_imovel_car`, `municipio_car`, `status_car`, `area_imovel_car_ha`, `car_tem_outorga_vigente`, `vazao_vigente_no_car_m3_h`.
- **`ottobacias_balanco`**: `531` Ottobacias BHO Nível 6 com `cobacia`, `cobacia_n4`, `pivos_ativos`, `pivos_ativos_sem_outorga_5km`, `area_ativa_sem_outorga_ha`, `demanda_estimada_m3_h`, `demanda_sem_outorga_m3_h`, `vazao_subterranea_m3_h`, `vazao_superficial_m3_h`, `vazao_outorgada_m3_h`, `balanco_hidrico_m3_h`.
- **`outorgas_irrigacao`** (vigentes) e **`outorgas_irrigacao_vencidas`** (histórico).
- **`imoveis_car_auditados`**: camada leve contendo apenas matrículas CAR com pivôs + resumo de demanda ativa, vazão vigente e balanço da fazenda.

## 2. Estilos QGIS `.qml` (`data/outputs/qgis_styles/`)
- `pivos_auditados.qml`: categorizado por `status_auditoria` (`REGULAR_DIRETO` `#10b981`, `REGULAR_ADUCAO_MESMO_CAR` `#00cc99`, `POSSIVEL_ADUCAO_CURTA` `#38bdf8`, `POSSIVEL_ADUCAO_LONGA` `#f59e0b`, `OUTORGA_VENCIDA_PROXIMA` `#9333ea`, `FORTE_INDICIO_SEM_OUTORGA` `#ef4444`).
- `outorgas_irrigacao.qml`: categorizado por `tipo_captacao` (`SUBTERRANEA` losango roxo, `SUPERFICIAL` círculo ciano).
- `ottobacias_balanco.qml`: graduado em `area_ativa_sem_outorga_ha` (estritamente ativos).

## 3. Pranchas Executivas `300 DPI` (`src/06_generate_maps.py` / `pixi run maps`)
- Tema escuro executivo `#0f172a`, `EPSG:31983`, coordenadas UTM nas bordas, barra de escala métrica real e Seta Norte (`N ▲`).
- **Separação Semântica Obrigatória**: pivôs `INATIVO_POUSIO` nunca recebem cor de infração nem somam nas contagens jurídicas da legenda.
- **Prancha 1 (`assets/01_bacia_corrente_overview.png`)**: `YlOrRd` em `demanda_sem_outorga_m3_h > 0`, inativos em `#64748b`, 6 cores jurídicas apenas nos ativos, Subterrâneas (`^` `#22d3ee`) vs. Superficiais (`o` `#fde047` c/ borda preta), escala `25 km`.
- **Prancha 2 (`assets/02_case_audit_764629_sicar.png`)**: zoom `+2,2 km` no CAR crítico da `764629` sobre Sentinel-2 RGB True Color, CAR alvo em `#fde047` (`lw=2.4`, `--`), vizinhos sutis (`alpha=0.35`), pivôs **100% vazados (`boundary`)**, pousio cinza tracejado (`#cbd5e1`), NDVI compacto (`6.5 pt`) apenas em ativos dentro da margem segura, caixa técnica com hash CAR mascarado (LGPD) e escala `2 km`.
