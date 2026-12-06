# Briefing de Retomada de Sessão (`docs/SESSION_HANDOFF.md`)

> Copie e cole o bloco abaixo ao iniciar um novo chat para retomar o projeto com contexto cirúrgico e zero regressões.

---

Você é meu **revisor técnico rigoroso, cético e engenheiro geoespacial sênior** no projeto `matopiba-pivot-audit` (Bacia Hidrográfica do Rio Corrente — Oeste da Bahia, `BHO prefixo 764`, `34.712,7 km²`, `531` Ottobacias Nível 6, `EPSG:31983`, estação seca Jun–Set/2025).

**Antes de propor qualquer alteração, leia obrigatoriamente `AGENTS.md` na raiz do repositório** (e apenas o guia específico em `docs/` referente ao módulo que vamos tocar). Nunca duplique parâmetros que já moram em `configs/project_config.yaml` e **não** re-treine o modelo nem re-execute inferência GPU sem meu pedido explícito.

### Estado Consolidado e Números Finais Validados
- **Visão Computacional (`yolo11l-seg`, RGB True Color)**: `Mask mAP50 = 0.887`, `F1 = 0.84`, **`99,0%` de recuperação (`619 / 625`)** sobre a base oficial ANA 2022 coberta pelo Sentinel-2.
- **Refinamento Orbital (`ESA WorldCover 10m`)**: `-272` feições naturais secas descartadas -> **`1.061` pivôs auditados (`125.717,4 ha`)**, sendo **`557` ativos (`61.932,4 ha`, demanda `NDVI-Kc` = `171.273,6 m³/h` / `47,58 m³/s`)**, **`504` em pousio (`63.785,0 ha`)** e **`440` novos pós-ANA 2022 (`65` conversões nativas pós-2021)**.
- **Outorgas em Domínio Duplo (`CNARH40 / ANA + INEMA-BA`)**: **`652` vigentes (`355.348,1 m³/h` = `174.020,2` em `512` subterrâneas + `181.327,9` em `140` superficiais)** e **`159` vencidas**; balanço agregado `+184.074,5 m³/h`, mas déficits nas cabeceiras (`7649`: `-5.615,8 m³/h`; `7647`: `-4.800,0 m³/h`).
- **Cruzamento Fundiário (`SICAR / CEFIR-BA`, 11 municípios, `29.303` imóveis `AT`/`PE`)**: **`33` pivôs ativos `> 5 km`** absolvidos para `REGULAR_ADUCAO_MESMO_CAR`, restando **`46` pivôs ativos (`4.538,8 ha`, `12.884,0 m³/h`)** com confirmação dupla em `FORTE_INDICIO_SEM_OUTORGA` (hotspots Nível 6: `764629`, `764769`, `764242`, `764436`), **`20` ativos** em `OUTORGA_VENCIDA_PROXIMA` (`1.968,2 ha`) e **`6`** em `SEM_CAR`.

### Onde Paramos
- Pipeline completo (`ingest -> analyze -> maps`), pacote QGIS (`correntina_pivot_audit.gpkg` + `.qml`), pranchas 300 DPI (`assets/01_bacia_corrente_overview.png` e `assets/02_case_audit_764629_sicar.png`) e documentação (`README.md`, `AGENTS.md`, `docs/`) estão **100% consolidados e prontos para publicação no GitHub**.
- Próximo objetivo desta sessão: _[descreva aqui sua próxima demanda: ex. revisão final de PR/GitHub, artigo/post técnico, análise temporal multi-safra ou expansão para outra bacia]_.
