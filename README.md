# MATOPIBA Pivot Audit — Auditoria de Risco Hídrico, ESG e Fundiário na Bacia do Rio Corrente (BA)

Auditoria geoespacial independente com visão computacional sobre **`125.717,4 ha`** irrigáveis na seca de 2025 (`1.061` pivôs) e **`165.650,8 ha`** na seca de 2026 (`1.363` pivôs) na **Bacia Hidrográfica do Rio Corrente** (`34.712,7 km²`, `531` Ottobacias Nível 6). Entre 2025 e 2026, os pivôs ativos em conflito pós-SICAR saltaram de **`46` para `96` (`+108,7%`)**, o monitoramento apontou **`158` conversões sobre Cerrado nativo pós-2021** (`95` na baseline 2025 via MapBiomas 10m + PRODES Cerrado) e cabeceiras críticas atingiram **sobrecarga hídrica de `6,16x`** (Ottobacia `764952`).

> **Enquadramento de Risco Regulatório, Financeiro e ESG:**
> - **Conformidade Legal (Lei nº 9.433/1997 e INEMA-BA):** A Política Nacional de Recursos Hídricos e as normas de outorga estadual sujeitam captações sem portaria vigente (ou acima da vazão autorizada) a autuação, embargo e suspensão de uso em períodos de escassez.
> - **Risco de Produtividade e Garantia:** Em sub-bacias sobrecarregadas (ex.: `764952`, com déficit de `-5.156,0 m³/h` e sobrecarga de `6,16x`) e com salto de demanda interanual de `+57,2%`, lavouras irrigadas enfrentam maior exposição a restrições de bombeamento, perda de produtividade e comprometimento de garantias de crédito rural.
> - **Risco Comercial e ESG:** Pivôs implantados sobre vegetação nativa pós-2021 (`95` em 2025; `158` em 2026) elevam o risco de bloqueio em originação, exportação e financiamento verde diante de políticas de desmatamento zero e rastreabilidade socioambiental.

> **Cobertura Regulatória:** Base consolidada **INEMA/BA** e **CNARH** (`140` outorgas superficiais estaduais e `512` subterrâneas no Aquífero Urucuia), após verificação de ausência de outorgas de domínio federal (`ANA`) ativas no recorte da BHO `764` (incluindo buffer de `5 km`).

---

## 1. Linha de Base — Auditoria Hídrica, ESG e Fundiária (Seca 2025)

### 1.1 Visão Computacional, Refinamento Orbital e Governança Hídrica
- **Convergência do Modelo (`YOLOv11l-seg`)**: treinado em Sentinel-2 RGB True Color (`Mask mAP50 = 0.887`, `F1 = 0.84`), alcançando **99,0% de recuperação (`619 / 625`)** sobre os pivôs oficiais mapeados pela ANA (2022) efetivamente cobertos pelas cenas Sentinel-2.
- **Pós-filtro Zonal (`ESA WorldCover 10m`, v200 / 2021)**: eliminou **`272` feições circulares naturais secas** (dolinas, veredas e lagoas temporárias do cerrado), consolidando **`1.061` pivôs auditados (`125.717,4 ha`)**:
  - **`557` pivôs em irrigação ativa na seca (`ATIVO_IRRIGANDO`)**: `61.932,4 ha`, com demanda estimada pela curva `NDVI -> Kc` de **`171.273,6 m³/h` (`47,58 m³/s`)**.
  - **`504` pivôs em pousio (`INATIVO_POUSIO`)**: `63.785,0 ha` (demanda hídrica `0,0 m³/h`).
- **Governança Hídrica em Domínio Duplo (`CNARH40 / ANA + INEMA-BA`)**: integração espacial de captações **Subterrâneas** (Aquífero Urucuia) e **Superficiais** (+ buffer de `3 km`), com expurgo estrito de pedidos `Indeferidos`/`Inválidos`:
  - **`652` outorgas de irrigação vigentes**: **`355.348,1 m³/h`** totais — sendo **`174.020,2 m³/h`** em **`512` captações subterrâneas** e **`181.327,9 m³/h`** em **`140` captações superficiais**.
  - **`159` outorgas de irrigação vencidas**: classificadas separadamente (`OUTORGA_VENCIDA_PROXIMA`), diferenciando renovação pendente de captação sem outorga.

