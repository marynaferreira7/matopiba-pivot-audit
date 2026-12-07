# MATOPIBA Pivot Audit — Segmentação de Pivôs Centrais (`YOLOv11l-seg`) & Auditoria Hídrica em Domínio Duplo na Bacia do Rio Corrente (BA)

Pipeline modular em Python para detecção e segmentação geométrica de pivôs centrais em composições **Sentinel-2 L2A RGB Verdadeiro (`B04, B03, B02`, padrão Copernicus com correção gamma `1.8`, `BOA_ADD_OFFSET = 0.0`)** usando **YOLOv11 Large (`yolo11l-seg.pt`, classe única `0: pivot`)**, refinamento orbital com **ESA WorldCover 10m**, classificação operacional física pós-inferência via **NDVI bruto em `uint16` (`B08, B04`)** e auditoria jurídico-hídrica em domínio duplo (**CNARH40 / ANA + INEMA-BA**: captações **Subterrâneas** no Aquífero Urucuia e **Superficiais** nas calhas estaduais/federais) na **Bacia Hidrográfica do Rio Corrente** (`prefixo BHO 764`, `34.712,7 km²`, `531` Ottobacias Nível 6, `EPSG:31983` — SIRGAS 2000 / UTM 23S).

---

## 1. Principais Resultados da Auditoria (Bacia do Rio Corrente — Prefixo `764`)

### 1.1 Performance de Visão Computacional e Refinamento Orbital (`YOLOv11l-seg` + `ESA WorldCover 10m`)
- **Convergência do Modelo**: `yolo11l-seg` treinado em Sentinel-2 RGB True Color (`Mask mAP50 = 0.887`, `F1 = 0.84`), alcançando **99,0% de recuperação (`619 / 625`)** sobre os pivôs oficiais mapeados pela ANA (2022) efetivamente cobertos pelas cenas Sentinel-2.
- **Pós-filtro Zonal (`ESA WorldCover 10m`, v200 / 2021)**: eliminou **`272` feições circulares naturais secas** (dolinas, veredas e lagoas temporárias do cerrado), consolidando **`1.061` pivôs auditados (`125.717,4 ha`)**:
  - **`557` pivôs em irrigação ativa na seca (`ATIVO_IRRIGANDO`)**: `61.932,4 ha`, com demanda estimada pela curva `NDVI -> Kc` de **`171.273,6 m³/h` (`47,58 m³/s`)**.
  - **`504` pivôs em pousio (`INATIVO_POUSIO`)**: `63.785,0 ha` (demanda hídrica `0,0 m³/h`).
  - **`440` novos pivôs pós-ANA 2022** (`IoU < 0.10`), dos quais **`65` com conversão sobre vegetação nativa pós-2021** (`WorldCover Cropland < 15%`).

### 1.2 Governança Hídrica em Domínio Duplo e Saneamento Jurídico (`CNARH40 / ANA + INEMA-BA`)
- Integração espacial unificada das captações **Subterrâneas** (poços tubulares no Aquífero Urucuia) e **Superficiais** (calhas estaduais e federais) dentro da bacia `764` (+ buffer de `3 km` para captações limítrofes).
- **Saneamento Jurídico Estrito**: expurgo total de pedidos `Indeferidos` e `Inválidos` (mantendo apenas `Outorgado` e `Uso Insignificante`) e separação rigorosa de vigência:
  - **`652` outorgas de irrigação vigentes**: **`355.348,1 m³/h`** totais — sendo **`174.020,2 m³/h`** em **`512` captações subterrâneas** e **`181.327,9 m³/h`** em **`140` captações superficiais**.
  - **`159` outorgas de irrigação vencidas**: classificadas separadamente (`OUTORGA_VENCIDA_PROXIMA`), diferenciando inadimplência administrativa/renovação pendente de captação clandestina pura.

