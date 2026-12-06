# Raster, Radiometria & Inferência YOLOv11 (`docs/raster_and_yolo.md`)

> Parâmetros mutáveis (limiares, batch, paths) residem exclusivamente em `configs/project_config.yaml`.

## 1. Convenção de Bandas & AWS Earth Search (`sentinel-2-l2a`)
- Ordem canônica dos VRTs 4 bandas (`EPSG:31983`, `10 m`, `uint16`, `NoData = 0`): `[1: B04 (Red), 2: B03 (Green), 3: B02 (Blue), 4: B08 (NIR)]`.
- Os COGs da coleção `sentinel-2-l2a` na AWS Earth Search já chegam com `BOA_ADD_OFFSET` compensado (`offset = 0.0` tanto em 2022 quanto em 2025). **Nunca subtrair `1000`**.
- **True Color RGB (treino e inferência 1:1)**:
  ```python
  rgb = np.rint((np.clip((raw - 100.0) / 2400.0, 0.0, 1.0) ** (1.0 / 1.8)) * 255.0).astype(np.uint8)
  ```
- **Download-Once**: streaming HTTP puro (`requests`, 8 MiB chunks), validação por `Content-Length` + `rasterio.open` (piso de sanidade `500 KB`, nunca `10 MB`).

## 2. Alinhamento Temporal & Treinamento (`yolo11l-seg`)
- Treino: seca **2022** (`2022-06-01/2022-09-30`) alinhada 1:1 com a base oficial ANA 2022; classe única `0: pivot`.
- Inferência: seca **2025** (`2025-06-01/2025-09-30`).
- Pesos consolidados (`Mask mAP50 = 0.887`, `F1 = 0.84`): descoberta automática em `runs/segment/...` ou `coisas-salvas/yolo11l_correntina_rgb/weights/best.pt`.
- `optimizer="AdamW"` obrigatório (`"auto"` sobrescreve `lr0`).

## 3. Inferência Blindada (`infer_basin`) & `BGR` Trap
- **Regra Crítica**: `YOLO.predict(np.ndarray)` assume OpenCV **BGR**. Sempre passar:
  ```python
  img_bgr = np.ascontiguousarray(rgb[:, :, ::-1])
  ```
- **Varredura guiada pela bacia**: apenas janelas `640x640` (`stride = 480`) que intersectam `ottobacias` (+1 km) via `shapely.prepared.prep` + `STRtree`; prefetch assíncrono (`ThreadPoolExecutor`, 1 handle `rasterio` thread-local por worker).
- **Pós-NMS**: border-aware Spatial NMS (prioriza polígonos inteiros sobre fragmentos de borda de 2 px) + filtros físicos (`area_ha >= 8.0`, `Polsby-Popper >= 0.32` com exceção para pivôs geminados em `"8"` com `area_ha >= 60.0` e `conf >= 0.65`).

## 4. NDVI Físico Pós-Inferência (`compute_ndvi_from_raw_s2_bands`)
- Constrói VRTs dedicados em `uint16` para `*_B08.tif` e `*_B04.tif` (`EPSG:31983`, `10 m`, `NoData = 0`).
- Fórmula em `float32` ignorando `0`: `ndvi = np.clip((b08 - b04) / (b08 + b04 + 1e-6), -1.0, 1.0)`.
- Classificação operacional: `ATIVO_IRRIGANDO` se `ndvi_mean >= 0.32` ou `ndvi_p75 >= 0.42`; senão `INATIVO_POUSIO`.