![Panorama Geral da Bacia do Rio Corrente — Seca 2025](assets/01_bacia_corrente_overview.png)

### 1.2 Expansão Irrigada (2022–2025) e Evidência ESG (Conversão Nativa Pós-2021)
- **Expansão Pós-ANA 2022 (`IoU < 0.10`)**: **`440` novos pivôs** implantados após o levantamento oficial da ANA (2022), sendo **`345` sobre lavoura consolidada** e **`95` com conversão sobre vegetação nativa pós-2021** via **MapBiomas Cobertura 10m (Col. 4, 2021) + PRODES Cerrado (INPE)** (`53` confirmados diretamente no PRODES; `15` falsos positivos do WorldCover absolvidos, incluindo áreas de pastagem).
- **Foco Pericial ESG na Ottobacia `764417` (Correntina/BA)**: concentração de **`13` pivôs convertidos pós-2021**, totalizando **`1.659,7 ha`** e **`+4.166,1 m³/h`** de demanda adicional (`9` confirmados no PRODES Cerrado) sobre áreas originalmente cobertas por Cerrado nativo em 2021.

![Expansão Irrigada e Conversão de Solo (2022–2025)](assets/03_expansion_and_land_conversion.png)

![Zoom Pericial de Desmatamento Pós-2021 — Ottobacia 764417](assets/04_zoom_desmatamento_764417.png)

### 1.3 Auditoria Fundiária (SICAR/CEFIR-BA) e Conflito Localizado nas Cabeceiras
- **Integração Fundiária (`11` municípios, `29.303` imóveis regulares `AT`/`PE`)**: o cruzamento espacial com os perímetros `AREA_IMOVEL` do SICAR/CEFIR-BA (tolerância `+100 m` na calha do rio e trava anti-gleba-mãe sobreposta) reclassificou **`33` pivôs ativos** a `> 5 km` para **`REGULAR_ADUCAO_MESMO_CAR`** ao comprovar outorga vigente na própria matrícula, eliminando falsos positivos de canais longos de chapada.
- **Superávit Macro Aparente vs. Conflito nas Cabeceiras**: embora o balanço agregado da bacia seja positivo (`+184.074,5 m³/h`), a desagregação pós-SICAR em **Ottobacias Nível 4** (`7649` com **`-5.615,8 m³/h`** e `7647` com **`-4.800,0 m³/h`**) e **Nível 6** confirma:
  - **`46` pivôs ativos (`4.538,8 ha`, `12.884,0 m³/h`)** com confirmação dupla (`> 5 km` de qualquer outorga vigente **E** `0,0 m³/h` na matrícula CAR — *forte indício sem outorga vinculada*, ex.: caso **`764629`** com **`9` pivôs ativos** sem outorga no CAR, `BA-2909307-11E1****5B12`).
  - **`20` pivôs ativos (`1.968,2 ha`)** próximos a portarias vencidas (`OUTORGA_VENCIDA_PROXIMA`, `<= 3 km`) e **`6` pivôs** sem CAR regular (`SEM_CAR`).
  - **Hotspot de Sobrecarga Hídrica (`764952`)**: demanda ativa de `6.156,0 m³/h` (`19` pivôs ativos + `4` em pousio) frente a `1.000,0 m³/h` outorgados em `2` captações — **sobrecarga de `6,16x`** e **déficit de `-5.156,0 m³/h`**.

![Auditoria Fundiária SICAR — Ottobacia 764629](assets/02_case_audit_764629_sicar.png)

![Zoom Pericial de Conflito e Sobrecarga Hídrica — Ottobacia 764952](assets/05_zoom_conflito_764952.png)

---

## 2. Monitoramento Interanual — Seca 2025 vs. Seca 2026 (`v2.0`)

