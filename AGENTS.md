# AGENTS.md — Memória Arquitetural (`matopiba-pivot-audit`)

> Single Source of Truth de parâmetros e caminhos: [`configs/project_config.yaml`](configs/project_config.yaml).

## 1. Contexto & Estado Consolidado
- **Escopo**: Auditoria hidro-agrícola e fundiária de pivôs centrais na Bacia Hidrográfica do Rio Corrente (`BHO prefixo 764`, `34.712,7 km²`, `531` Ottobacias Nível 6, `EPSG:31983`, estação seca Jun–Set/2025).
- **Estado Validado (NÃO refazer sem pedido explícito)**:
  - Modelo `yolo11l-seg` (`best.pt`) **já treinado** (`Mask mAP50 = 0.887`, `F1 = 0.84`, **`99,0%`** de recuperação sobre ANA 2022).
  - Inferência 2025 e auditoria final (`CNARH40 + INEMA-BA + ESA WorldCover 10m + SICAR 11 municípios`) **já consolidadas** em `data/outputs/correntina_pivot_audit.gpkg` e pranchas 300 DPI em `assets/`.
  - **Proibido** re-treinar ou re-executar inferência GPU sem solicitação explícita do usuário.

## 2. Ambiente & Execução
- Execução exclusiva via `pixi run` (Python `3.12`, CUDA `13.2` / `cu132`, NVIDIA RTX 4060 `8 GB VRAM`).
- Comandos principais: `pixi run ingest`, `pixi run analyze`, `pixi run maps`, `pixi run check-gpu`.

## 3. Invariantes Críticas & Anti-Patterns Empíricos (Proibido Repetir)
1. **Ultralytics `BGR` Trap**: `model.predict(np.ndarray)` assume formato OpenCV **BGR** e inverte os canais `0 <-> 2` internamente. SEMPRE converter `RGB -> BGR` (`np.ascontiguousarray(img_rgb[:, :, ::-1])`) ao passar arrays em memória (esquecer isso derruba o recall de `99%` para `29%`).
2. **Radiometria & Bandas YOLO**: YOLOv11 usa estritamente **RGB True Color** (`B04, B03, B02`) com stretch `[100, 2500]` + `gamma 1/1.8`. Proibido Falsa-Cor (NIR no canal R destrói priors COCO). `B08` (NIR) é exclusivo para NDVI físico pós-inferência.
3. **Zero Offset Extra na AWS Earth Search**: COGs `sentinel-2-l2a` na AWS já compensam o `BOA_ADD_OFFSET` (`offset = 0.0` em 2022 e 2025). Proibido subtrair `1000` (estoura sombras e infla NDVI para `> 0.82`).
4. **I/O Raster Local**: Proibido `/vsicurl/` ou `odc.stac.load` remoto. Sempre download HTTP local completo validado por `Content-Length` + `rasterio.open` (sem piso fixo de 10 MB; tiles de borda de órbita como `23LKE` têm `~6 MB` reais).
5. **Ultralytics Optimizer**: Proibido `optimizer="auto"` (ignora `lr0`); fixar `AdamW`.
6. **Topologia Vetorial & Invariante `1:1`**: Proibido `unary_union` cego em pivôs (funde pivôs tangentes em `"8"` e reprova circularidade). No join com `SICAR`, manter obrigatoriamente `assert len(out) == len(in)` e regra anti-gleba-mãe sobreposta.
7. **Semântica Hídrica, Cartográfica & LGPD**: Pivôs `INATIVO_POUSIO` têm demanda `0` — nunca somá-los em áreas críticas de conflito nem pintá-los de vermelho nos mapas. Mascarar hashes de `cod_imovel` (`LGPD`, ex.: `BA-2909307-11E1****CE92`) em saídas públicas.

## 4. Progressive Disclosure (Quando Ler `docs/`)
- **STAC, VRTs, radiometria, treino ou inferência YOLO** -> ler [`docs/raster_and_yolo.md`](docs/raster_and_yolo.md).
- **BHO, deduplicação ANA, filtro jurídico de outorgas, WorldCover ou SICAR** -> ler [`docs/hydro_audit_rules.md`](docs/hydro_audit_rules.md).
- **Mapas `matplotlib`, `.gpkg` final ou estilos `.qml` do QGIS** -> ler [`docs/qgis_and_maps.md`](docs/qgis_and_maps.md).
- **Retomada em novo chat externo** -> copiar [`docs/SESSION_HANDOFF.md`](docs/SESSION_HANDOFF.md).