### 1.3 Cruzamento Fundiário SICAR / CEFIR-BA e Tese Central dos Resultados
- **Integração Fundiária (`11` municípios, `29.303` imóveis regulares `AT`/`PE`)**: o cruzamento espacial com os perímetros `AREA_IMOVEL` do SICAR/CEFIR-BA (com tolerância de `+100 m` na calha do rio e regra anti-gleba-mãe sobreposta) promoveu um ganho metodológico decisivo: dos `79` pivôs ativos que estavam a `> 5 km` de qualquer outorga, **`33` pivôs ativos foram reclassificados para `REGULAR_ADUCAO_MESMO_CAR`** ao comprovar a existência de outorga vigente dentro do próprio perímetro fundiário — eliminando falsos positivos causados por canais longos de chapada.
- **Superávit Macro Aparente vs. Conflito Localizado nas Cabeceiras**: embora o **balanço hídrico agregado da bacia seja positivo (`+184.074,5 m³/h`)** — impulsionado pelas grandes outorgas superficiais concentradas no baixo e médio curso (como `7641` e `7644`) —, a desagregação pós-SICAR em **Ottobacias Nível 4** (`7649` com **`-5.615,8 m³/h`** e `7647` com **`-4.800,0 m³/h`**) e **Nível 6** (hotspots críticos **`764629`** com `9` pivôs ativos / `2.518,3 m³/h` sem outorga, **`764769`**, **`764242`** e **`764436`**) confirma:
  - **`46` pivôs ativos (`4.538,8 ha`, demanda de `12.884,0 m³/h`)** com **confirmação dupla** (`> 5 km` de qualquer outorga vigente **E** `0,0 m³/h` de vazão outorgada em toda a matrícula CAR — *forte indício de operação sem outorga vinculada à matrícula*, ex.: `BA-2909307-11E1****CE92`).
  - **`20` pivôs ativos (`1.968,2 ha`)** vinculados a portarias vencidas (`OUTORGA_VENCIDA_PROXIMA`, `<= 3 km`).
  - **`6` pivôs** sem cadastro CAR regular (`SEM_CAR`).

| Indicador Consolidado (Bacia do Rio Corrente — `764`) | Valor |
| :--- | ---: |
| Área da bacia (`531` Ottobacias BHO Nível 6, `EPSG:31983`) | `34.712,7 km²` |
| Taxa de recuperação sobre Base Oficial ANA 2022 (`IoU >= 0.30`) | `99,0%` (`619 / 625`) |
| Pivôs auditados pós-WorldCover 10m (`-272` feições naturais secas) | `1.061` (`125.717,4 ha`) |
| Pivôs `ATIVO_IRRIGANDO` na seca / Demanda `NDVI-Kc` | `557` (`61.932,4 ha`) / `171.273,6 m³/h` (`47,58 m³/s`) |
| Pivôs `INATIVO_POUSIO` na seca | `504` (`63.785,0 ha`) |
| Expansão pós-ANA 2022 / Conversão nativa pós-2021 | `440` novos / `65` conversões |
| Outorgas de irrigação **vigentes** (`512` Sub + `140` Sup) | `652` (`355.348,1 m³/h` = `174.020,2` Sub + `181.327,9` Sup) |
| Outorgas de irrigação **vencidas** (histórico) | `159` |
| Base fundiária SICAR / CEFIR-BA (`11` municípios) | `29.303` imóveis regulares (`AT`/`PE`) |
| Pivôs ativos `> 5 km` absolvidos por canal no mesmo CAR | `33` (`REGULAR_ADUCAO_MESMO_CAR`) |
| Balanço hídrico agregado (Outorgada Vigente − Demanda Ativa) | `+184.074,5 m³/h` (déficit em `7649` e `7647`) |
| Conflito ativo depurado pós-SICAR (`FORTE_INDICIO_SEM_OUTORGA`) | `46` pivôs ativos (`4.538,8 ha`, `12.884,0 m³/h`) |
| Conflito ativo `OUTORGA_VENCIDA_PROXIMA` (`<= 3 km`) | `20` pivôs ativos (`1.968,2 ha`) |
| Pivôs sem cadastro CAR regular (`SEM_CAR`) | `6` pivôs |

### 1.4 Pranchas Cartográficas Executivas (300 DPI)

![Visão Geral da Bacia](assets/01_bacia_corrente_overview.png)

![Estudo de Caso Pericial SICAR](assets/02_case_audit_764629_sicar.png)

![Expansão Pós-ANA e Conversão de Cerrado (ESG)](assets/03_expansion_and_land_conversion.png)

![Zoom Pericial de Desmatamento Pós-2021 — Ottobacia 764417](assets/04_zoom_desmatamento_764417.png)