| Indicador | Seca 2025 | Seca 2026 | Variação |
| :--- | ---: | ---: | ---: |
| Pivôs auditados (pós-WorldCover 10m) | `1.061 (125.717,4 ha)` | `1.363 (165.650,8 ha)` | `+302 (+28,5%)` |
| Ativos irrigando (`ATIVO_IRRIGANDO`) | `557 (61.932,4 ha)` | `794 (93.375,1 ha)` | `+237 (+42,5%)` |
| Em pousio (`INATIVO_POUSIO`) | `504 (63.785,0 ha)` | `569 (72.275,7 ha)` | `+65 (+12,9%)` |
| Expansão pós-ANA 2022 (`novo_pos_ana`) | `440` | `722 (53,0%)` | `+282` |
| Conversão nativa pós-2021 (ESG) | `95` | `158` | `+63 (2025: MapBiomas 10m + PRODES)` |
| Recuperação ANA 2022 (`IoU >= 0,30`) | `99,0% (619/625)` | `98,9% (638/645)` | `+20 pivôs ANA cobertos` |
| Demanda hídrica estimada (`NDVI-Kc`) | `171.273,6 m³/h (47,58 m³/s)` | `269.172,7 m³/h (74,77 m³/s)` | `+97.899,1 m³/h (+57,2%)` |
| Outorgas vigentes (Sub + Sup) | `652 (355.348,1 m³/h)` | `652 (355.348,1 m³/h)` | `Estável (159 vencidas)` |
| Balanço hídrico agregado | `+184.074,5 m³/h` | `+86.175,4 m³/h` | `-97.899,1 m³/h` |
| Conflito ativo pós-SICAR (`>5 km` e sem CAR) | `46 (12.884,0 m³/h)` | `96 (28.357,3 m³/h)` | `+50 (+108,7%)` |
| Conflito ativo (`OUTORGA_VENCIDA_PROXIMA`) | `20 (1.968,2 ha)` | `36 (3.658,7 ha / 11.451,6 m³/h)` | `+16` |

### 2.1 Dinâmica Operacional 2025 → 2026 (`07_temporal_diff.py`)
- **`REATIVADO_2026`**: **`272` pivôs (`+100.305,5 m³/h`)** — principal vetor de pressão hídrica na seca de 2026, superando a expansão física de novos equipamentos.
- **`NOVO_2026`**: **`360` pivôs (`+74.549,6 m³/h`)**.
- **Demais classes & Saldo Líquido**: **`309` `PERSISTENTE_ATIVO`** (`94.317,6 m³/h`, Δ `+4.695,7 m³/h`), **`209` `DESATIVADO_POUSIO`** (`-70.468,8 m³/h`) e **`213` `PERSISTENTE_POUSIO`**, resultando em **saldo líquido nos equipamentos de 2026 de `+109.082,0 m³/h`**.
- **Epicentro de Déficit**: macro sub-bacia **`7642`** (`-43.000,1 m³/h` em `426` ativos), com destaque crítico para a Ottobacia **`764267`** (**`+30.913,6 m³/h`**, saltando de `9.190,2` para `40.103,8 m³/h` com `+80` pivôs ativos).
- **Nota Metodológica**: parte dos novos pivôs detectados em áreas de borda (como na Ottobacia `764227`) reflete maior cobertura orbital Sentinel-2 em 2026 (`645` pivôs ANA cobertos contra `625` em 2025).

![Dinâmica Interanual — Seca 2025 vs. Seca 2026](assets/06_dinamica_seca_2025_2026.png)

---

## 3. Arquitetura do Pipeline

