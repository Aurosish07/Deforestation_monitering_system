# Deforestation Monitoring Backend: Detailed Codebase Info

This document provides an in-depth, file-by-file explanation of the deforestation monitoring backend. It details exactly how the ASGI backend operates, how the computer vision pipeline isolates deforestation, and how raster data is vectorized.

---

## 1. `back-end/app/main.py`
This is the core entry point of the FastAPI application. It wires together the routes, the background task worker, and handles all file I/O operations (uploading TIFFs, serving GeoJSONs).

### **Key Components and Storage**
- **Paths Setup**: The app automatically sets up a storage folder structure:
  - `storage/inputs`: For raw `.tif` files uploaded by users.
  - `storage/previews`: For downscaled RGB previews of the TIFF files (`.png`).
  - `storage/incidents`: For the final vectorized `.geojson` files that map out deforestation.
- **`INCIDENT_INDEX`**: A simple in-memory dictionary acting as a database to track the lifecycle of each inferencing task (`queued`, `processing`, `done`, `error`).

### **Core Functions**
- **`save_preview_png(tif_path, out_png, red_idx, green_idx, blue_idx, scale)`**
  Extracts the RGB bands from a GeoTIFF (georeferanced raster data) and writes a highly compressed `.png` file. It applies a **percentile stretch (2-98%)** so the raw sensor float values are normalized to `uint8` 0-255 format without looking washed out.
- **`run_ndvi_workflow(task_id, tif_t0, tif_t1, threshold, min_area_ha)`**
  This is the worker function dispatched in the background to execute the heavy lifting without blocking the API:
  1. Computes NDVI for both the before (`t0`) and after (`t1`) images.
  2. Submits the two NDVI arrays to the diff mask function.
  3. Morphologically cleans the difference array to remove noise.
  4. Vectorizes the matrix coordinates into physical geographic polygons.
  5. Finally, generates the RGB preview miniatures, writes the GeoJSON file into storage, and updates the task status to `done` in the `INCIDENT_INDEX`.

### **API Endpoints**
- **`POST /infer`**: Creates a unique `uuid` for the job. Validates and saves the stream of `t0` and `t1` files onto the server disk. Submits `run_ndvi_workflow` via `BackgroundTasks` and returns `{ "task_id": uid, "status": "queued" }`.
- **`GET /task/{task_id}`**: Fast endpoint to poll current task status.
- **`GET /incidents/{task_id}`**: Retrieves the generated `.geojson` results bounding the deforested region. Returned via `FileResponse`.
- **`GET /preview/{task_id}/{which}`**: Dynamically serves the generated `.png` previews for either "before" (`t0`) or "after" (`t1`).

---

## 2. `back-end/app/ndvi_pipeline.py`
This file is the "Computer Vision" and "Raster logic" engine of the project. Built using **NumPy**, **rasterio**, and **scikit-image**, it computes exactly *where* foliage has disappeared.

### **Core Functions**
- **`read_band(tif_path, band_index)`**
  Reads a single GeoTIFF semantic band safely as floating point.
- **`compute_ndvi_stack(tif_path, red_idx=4, nir_idx=8)`**
  By default, uses Sentinel-2 conventions (Red = band 4, Near-Infrared = band 8) to read the bands simultaneously.
- **`compute_ndvi_from_bands(nir, red, eps)`**
  Executes the canonical global remote sensing formula: `(NIR - RED) / (NIR + RED + ε)`. Calculates a vegetation index float range normalized between -1.0 to 1.0. 
- **`ndvi_diff_mask(ndvi0, ndvi1, method, threshold)`**
  Calculates `ΔNDVI = NDVI0(before) - NDVI1(after)`. A net positive difference implies vegetation was lost. Allows two approaches:
  1. `fixed`: Directly binarizes regions where the difference exceeds a certain float (e.g. `0.2`).
  2. `otsu`: Uses Otsu's optimal clustering strictly on the positive differences to dynamically assign a threshold distinguishing tree-felling vs trivial seasonal variance.
- **`postprocess_mask(binary_mask, min_area_pixels, open_radius)`**
  Raw threshold masks are incredibly noisy. This fixes it:
  1. `morphology.remove_small_objects`: Deletes tiny disconnected specks less than 64 pixels large (salt noise).
  2. `morphology.binary_opening`: Uses a morphological disk operation (erosion immediately followed by dilation). This eliminates thin wire-like artifacts (like sensor misalignment) and smooths out the jagged edges of real clearcutting.

---

## 3. `back-end/app/utils_geo.py`
This module acts as the converter between pixel grids (rasters) and physical Earth coordinates (vectors). Built upon **GeoPandas**, **shapely**, and **rasterio.features**.

### **Core Functions**
- **`raster_mask_to_polygons(mask_arr, transform, crs, min_area_ha)`**
  1. Uses `rasterio.features.shapes` to computationally trace the outer edges of binary pixel clusters (value = `1`) out of the array grid.
  2. Uses the affine `transform` parameter to project pixel row/col boundaries into proper Earth coordinates natively mapped to the image CRS.
  3. Uses `shapely.geometry.shape` to instantiate spatial Polygons.
  4. Temporarily reprojects the geographical CRS to **EPSG:3857** (Web Mercator). This allows for calculating the explicit size of the traced polygon in square meters.
  5. The square meters are converted into hectares. All objects structurally smaller than `min_area_ha` are deleted. Outputs a clean `GeoDataFrame`.
- **`save_geojson(gdf, out_path, props)`**
  Appends any extra attributes (like timestamps or what threshold was applied) to the shape definitions, and leverages `GeoPandas.to_file()` to dump the dataset as standard geojsons.

---

## 4. `back-end/app/requirement.txt`
This dependencies file reflects an intensive geoprocessing stack:
- **`rasterio`**: To read/write GeoTiffs.
- **`geopandas` / `shapely`**: For geospatial vector formatting and measuring.
- **`scikit-image`**: For Otsu thresholding and advanced pixel-based morphological cleaning.
- **`fastapi` / `uvicorn`**: High-performance HTTP routing layer for asynchronous web APIs. 
- **`numpy`**: For heavy matrix array manipulations (speeding up image arithmetic like NDVI rendering).