![Zoom Pericial de Conflito e Sobrecarga Hídrica — Ottobacia 764952](assets/05_zoom_conflito_764952.png)

![Dinâmica Interanual — Seca 2025 vs. Seca 2026](assets/06_dinamica_seca_2025_2026.png)

---

## 2. Arquitetura do Pipeline

| Etapa | Módulo / Comando | Descrição |
| :--- | :--- | :--- |
| **01. Ingestão Vetorial** | [`src/01_ingest_vectors.py`](src/01_ingest_vectors.py) | Carrega localmente em `EPSG:31983` as **Ottobacias BHO Nível 6** (`geoft_bho_ach_otto_nivel_06.gpkg`, prefixo `764` + coluna `cobacia_n4`), **Pivôs Oficiais ANA 2022** (`ANA_PivosCentrais_2022_BR_env.shp`, buffer `+2 km`, deduplicados via `STRtree`) e **Outorgas Unificadas** Subterrâneas (`INEMA-BA`) + Superficiais (`ANA`), com filtro jurídico de deferimento (`Outorgado` / `Uso Insignificante`) e separação entre `outorgas_irrigacao` (vigentes) e `outorgas_irrigacao_vencidas`. |
| **02. Dataset & STAC** | [`src/02_build_dataset.py`](src/02_build_dataset.py) | Arquitetura **Download-Once + Local VRT** (AWS Earth Search `sentinel-2-l2a`, `BOA_ADD_OFFSET = 0.0`, 1 cena limpa por tile MGRS) baixando `B04, B03, B02` (RGB) + `B08` (NIR para NDVI). Gera chips `640x640` True Color Copernicus (`[100, 2500]`, `gamma=1.8`) em grade regular de `4800 m` (`480 px`), classe única `0: pivot`, travas de NoData bruto e `assert` de sobreposição (`<= 20%`). |
| **03. Treinamento GPU** | [`src/03_train_yolo.py`](src/03_train_yolo.py) / [`src/pipeline_pivos.py`](src/pipeline_pivos.py) | Treina `yolo11l-seg.pt` em RGB verdadeiro (`amp=True`, `AdamW`, `lr0=0.001`, `cos_lr=True`, `mask_ratio=2`, `overlap_mask=False`, `degrees=90.0`) com retomada automática (`last.pt`) e fallback OOM em 2 estágios na RTX 4060 (8 GB VRAM). |
| **04. Inferência na Bacia** | [`src/04_infer_basin.py`](src/04_infer_basin.py) / [`src/pipeline_pivos.py`](src/pipeline_pivos.py) | Janela deslizante `640x640` (`stride=480`, `conf=0.55`, `batch=16`, prefetch assíncrono em 6 threads, conversão obrigatória `RGB -> BGR` para `YOLO.predict(ndarray)`) guiada estritamente pela geometria da bacia `764` (+1 km), **Spatial NMS** border-aware, filtros físicos (`area >= 8 ha`, `Polsby-Popper >= 0.32` preservando geminados `>= 60 ha` & `conf >= 0.65`) e NDVI físico `uint16` (`B08/B04`, `ATIVO_IRRIGANDO` se `ndvi_mean >= 0.32` ou `ndvi_p75 >= 0.42`). |
| **05. Auditoria Hídrica & Fundiária** | [`src/05_conflict_analysis.py`](src/05_conflict_analysis.py) / [`src/pipeline_pivos.py`](src/pipeline_pivos.py) | Pós-filtro zonal **ESA WorldCover 10m**, enriquecimento fundiário **SICAR / CEFIR-BA** (`enrich_with_sicar`, 11 municípios, tolerância `+100 m` na calha do rio, regra anti-gleba-mãe sobreposta e invariante `1:1`), classificação jurídico-hídrica em **6 níveis** (`REGULAR_DIRETO`, `REGULAR_ADUCAO_MESMO_CAR`, `POSSIVEL_ADUCAO_CURTA`, `POSSIVEL_ADUCAO_LONGA`, `OUTORGA_VENCIDA_PROXIMA`, `FORTE_INDICIO_SEM_OUTORGA`), demanda `NDVI -> Kc` (`2.5–5.8 mm/dia / 0.85` em `20 h/dia`), balanço por Ottobacia Nível 6 + resumo `cobacia_n4` e pacote **QGIS** (`pivos_auditados`, `ottobacias_balanco`, `outorgas_irrigacao`, `outorgas_irrigacao_vencidas`, `imoveis_car_auditados` + estilos `.qml`). |