| Etapa | Módulo / Comando | Descrição |
| :--- | :--- | :--- |
| **01. Ingestão Vetorial** | [`src/01_ingest_vectors.py`](src/01_ingest_vectors.py) | Carrega localmente em `EPSG:31983` (SIRGAS 2000 / UTM 23S) as **Ottobacias BHO Nível 6** (`geoft_bho_ach_otto_nivel_06.gpkg`, prefixo `764` + coluna `cobacia_n4`), **Pivôs Oficiais ANA 2022** (`ANA_PivosCentrais_2022_BR_env.shp`, buffer `+12 km`, deduplicados via `STRtree`) e **Outorgas Unificadas** Subterrâneas (`INEMA-BA`) + Superficiais (`ANA`), com filtro jurídico de deferimento (`Outorgado` / `Uso Insignificante`) e separação entre `outorgas_irrigacao` (vigentes) e `outorgas_irrigacao_vencidas`. |
| **02. Dataset & STAC** | [`src/02_build_dataset.py`](src/02_build_dataset.py) | Arquitetura **Download-Once + Local VRT** (AWS Earth Search `sentinel-2-l2a`, `BOA_ADD_OFFSET = 0.0`, 1 cena limpa por tile MGRS) baixando `B04, B03, B02` (RGB) + `B08` (NIR para NDVI). Gera chips `640x640` True Color Copernicus (`clip [100, 2500]`, `gamma = 1.8`) em grade regular de `4800 m` (`480 px`), classe única `0: pivot`, travas de NoData bruto e `assert` de sobreposição (`<= 20%`). |
| **03. Treinamento GPU** | [`src/03_train_yolo.py`](src/03_train_yolo.py) / [`src/pipeline_pivos.py`](src/pipeline_pivos.py) | Treina `yolo11l-seg.pt` em RGB verdadeiro (`amp=True`, `AdamW`, `lr0=0.001`, `cos_lr=True`, `mask_ratio=2`, `overlap_mask=False`, `degrees=90.0`) com retomada automática (`last.pt`) e fallback OOM em 2 estágios na RTX 4060 (8 GB VRAM). |
| **04. Inferência na Bacia** | [`src/04_infer_basin.py`](src/04_infer_basin.py) / [`src/pipeline_pivos.py`](src/pipeline_pivos.py) | Janela deslizante `640x640` (`stride=480`, `conf=0.55`, `batch=16`, prefetch assíncrono em 6 threads, conversão obrigatória `RGB -> BGR` para `YOLO.predict(ndarray)`) guiada estritamente pela geometria da bacia `764` (+1 km), **Spatial NMS** border-aware, filtros físicos (`area >= 8 ha`, `Polsby-Popper >= 0.32` preservando geminados `>= 60 ha` & `conf >= 0.65`) e classificação operacional física via **NDVI bruto em `uint16` (`B08/B04`)** (`ATIVO_IRRIGANDO` se `ndvi_mean >= 0.32` ou `ndvi_p75 >= 0.42`). Suporta campanhas anuais via `--campaign 2025` / `--campaign 2026`. |
| **05. Auditoria Hídrica, Fundiária & ESG** | [`src/05_conflict_analysis.py`](src/05_conflict_analysis.py) / [`src/pipeline_pivos.py`](src/pipeline_pivos.py) | Pós-filtro geométrico **ESA WorldCover 10m** (expurgo das `272` dolinas/veredas), auditoria ESG de supressão de Cerrado pós-2021 via **MapBiomas Cobertura 10m (Col. 4, 2021) + PRODES Cerrado (INPE)**, enriquecimento fundiário **SICAR / CEFIR-BA** (`enrich_with_sicar`, 11 municípios, tolerância `+100 m` na calha do rio, regra anti-gleba-mãe sobreposta e invariante `1:1`), classificação jurídico-hídrica em **6 níveis** (`REGULAR_DIRETO`, `REGULAR_ADUCAO_MESMO_CAR`, `POSSIVEL_ADUCAO_CURTA`, `POSSIVEL_ADUCAO_LONGA`, `OUTORGA_VENCIDA_PROXIMA`, `FORTE_INDICIO_SEM_OUTORGA`), demanda `NDVI -> Kc` (`2.5–5.8 mm/dia / 0.85` em `20 h/dia`), balanço por Ottobacia Nível 6 + resumo `cobacia_n4` e pacote **QGIS** (`pivos_auditados`, `ottobacias_balanco`, `outorgas_irrigacao`, `outorgas_irrigacao_vencidas`, `imoveis_car_auditados` + estilos `.qml`). |
| **06a. Recortes S2 de Zoom** | [`src/06a_fetch_zoom_s2_cutouts.py`](src/06a_fetch_zoom_s2_cutouts.py) | Baixa e recorta cirurgicamente os tiles MGRS Sentinel-2 L2A RGB (`B04, B03, B02`, `EPSG:31983`, `uint16`, `offset = 0`) das janelas de zoom das Folhas `02–05` (2025) e `06` (2026) via download HTTP local verificado + VRTs. |
| **06. Pranchas Cartográficas** | [`src/06_generate_maps.py`](src/06_generate_maps.py) / `pixi run maps` | Gera as **6 pranchas executivas ABNT A4 Paisagem (`300 DPI`)** em **PyQGIS nativo headless** (`QgsPrintLayout`), cobrindo panorama da bacia (`01`), auditoria SICAR `764629` (`02`), expansão/ESG (`03`), zoom de desmatamento `764417` (`04`), sobrecarga hídrica `764952` (`05`) e dinâmica interanual 2025–2026 (`06`). |
| **07. Diff Interanual (v2.0)** | [`src/07_temporal_diff.py`](src/07_temporal_diff.py) | Compara `pivos_auditados` e `ottobacias_balanco` entre **Seca 2025** e **Seca 2026** via `shapely.STRtree` (`IoU >= 0.25`), classifica `NOVO_2026`, `REATIVADO_2026`, `DESATIVADO_POUSIO`, `PERSISTENTE_ATIVO` e `PERSISTENTE_POUSIO`, e exporta `temporal_diff_2025_2026.gpkg` e `temporal_diff_ottobacias_2025_2026.csv`. |
| **07b. Pacote de Entrega** | [`src/07_export_delivery_pack.py`](src/07_export_delivery_pack.py) | Consolida as 6 pranchas no PDF final (`assets/matopiba_pivot_audit_bho764_completo.pdf`) e gera o carrossel social executivo (`4` slides `1080x1350` em `assets/social_carousel/`). |

