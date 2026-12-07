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

## 3. Pranchas Executivas PyQGIS `300 DPI` (`src/06_generate_maps.py` / `pixi run maps`)
- Renderização **PyQGIS nativo headless** (`QgsPrintLayout`, A4 Paisagem `297 x 210 mm`, `300 DPI`) via Conda `qgis_ltr` (`/home/maryna/anaconda3/envs/qgis_ltr/bin/python` com `env -u PYTHONHOME` e `QT_QPA_PLATFORM=offscreen`).
- **Armadilhas Críticas da API PyQGIS 3 (Proibido Repetir)**:
  - `QgsLayoutItemLegend` não possui `setSymbolSpace(...)` nem `setEqualColumnWidths(...)` no plural: usar sempre `leg.rstyle(QgsLegendStyle.Symbol).setMargin(QgsLegendStyle.Right, ...)` e `leg.setEqualColumnWidth(True)` no singular; para ocultar títulos embutidos de camada em legendas 2 colunas, usar `QgsLegendRenderer.setNodeLegendStyle(node, QgsLegendStyle.Hidden)`.
  - Grade `EPSG:4326`: ao usar rótulos horizontais (`Horizontal`) com 2 casas decimais (`13,65°S`) na borda esquerda, manter margem mínima `x >= 20 mm` para evitar corte; ou orientar a latitude paralelamente à margem via `Qgis.MapGridAnnotationDirection.Vertical` (`VerticalAscending` não existe em `QgsLayoutItemMapGrid`), liberando largura até `MAIN_MAP_X = 13.5 mm`.
- **Trilogia Cartográfica ABNT (`01 / 03` a `03 / 03`)**:
  - **Folha `01 / 03` (`assets/01_bacia_corrente_overview.png`)**: `ottobacias_balanco` (`YlOrRd`), hidrografia perene IBGE BC250 (`hidrografia_bho_764.gpkg`: `Rios Principais` `#0284C7` `0.38mm` vs. drenagem secundária `#7DD3FC` `0.12mm`), pousio cinza (`504`) separado das 6 classes ativas, outorgas (`512` Sub + `140` Sup), encarte `Oeste da Bahia (UF)` com oceano `#DBEAFE` e encarte índice neutro `Macro Sub-bacias (N4)` (`7641–7649` uniforme `#E2E8F0`).
  - **Folha `02 / 03` (`assets/02_case_audit_764629_sicar.png`)**: zoom fechado (`+550 m`) nos `9` pivôs alvo (`BA-2909307-11E1****5B12`, `2.399,7 ha`) + `8` vizinhos imediatos sobre `correntina_true_color_rgb.vrt` (`QgsMultiBandColorRenderer`, `[120, 2350]`, `gamma=1.75`), CAR alvo amarelo tracejado (`NoBrush`), pivôs vazados (`NoBrush`) e rótulos PAL nativos (`8.5pt Bold` branco + buffer preto `0.8 mm`) exibindo NDVI apenas nos ativos.
  - **Folha `03 / 03` (`assets/03_expansion_and_land_conversion.png`)**: dinâmica pós-ANA (`621` base ANA 2022 `#64748B`, `375` novos em lavoura consolidada `#F59E0B`, `65` conversões sobre vegetação nativa pós-2021 `#E11D48`), duplo encarte `Foco de Conversão na Bacia` + zoom `~6x6 km` em Sentinel-2 RGB no hotspot de maior densidade de supressão e síntese `77,6k -> 125,7k ha (+62,1%)`.