---

## 3. Alinhamento Temporal Treino vs. Inferência

Para evitar falsos negativos causados por pivôs construídos após o levantamento oficial da ANA:
- **Treinamento (`train_date_range: "2022-06-01/2022-09-30"`)**: utiliza cenas Sentinel-2 da estação seca de **2022**, em correspondência temporal **1:1** com a camada oficial `Pivôs Centrais - 2022` da ANA.
- **Inferência & Auditoria (`infer_date_range: "2025-06-01/2025-09-30"`)**: aplica o modelo treinado sobre a estação seca consolidada de **2025**, identificando automaticamente novos pivôs implantados após 2022 (`novo_pos_ana = True`) e conversões sobre vegetação nativa pós-2021 (`conversao_nativa_pos2021 = True`).

---

## 4. Ambiente e Reprodutibilidade (CUDA 13.2 + Pixi)

Gerenciado via [`pixi.toml`](pixi.toml) (`conda-forge` para stack geoespacial C++ + PyPI `cu132` para PyTorch + cuDNN 9):

```bash
# Instalar ambiente e validar RTX 4060 (Tensor Cores FP16)
pixi install
pixi run check-gpu

# 1. Ingestão vetorial local (Ottobacias Nível 6, ANA 2022, Outorgas Subterrâneas + Superficiais)
pixi run python src/pipeline_pivos.py --step ingest

# 2. Construção do dataset 640x640 (2022) e treinamento YOLOv11l-seg
pixi run dataset
pixi run python src/pipeline_pivos.py --step train --config configs/project_config.yaml --fresh

# 3. Inferência na Bacia do Rio Corrente (2025), Auditoria Hídrica/Fundiária e Pranchas 300 DPI
pixi run python src/pipeline_pivos.py --step infer
pixi run python src/pipeline_pivos.py --step analyze
pixi run python src/pipeline_pivos.py --step maps
```

---

## 5. Limitações Metodológicas Explícitas & Rigor Técnico

- **Abrangência das Outorgas vs. Demanda Exclusiva de Pivôs Centrais**: A vazão outorgada total vigente (`355.348,1 m³/h`) engloba também sistemas de irrigação não-circulares (como gotejamento e microaspersão em fruticultura, especialmente no **Perímetro Irrigado Formoso** na macro sub-bacia `7641`), o que explica parte do excedente outorgado agregado frente à demanda calculada exclusivamente para pivôs centrais.
- **Integração Fundiária SICAR / CEFIR-BA e Hipótese Residual de Condomínio Agrícola**: O módulo 05 cruza cada pivô com os `29.303` imóveis regulares (`AT`/`PE`) dos 11 municípios da bacia (`+100 m` de margem de rio e trava anti-gleba-mãe sobreposta), reclassificando para **`REGULAR_ADUCAO_MESMO_CAR`** os pivôs com outorga vigente na própria matrícula. Ainda assim, nos `46` pivôs classificados com **forte indício de operação sem outorga vinculada à matrícula** (`FORTE_INDICIO_SEM_OUTORGA`), permanece a hipótese residual de transferência hídrica ou arrendamento entre matrículas contíguas pertencentes a um mesmo grupo econômico ou condomínio agrícola — exigindo confirmação documental antes de eventual autuação em campo. Por boas práticas jurídicas e de LGPD, exemplos de códigos CAR em relatórios públicos são apresentados com mascaramento parcial do hash (ex.: `BA-2909307-11E1****CE92`). Consulte também [`docs/hydro_audit_rules.md`](docs/hydro_audit_rules.md).
- **Regras Críticas de Radiometria e Inferência**: Documentadas em [`AGENTS.md`](AGENTS.md) e [`docs/raster_and_yolo.md`](docs/raster_and_yolo.md) (conversão obrigatória `RGB -> BGR` ao passar `np.ndarray` para `YOLO.predict()` e `BOA_ADD_OFFSET = 0.0` nos COGs Sentinel-2 L2A da AWS Earth Search).
