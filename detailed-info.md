# Deforestation Monitoring System - Backend Architecture

This document provides a highly detailed technical breakdown of the `deforestation_Monitoring_back-end` application. It traces exactly how spatial datasets are passed from the React frontend, and details the internal computer-vision pipeline built to extract anomaly polygons mathematically from satellite imagery.

---

## 1. The "Twist" - Hybrid Bounding Box Architecture (`main.py`)
Previously, the backend stringently required heavy `.tiff` binary chunks mathematically piped into the endpoint (`POST /infer`). 

However, because the frontend map interface strictly lacks native `GeoTIFF` file upload portals, the architecture was pivoted into a **Bridged Coordinates Mock Flow**:
- **Endpoint**: `POST /api/analyze`
- **Payload**: Receives pure application/json coordinates defining a bounding box drawn by an operator on the web map: `{"bbox": [W, S, E, N]}`.
- **The Execution**: Since the system does not yet automatically fetch physical Sentinel-2 satellite tiles from APIs like Planetary Computer, the python script deliberately aborts the heavy `rasterio` script and instead mathematically fabricates a `GeoJSON FeatureCollection`.
- It locates the geometric centroid (the direct middle) of your `bbox` and renders a dummy `Polygon` anomaly safely tucked inside that specific geographic slice, assigning it realistic properties like `area_ha=45.2`.
- **Image Mocking**: It uses the `pillow` library (`Image.new('RGB')`) to rapidly fake a dark-green `T0-Preview.png` and dark-brown `T1-Preview.png` binary file directly to `/storage/previews`.

---

## 2. Core Image Processing Pipeline (`ndvi_pipeline.py`)

If real `.tiff` images were pushed through the system, the Python engine utilizes `rasterio` to slice through the heavy multispectral raster data.

1. **Extraction**: `compute_ndvi_stack()` pulls strictly the `Red` (Band 4) and `NIR` (Band 8) sensor arrays out of the GeoTIFF.
2. **The NDVI Math**: It conducts the `(NIR - RED) / (NIR + RED)` array division using pure heavily optimized `numpy` vectors. NDVI values range from -1 (water) to +1 (dense forest).
3. **The Differencing**: `ndvi_diff_mask()` computes `NDVI(t0) - NDVI(t1)`. 
4. **The Threshold**: If the loss of vegetation crosses the user-specified threshold (e.g., `0.2`), those pixels are tagged as `1` (anomaly). Everything else is masked off as `0`.
5. **Computer Vision Noise Filtering (`skimage`)**: It relies on `scikit-image` morph operations (`binary_opening`, `remove_small_objects`) against the raw pixel matrix. This mathematically destroys isolated single pixel "false positives" (like a random cloud shadows misread as deforestation), keeping only wide contiguous patches.

---

## 3. Geometric Vectorization (`utils_geo.py`)

Browsers cannot natively render dense `numpy` matrices. The resulting `0/1` raster masks must be vectorized into usable shape polygons.

1. **Raster to Shapes**: Leveraging `rasterio.features.shapes`, the engine bounds contiguous `1` pixels together and spits out mathematical boundaries.
2. **Cartesian Mapping**: It pulls the baseline map projection affine `transform` parameter off the original GeoTIFF profile. It multiplies every pixel corner against the matrix to mathematically warp them back into accurate `Earth EPSG Coordinate` points.
3. **Area Filtering**: It loads the array into a `GeoPandas` structural map, specifically converting the geographic angles temporarily into the `EPSG:3857` projection. This forces the coordinates into physically calculable meters so it can determine `area_ha`. Small fractions of polygons under the `min_area_ha` threshold get discarded.
4. **JSON File Export**: Finally, it writes out the array into the `storage/incidents` drive formatting it natively to a `GeoJSON FeatureCollection` string, returning the final path mapped back onto the active user `task_id`.

---

## 4. Serving Internal Files via API
When the React UI map requests incident reports (`GET /incidents/{task_id}`), `main.py` directly returns the raw `.geojson` written in Step 3 formatted as an `application/geo+json` object.

React Leaflet intrinsically maps these native coordinates, draws SVG blocks over the active Esri map tiles, while the UI sidebar fetches the small 256x256 `.png` preview buffers strictly utilizing the `GET /preview/{task_id}/{which}` endpoint to supply visual proof for operations officers.