- **Paridade Radiométrica e CRS:** Todas as camadas vetoriais e VRTs operam em **`EPSG:31983`** (SIRGAS 2000 / UTM 23S). O YOLOv11 consome exclusivamente **RGB True Color (`B04, B03, B02`)** com `clip [100, 2500]`, `gamma = 1.8` e conversão obrigatória `RGB -> BGR` ao passar arrays `np.ndarray` para `YOLO.predict()`. Os COGs `sentinel-2-l2a` da AWS Earth Search já chegam compensados (**`BOA_ADD_OFFSET = 0.0`**), e a banda `B08` (NIR em **`uint16` bruto**) é reservada exclusivamente ao NDVI físico pós-inferência (detalhes em [`docs/raster_and_yolo.md`](docs/raster_and_yolo.md)).

---

## 4. Alinhamento Temporal Treino vs. Inferência (`v2.0`)

Para evitar falsos negativos causados por pivôs construídos após o levantamento oficial da ANA e padronizar a comparação interanual:
- **Treinamento (`train_date_range: "2022-06-01/2022-09-30"`)**: utiliza cenas Sentinel-2 da estação seca de **2022**, em correspondência temporal **1:1** com a camada oficial `Pivôs Centrais - 2022` da ANA.
- **Inferência & Auditoria — Seca 2025 (`campaigns.2025.date_range: "2025-06-01/2025-09-30"`, `vigencia_cutoff: "2025-08-01"`)**: baseline da bacia (`1.061` pivôs, `125.717,4 ha`), identificando novos pivôs pós-ANA (`novo_pos_ana = True`) e conversões sobre vegetação nativa pós-2021 (`conversao_nativa_pos2021 = True`, via MapBiomas 10m + PRODES Cerrado).
- **Inferência & Auditoria — Seca 2026 (`campaigns.2026.date_range: "2026-06-01/2026-09-30"`, `vigencia_cutoff: "2026-08-01"`)**: segunda campanha operacional (`1.363` pivôs, `165.650,8 ha`), cruzada contra a baseline 2025 pelo módulo [`src/07_temporal_diff.py`](src/07_temporal_diff.py) para separar expansão física (`NOVO_2026`) de reativação de pivôs em pousio (`REATIVADO_2026`).

---

## 5. Ambiente e Reprodutibilidade (CUDA 13.2 + Pixi)

Gerenciado via [`pixi.toml`](pixi.toml) (`conda-forge` para stack geoespacial C++ + PyPI `cu132` para PyTorch + cuDNN 9):

