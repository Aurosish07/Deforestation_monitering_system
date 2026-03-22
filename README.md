# Deforestation Monitoring Backend (NDVI-diff Pipeline)

This project provides a FastAPI-based backend for detecting deforestation by analyzing two satellite images (GeoTIFFs) of the same area taken at different times. It uses an NDVI-differencing pipeline to identify regions that have undergone significant vegetation loss.

## How It Works

The core of the application is the **NDVI-diff Pipeline**, which performs the following steps:

1. **NDVI Calculation (`ndvi_pipeline.py`)**: For both the "before" (t0) and "after" (t1) images, the Normalized Difference Vegetation Index (NDVI) is computed using the Red and Near-Infrared (NIR) bands.  
   *Formula:* `(NIR - RED) / (NIR + RED + eps)`
2. **Difference Masking**: The simple difference `NDVI_t0 - NDVI_t1` is computed. Areas where this difference is positive and exceeds a user-defined `threshold` (default `0.2`) indicate potential vegetation loss or deforestation.
3. **Post-processing**: The resulting binary mask is cleaned up using morphological operations provided by `scikit-image`:
   - Small isolated noise pixels are removed (`min_area_pixels`).
   - Binary opening (erosion followed by dilation) is applied to smooth out the edges of the detected patches.
4. **Polygonization (`utils_geo.py`)**: The cleaned raster mask is converted into vector polygons using `rasterio.features.shapes`.
5. **Filtering by Area**: The polygons are projected to a metric CRS (temporarily to EPSG:3857) to calculate area in hectares. Polygons smaller than the `min_area_ha` threshold (default `0.01` ha) are filtered out to avoid reporting tiny insignificant changes.
6. **GeoJSON Generation**: The final valid polygons are saved as a `.geojson` file that can be displayed on frontend web maps (e.g., Leaflet or Mapbox).

## Project Structure

- `back-end/app/main.py`: The FastAPI application. It exposes the REST endpoints, manages background tasks for asynchronous inferencing, and provides endpoints to download previews and GeoJSON results.
- `back-end/app/ndvi_pipeline.py`: Contains the computer vision and raster processing logic using `numpy`, `rasterio`, and `skimage`.
- `back-end/app/utils_geo.py`: Handles vector (polygon) operations, converting raster masks to `GeoDataFrame` objects using `geopandas` and `shapely`.
- `back-end/app/requirement.txt`: The Python dependencies required to run the project.

## Troubleshooting: "Error loading ASGI app. could not import module 'main'"

If you encountered this error while trying to run the app, it is because `uvicorn` was likely executed from the root directory instead of the folder where `main.py` is located. 

**To run the app correctly:**

1. Navigate directly to the `app` directory:
   ```bash
   cd back-end/app
   ```
2. Activate your virtual environment (if you are using `.venv1` at the root):
   ```bash
   source ../../.venv1/bin/activate
   ```
3. Run `uvicorn`:
   ```bash
   uvicorn main:app --reload --host 0.0.0.0 --port 8000
   ```
   *(Alternatively, simply run `python main.py` while inside the `app` folder, as it uses `uvicorn.run` programmatically).*

## API Endpoints

- **`POST /api/analyze`**: 
  - Submits a spatial bounding box analysis request to dynamically locate deforestation zones.
  - **Body Format (JSON)**: `{"bbox": [W, S, E, N], "date_t0": "YYYY-MM-DD", "date_t1": "YYYY-MM-DD", "threshold": 0.2}`
  - **Returns**: A JSON response with a `task_id` that you can use to poll the status.
  - *(Note: Legacy `POST /infer` endpoint is deprecated to fulfill strict constraints blocking manual GeoTIFF uploads.)*
- **`GET /task/{task_id}`**: 
  - Returns the JSON status of the task (`queued`, `processing`, `done`, or `error`), along with elapsed runtime and the number of incidents detected.
- **`GET /incidents/{task_id}`**: 
  - Downloads the generated `.geojson` file containing the physical anomaly polygons of detected deforestation for the exact map boundaries requested.
- **`GET /preview/{task_id}/{which}`**: 
  - Retrieves a scaled RGB base-64/PNG preview of the simulated TIFF arrays. `which` should be either `t0` or `t1`.