```bash
# 0. Instalar ambiente e validar RTX 4060 (Tensor Cores FP16)
pixi install
pixi run check-gpu

# 1. Ingestão vetorial local (Ottobacias Nível 6, ANA 2022, Outorgas Subterrâneas + Superficiais)
pixi run ingest

# 2. Construção do dataset 640x640 (2022) e treinamento YOLOv11l-seg
pixi run dataset
pixi run train

# 3. Campanha Seca 2025 (Baseline) — Inferência e Auditoria Hídrica, Fundiária e ESG
pixi run python src/pipeline_pivos.py --step infer --campaign 2025
pixi run python src/pipeline_pivos.py --step analyze --campaign 2025

# 4. Campanha Seca 2026 (Monitoramento Interanual) — Inferência e Auditoria
pixi run python src/pipeline_pivos.py --step infer --campaign 2026
pixi run python src/pipeline_pivos.py --step analyze --campaign 2026

# 5. Dinâmica Interanual Seca 2025 vs. Seca 2026 (STRtree IoU >= 0,25)
pixi run python src/07_temporal_diff.py

# 6. Recortes Sentinel-2 RGB de zoom, Pranchas ABNT 300 DPI e Pacote de Entrega (PDF + Slides)
pixi run python src/06a_fetch_zoom_s2_cutouts.py
pixi run maps
pixi run python src/07_export_delivery_pack.py

# Verificação estática do código
pixi run lint
```

---

## 6. Limitações Metodológicas Explícitas & Rigor Técnico

- **Abrangência das Outorgas vs. Demanda Exclusiva de Pivôs Centrais:** A vazão outorgada total vigente (`355.348,1 m³/h`) engloba também sistemas não-circulares (gotejamento e microaspersão em fruticultura, especialmente no Perímetro Irrigado Formoso na macro sub-bacia `7641`), explicando parte do excedente outorgado agregado frente à demanda estimada exclusivamente para pivôs centrais. Além disso, portarias subterrâneas sem data de validade preenchida (`NaT`) no cadastro estadual são tratadas conservadoramente como vigentes.
- **Defasagem Cadastral na Campanha 2026:** A auditoria de 2026 utiliza o mesmo retrato cadastral de outorgas de 2025 (`652` vigentes). Novas portarias concedidas ou renovadas entre o final de 2025 e 2026 ainda não constam na base local, podendo superestimar parcialmente o salto de conflitos ativos (`46` em 2025 → `96` em 2026).
- **Proxy Linear de Demanda Hídrica (`NDVI → Kc`):** A demanda é uma estimativa de primeira ordem baseada em lâmina líquida escalada linearmente pelo NDVI (`2,5` a `5,8 mm/dia`), eficiência fixa (`85%`) e jornada de `20 h/dia`. Não incorpora evapotranspiração de referência (`ETo`) meteorológica específica de cada safra (Penman-Monteith), curvas individuais por cultura nem precipitação efetiva.
- **Cena Única por Tile (*Snapshot*) e Cobertura Orbital Interanual:** Cada mosaico usa a cena Sentinel-2 mais limpa por grade MGRS na janela junho–setembro. Diferenças de data entre tiles e entre safras podem deslocar o estágio fenológico observado (afetando transições `REATIVADO` / `POUSIO`), e a maior cobertura válida em 2026 (`645` vs. `625` pivôs ANA cobertos) pode inflar pontualmente a contagem de `NOVO_2026` em bordas de órbita (ex.: Ottobacia `764227`).
- **Integração Fundiária SICAR / CEFIR-BA e Hipótese de Condomínio Agrícola:** Mesmo após o cruzamento com os `29.303` imóveis regulares (`AT`/`PE`) e a reclassificação para `REGULAR_ADUCAO_MESMO_CAR`, permanece nos pivôs classificados como `FORTE_INDICIO_SEM_OUTORGA` (`46` ativos em 2025; `96` em 2026) a hipótese residual de transferência hídrica ou arrendamento entre matrículas contíguas de um mesmo grupo econômico — exigindo conferência documental antes de fiscalização em campo. Por LGPD, códigos CAR em relatórios públicos exibem hash parcialmente mascarado (`BA-2909307-11E1****CE92`). Consulte também [`docs/hydro_audit_rules.md`](docs/hydro_audit_rules.md).
