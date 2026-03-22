# Deforestation Monitoring Backend (NDVI-diff Pipeline)

This project provides a FastAPI-based backend for detecting deforestation using satellite imagery analysis. The system fetches real-time Sentinel-2 imagery from Planetary Computer, applies an NDVI-differencing pipeline, and returns vector polygons representing deforestation events detected between two time periods.

## System Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│  FRONTEND (React + Leaflet)                                     │
│  - Draw bbox on map                                             │
│  - Submit POST /api/analyze with coordinates                   │
│  - Poll GET /task/{task_id} for status                         │
│  - Display results in severity-colored map                     │
└────────────────────────┬────────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────────┐
│  FASTAPI BACKEND (main.py)                                      │
│  - RESTful endpoints (analyze, task status, incidents)          │
│  - Background task queue (async processing)                    │
│  - Task state management & persistence                         │
└────────────────────────┬────────────────────────────────────────┘
                         │
        ┌────────────────┼────────────────┐
        ▼                ▼                ▼
   ┌─────────┐    ┌──────────────┐   ┌──────────────┐
   │ Satellite│   │ NDVI Pipeline│   │ Polygonize & │
   │ Fetch    │   │ Computation  │   │ Filter Logic │
   │(sat_fetch│   │(ndvi_        │   │(utils_geo.py)│
   │.py)      │   │pipeline.py)  │   │              │
   └─────────┘    └──────────────┘   └──────────────┘
        │
        ▼
┌─────────────────────────────────────────────────────────────────┐
│  EXTERNAL SERVICES                                              │
│  - Planetary Computer STAC: Real-time Sentinel-2 L2A imagery   │
│  - Earth Search Provider: Sentinel-2 catalog discovery         │
│  - Google Gemini API (optional): AI-generated analysis summaries│
└─────────────────────────────────────────────────────────────────┘
```

## How It Works

### End-to-End Workflow

1. **User Action**: Frontend user draws a bounding box on an interactive map and selects two dates (t0 = baseline, t1 = current).

2. **Request Submission**: `POST /api/analyze` with JSON payload:
   ```json
   {
     "bbox": [west, south, east, north],
     "date_t0": "2024-01-01",
     "date_t1": "2024-12-31",
     "threshold": 0.2
   }
   ```

3. **Task Queuing**: Backend assigns a unique `task_id` and queues the analysis as a background task. Returns immediately to frontend.

4. **Satellite Fetch** (`satellite_fetch.py`):
   - Queries Planetary Computer STAC API for Sentinel-2 L2A imagery
   - Filters by date range, cloud cover (<30%), and spatial bbox
   - **Retry Logic**: Attempts up to 3 times with exponential backoff (+2s per attempt) to handle temporary connection failures
   - Fetches Red (B04) and NIR (B08) bands, reprojects to compatible CRS
   - Clips all bands to exact bbox geometry
   - Returns GeoTIFFs suitable for NDVI computation

5. **NDVI Calculation** (`ndvi_pipeline.py`):
   - For both t0 and t1 satellite images, computes Normalized Difference Vegetation Index:
     - *Formula:* `NDVI = (NIR - RED) / (NIR + RED + ε)` where ε prevents division by zero
     - Results in raster values in range [-1, 1], where positive indicates vegetation

6. **Difference Masking & Thresholding**:
   - Computes raster difference: `change = NDVI_t0 - NDVI_t1`
   - Areas with positive change > `threshold` (default 0.2) indicate vegetation loss → potential deforestation
   - **Adaptive Fallback**: If fixed threshold yields zero incidents, automatically applies Otsu's adaptive thresholding to find optimal threshold that maximizes variance between foreground/background

7. **Post-processing** (`ndvi_pipeline.py`):
   - **Morphological Cleaning**: 
     - Applies binary opening (erosion → dilation) to remove noise and smooth edges
     - Dynamically calculates `min_area_pixels = max(4, int(height*width*0.0015))` (0.15% of total image pixels)
   - **Raster Area Estimation**: Sums all pixels in deforestation mask, converts to hectares
   - Returns `total_loss_ha` even if polygon filtering excludes small incidents

8. **Polygonization & Vector Conversion** (`utils_geo.py`):
   - Converts binary raster mask to vector polygons using `rasterio.features.shapes()`
   - Reprojects polygons to metric CRS (EPSG:3857) to calculate per-polygon areas in hectares
   - Filters out polygons smaller than `min_area_ha` threshold (default 0.01 ha)
   - Calculates **Severity Classification**:
     - **Critical**: > 20 ha (red)
     - **High**: 10–20 ha (orange)
     - **Medium**: 2–10 ha (yellow)
     - **Low**: < 2 ha (green)

9. **Result Storage**:
   - Saves GeoJSON with polygon geometries and attributes (area_ha, severity level)
   - Stores metadata: original request params, timestamps, incident count
   - Generates RGB preview PNGs (T0 and T1) for visual inspection

10. **Frontend Polling & Display**:
    - Frontend polls `GET /task/{task_id}` every 2–3 seconds
    - Once status = "done", fetches `GET /incidents/{task_id}` for full GeoJSON
    - Renders polygons color-coded by severity on interactive Leaflet map
    - **Analysis Page** (`/app/analysis`): Displays summary statistics (critical/high/medium/low counts) and optional Gemini AI-generated risk analysis

### Core Processing Steps

1. **NDVI Calculation**: For both the "before" (t0) and "after" (t1) images, the Normalized Difference Vegetation Index (NDVI) is computed using the Red and Near-Infrared (NIR) bands.  
   *Formula:* `(NIR - RED) / (NIR + RED + eps)`

2. **Difference Masking**: The difference `NDVI_t0 - NDVI_t1` reveals areas where vegetation decreased. Threshold-based masking identifies pixels exceeding the sensitivity threshold.

3. **Adaptive Thresholding Fallback**: If the fixed threshold finds no deforestation, the system automatically applies Otsu's method to discover an optimal threshold that maximizes the separation between deforested and non-deforested areas.

4. **Post-processing**: The resulting binary mask is cleaned using morphological operations:
   - Small isolated noise pixels are removed (dynamic `min_area_pixels` based on image size)
   - Binary opening smooths edges and removes small artifacts
   - Pixels are counted and converted to hectare estimates

5. **Polygonization**: The cleaned raster mask is converted to vector polygons using `rasterio.features.shapes()`.

6. **Filtering & Classification**: Polygons are projected to metric CRS (EPSG:3857) to calculate areas in hectares. Each polygon is classified by severity level (critical/high/medium/low) based on area thresholds.

7. **GeoJSON Export**: Final valid polygons and metadata are saved as GeoJSON for interactive map display.

## Project Structure

```
back-end/
├── app/
│   ├── main.py                 # FastAPI REST API, background task orchestration, endpoint handlers
│   ├── satellite_fetch.py       # Planetary Computer STAC API integration, Sentinel-2 discovery & download
│   ├── ndvi_pipeline.py         # NDVI calculation, raster processing, morphological operations
│   ├── utils_geo.py             # Vector conversion, polygonization, area calculations, severity classification
│   ├── requirement.txt          # Python dependencies
│   └── .venv/                   # Virtual environment (activate before running)
├── detailed-info.md             # Low-level algorithm explanations
└── README.md (this file)
```

### File Descriptions

| File                 | Purpose                                                                                                                                                                                                                                                                                                                                                                                  |
| -------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `main.py`            | **FastAPI Application**<br/>- Defines REST endpoints: `POST /api/analyze`, `GET /task/{id}`, `GET /incidents/{id}`, `GET /preview/{id}/{which}`<br/>- Manages background task execution<br/>- Returns task status, summary statistics, and polygon results<br/>- Handles CORS for frontend integration                                                                                   |
| `satellite_fetch.py` | **Satellite Data Acquisition**<br/>- Queries Planetary Computer STAC API for Sentinel-2 L2A imagery<br/>- Implements 3x retry logic with exponential backoff<br/>- Filters by date range, cloud cover threshold, spatial bounds<br/>- Fetches Red (B04) and NIR (B08) bands<br/>- Returns clipped GeoTIFFs ready for NDVI computation                                                    |
| `ndvi_pipeline.py`   | **Core Geospatial Processing**<br/>- `compute_ndvi_from_separate_bands()`: Computes NDVI from Red+NIR<br/>- `ndvi_diff_mask()`: Calculates change mask with threshold<br/>- `postprocess_mask()`: Applies morphological cleaning, dynamic min_area_pixels<br/>- `otsu_threshold_mask()`: Adaptive thresholding fallback<br/>- Returns binary deforestation mask and raster area estimate |
| `utils_geo.py`       | **Vector Operations & Severity Classification**<br/>- `raster_mask_to_polygons()`: Converts raster mask to GeoDataFrame<br/>- Calculates per-polygon areas in hectares (via EPSG:3857 projection)<br/>- Filters polygons by `min_area_ha`<br/>- Classifies severity: critical (>20 ha), high (10–20 ha), medium (2–10 ha), low (<2 ha)<br/>- Returns GeoJSON with geometry + attributes  |
| `requirement.txt`    | Python package dependencies (FastAPI, Uvicorn, Rasterio, GeoPandas, etc.)                                                                                                                                                                                                                                                                                                                |

## Setup & Installation

### Prerequisites
- Python 3.10+
- Virtual environment manager (venv, conda, or poetry)
- ~500 MB disk space for dependencies and temporary satellite imagery

### Install Dependencies

1. **Navigate to the app directory:**
   ```bash
   cd back-end/app
   ```

2. **Create a virtual environment:**
   ```bash
   python -m venv .venv
   ```

3. **Activate the environment:**
   - **Linux/macOS:**
     ```bash
     source .venv/bin/activate
     ```
   - **Windows:**
     ```cmd
     .venv\Scripts\activate
     ```

4. **Install dependencies:**
   ```bash
   pip install -r requirement.txt
   ```

---

## Running the Application

### Option 1: Using `python main.py` (Recommended)
Main.py includes pre-configured Uvicorn settings:
```bash
cd back-end/app
source .venv/bin/activate  # or equivalent for your OS
python main.py
```

The API will start on **`http://127.0.0.1:8000`** with hot-reload enabled in development.

### Option 2: Using `uvicorn` directly
```bash
cd back-end/app
source .venv/bin/activate
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

### Access Documentation
Once running, visit:
- **Interactive API docs**: http://127.0.0.1:8000/docs
- **Alternative docs**: http://127.0.0.1:8000/redoc

---

## Troubleshooting

### Error: "Error loading ASGI app. could not import module 'main'"
- **Cause**: `uvicorn` executed from wrong directory
- **Solution**: Ensure you're in the `back-end/app` folder where `main.py` resides

### Error: "ModuleNotFoundError: No module named 'rasterio'"
- **Cause**: Virtual environment not activated or dependencies not installed
- **Solution**: 
  ```bash
  source .venv/bin/activate
  pip install -r requirement.txt
  ```

### Satellite Fetch Fails (Planetary Computer 503/Connection Error)
- **Cause**: Temporary outage or network issue
- **Solution**: The backend automatically retries 3 times with exponential backoff. If still failing:
  - Check internet connection
  - Verify bbox coordinates are in valid WGS84 range: [-180, -90] to [180, 90]
  - Try a different date range (older imagery may have higher cloud cover)

### Analysis Returns Zero Incidents
- **Cause 1**: Threshold too sensitive (default 0.2 is aggressive)
- **Solution 1**: Increase threshold in request (e.g., 0.3 or 0.4)
- **Cause 2**: Vegetation change not significant enough
- **Solution 2**: Widen date range (date_t1 - date_t0 > 6 months recommended)
- **Cause 3**: Image too small, cloud covered, or no vegetation
- **Solution 3**: Adaptive Otsu fallback automatically activates; check backend logs for "Using Otsu threshold"

### Slow Analysis (>60 seconds)
- **Cause 1**: Large bounding box (>1 degree²)
- **Cause 2**: Planetary Computer under load
- **Solution**: Reduce bbox size or split into multiple requests

---

## Configuration

### Request Parameters Tuning

| Parameter                | Default  | Recommended Range          | Notes                                                  |
| ------------------------ | -------- | -------------------------- | ------------------------------------------------------ |
| `threshold`              | 0.2      | 0.1–0.4                    | Lower = more sensitive, higher = fewer false positives |
| `min_area_ha` (internal) | 0.01     | –                          | Polygons smaller than this are filtered                |
| `date_t0`                | –        | 6–12 months before date_t1 | Longer periods capture seasonal changes                |
| `date_t1`                | –        | Recent date                | Use current date for near-real-time monitoring         |
| bbox size                | variable | < 1 degree²                | Larger areas take longer; try < 0.5° for fast results  |

### Environment Variables (Optional)
Currently, the backend doesn't require external API keys. Frontend integration accepts optional `VITE_GEMINI_API_KEY` for AI-powered analysis summaries (handled by client-side code).

---

## Integration with Frontend

The backend API is designed to work seamlessly with the React frontend:

### Frontend Workflow
1. User draws bbox on map in React component
2. Frontend sends `POST /api/analyze` with coordinates and dates
3. Frontend polls `GET /task/{task_id}` every 2–3 seconds
4. On completion (status = "done"), fetches `GET /incidents/{task_id}`
5. Renders polygons on Leaflet map with severity-based colors
6. Optional: Frontend calls Gemini API for AI risk summaries (client-side, no backend change)

### CORS Configuration
Backend is configured with CORS enabled for localhost and typical dev/prod domains. If frontend is on different origin, ensure CORS headers are returned.

---

## Performance Metrics

Typical execution times (for ~0.3° × 0.3° area):

| Stage            | Duration   | Notes                                        |
| ---------------- | ---------- | -------------------------------------------- |
| Satellite Fetch  | 10–20s     | Includes Planetary Computer query + download |
| NDVI Computation | 3–5s       | Raster math                                  |
| Polygonization   | 2–4s       | Morphological cleaning + vector conversion   |
| **Total**        | **15–30s** | Varies by image size and retry attempts      |

---

## Data Storage

Analysis results are persisted in the `storage/` directory:

```
storage/
├── inputs/          # Downloaded satellite bands (GeoTIFFs)
├── previews/        # RGB preview PNG images (t0 and t1)
└── incidents/       # Generated GeoJSON results + metadata
```

Each task creates:
- `{task_id}_t0.tif` and `{task_id}_t1.tif` (input bands)
- `{task_id}_t0_preview.png` and `{task_id}_t1_preview.png` (RGB visualizations)
- `{task_id}_incidents.geojson` (vector polygons)
- `{task_id}_meta.json` (request parameters + execution log)

## API Endpoints

### 1. `POST /api/analyze` – Submit Analysis Request
Queues a deforestation analysis task for a specified bounding box and date range.

**Request Body:**
```json
{
  "bbox": [west, south, east, north],
  "date_t0": "2024-01-01",
  "date_t1": "2024-12-31",
  "threshold": 0.2
}
```

**Parameters:**
- `bbox`: List of [W, S, E, N] coordinates in WGS84 (EPSG:4326)
- `date_t0`: Start date (ISO format) for baseline satellite image
- `date_t1`: End date (ISO format) for comparison satellite image
- `threshold`: NDVI difference threshold (0–1 range, default 0.2); identifies areas with >0.2 vegetation loss

**Response:**
```json
{
  "task_id": "abc123def456",
  "status": "queued",
  "message": "Analysis task queued successfully"
}
```

---

### 2. `GET /task/{task_id}` – Poll Task Status
Returns the current status and progress of a submitted analysis task.

**Response (while processing):**
```json
{
  "task_id": "abc123def456",
  "status": "processing",
  "stage": "Fetching satellite imagery - attempt 1/3",
  "start_time": "2024-12-15T10:30:00Z",
  "elapsed_time_seconds": 5.2
}
```

**Response (completed):**
```json
{
  "task_id": "abc123def456",
  "status": "done",
  "message": "Analysis completed successfully",
  "summary": {
    "total_loss_ha": 6.4,
    "incident_count": 54,
    "critical_count": 2,
    "high_count": 5,
    "medium_count": 15,
    "low_count": 32
  },
  "elapsed_time_seconds": 45.8,
  "success": true
}
```

**Status Values:**
- `queued`: Waiting for execution
- `processing`: Currently running satellite fetch, NDVI computation, or polygonization
- `done`: Completed successfully; results available via `/incidents/{task_id}`
- `error`: Failed; check error message for details

---

### 3. `GET /incidents/{task_id}` – Retrieve GeoJSON Results
Downloads the final deforestation polygons as GeoJSON with geometric and metadata attributes.

**Response:**
```json
{
  "type": "FeatureCollection",
  "features": [
    {
      "type": "Feature",
      "geometry": { "type": "Polygon", "coordinates": [...] },
      "properties": {
        "area_ha": 2.5,
        "severity": "medium",
        "ndvi_change": -0.35
      }
    },
    ...
  ]
}
```

**Feature Properties:**
- `area_ha`: Polygon area in hectares
- `severity`: Classification level (critical, high, medium, low)
- `ndvi_change`: Mean NDVI difference for pixels in polygon

---

### 4. `GET /preview/{task_id}/{which}` – RGB Preview Images
Retrieves a PNG preview image of the satellite data for visual inspection.

**Parameters:**
- `task_id`: Analysis task identifier
- `which`: Either `t0` (baseline) or `t1` (current) image

**Response:** PNG image (base64-encoded in HTTP response)

---

## Key Features

### Automatic Retry Logic
- Satellite fetch attempts 3 times with exponential backoff (+2 seconds per retry)
- Handles temporary connection failures from Planetary Computer gracefully
- Logs retry attempts in task status for transparency

### Adaptive Thresholding
- If the fixed threshold finds zero deforestation, automatically applies Otsu's method
- Otsu's method computes optimal threshold maximizing variance between foreground/background
- Ensures meaningful results even when vegetation loss is subtle or uniform

### Dynamic Sensitivity Tuning
- Calculates `min_area_pixels` as 0.15% of image dimensions instead of fixed value
- Smaller AoIs (e.g., 100×110 px) properly detect small incidents
- Larger AoIs filter out irrelevant noise effectively

### Severity Classification
- **Critical** (red): > 20 ha — severe deforestation hotspot
- **High** (orange): 10–20 ha — significant loss
- **Medium** (yellow): 2–10 ha — noteworthy change
- **Low** (green): < 2 ha — minor vegetation loss

### Raster Area Fallback
- Total loss (`total_loss_ha`) computed from raster pixel count
- Independent of polygon filtering, ensures loss estimates never show zero
- Useful for very fragmented deforestation or low-threshold detections

---

## Dependencies

### Core Libraries

| Package              | Version  | Purpose                                             |
| -------------------- | -------- | --------------------------------------------------- |
| `fastapi`            | ≥0.104.0 | REST API framework                                  |
| `uvicorn`            | ≥0.24.0  | ASGI server                                         |
| `rasterio`           | ≥1.3.0   | GeoTIFF I/O and raster processing                   |
| `geopandas`          | ≥0.14.0  | Vector data manipulation (GeoDataFrame, polygons)   |
| `shapely`            | ≥2.0.0   | Geometric operations (polygon creation, projection) |
| `scikit-image`       | ≥0.22.0  | Morphological operations, Otsu thresholding         |
| `numpy`              | ≥1.24.0  | Numerical array operations                          |
| `python-stac-client` | ≥0.7.0   | STAC API client for Planetary Computer              |

### Optional Dependencies
- `pydantic` → Included with FastAPI; used for request validation
- `requests` → For HTTP calls to external services
- `python-multipart` → File upload support (unused in current implementation)

### Installation
All dependencies are managed in `requirement.txt`. Install with:
```bash
pip install -r back-end/app/requirement.txt
```

---

## Advanced Usage

### Custom Satellite Sources
Currently, the system uses Planetary Computer's STAC API for Sentinel-2. To switch to different imagery sources:

1. Modify `satellite_fetch.py`:
   - Change STAC API endpoint (currently: `https://planetarycomputer.microsoft.com/api/stac/v1`)
   - Update band numbers (currently Red=B04, NIR=B08 for Sentinel-2)

2. Update CRS handling if using imagery with different projections

### Sensitivity Tuning

**For Very Subtle Deforestation:**
- Set `threshold = 0.1` in POST request
- Decrease vegetation loss sensitivity

**For Noisy/Cloud-Covered Imagery:**
- Set `threshold = 0.3` or higher
- Increases specificity, may miss small incidents

**For Small Area-of-Interest (AOI):**
- Use `min_area_ha = 0.001` (internal param, modify in `utils_geo.py`)
- Allows detection of smaller deforestation patches

### Extending the Pipeline

To add custom post-processing steps:

1. Import required modules in `main.py`:
   ```python
   from ndvi_pipeline import compute_ndvi_from_separate_bands
   ```

2. Modify the background task in `main.py` to call custom functions:
   ```python
   @app.background_task
   async def run_analysis(bbox, date_t0, date_t1, threshold):
       # existing code...
       custom_result = my_custom_filter(polygons)
       # ...
   ```

3. Return modified results via existing endpoints

---

## Algorithm Deep Dive

### NDVI Formulation
The Normalized Difference Vegetation Index (NDVI) measures vegetation health:

$$NDVI = \frac{NIR - RED}{NIR + RED + \epsilon}$$

- **NIR (Band 8)**: Near-Infrared reflectance (0–1.0)
- **RED (Band 4)**: Red-channel reflectance (0–1.0)
- **ε**: Small constant (e.g., 1e-8) to prevent division by zero
- **Result Range**: [-1, 1] where positive values indicate vegetation

### Change Detection
The system detects vegetation loss by comparing NDVI at two time points:

$$\Delta NDVI = NDVI_{t0} - NDVI_{t1}$$

- Positive Δ indicates vegetation decreased (potential deforestation)
- Threshold-based mask: `Δ > threshold` → foreground (deforested)

### Otsu's Adaptive Thresholding
When fixed threshold yields zero incidents, Otsu's method automatically finds the optimal threshold:

$$\sigma^2_B = \max_{i} p_1(i) \cdot p_2(i) \cdot [\mu_1(i) - \mu_2(i)]^2$$

- Maximizes between-class variance
- Separates deforested (dark) from non-deforested (bright) pixels
- Effective for images with bimodal histograms

### Morphological Cleaning
Binary opening operation reduces noise:

$$\text{open}(A) = \text{dilate}(\text{erode}(A))$$

- **Erode**: Removes small isolated pixels (< radius)
- **Dilate**: Restores object boundaries
- Net effect: removes noise while preserving large objects

---

## Testing & Validation

### Manual Test Request
Use `curl` or Postman to test the API:

```bash
curl -X POST "http://127.0.0.1:8000/api/analyze" \
  -H "Content-Type: application/json" \
  -d '{
    "bbox": [-51.4, -15.8, -51.3, -15.7],
    "date_t0": "2023-01-01",
    "date_t1": "2023-12-31",
    "threshold": 0.2
  }'
```

Expected response:
```json
{
  "task_id": "some_uuid",
  "status": "queued",
  "message": "Analysis task queued successfully"
}
```

Then poll status:
```bash
curl "http://127.0.0.1:8000/task/{task_id}"
```

### Example Use Cases

**1. Detect Agricultural Land Conversion**
- bbox: Farm boundaries in Brazil
- date_t0: Start of previous harvest season
- date_t1: Current date
- threshold: 0.15 (sensitive to land-use changes)

**2. Monitor Illegal Logging**
- bbox: Protected forest area
- date_t0: 3 months ago
- date_t1: Today
- threshold: 0.2 (standard)

**3. Track Climate Impact**
- bbox: Susceptible region (dry season)
- date_t0: 1 year ago
- date_t1: 1 year later
- threshold: 0.25 (filter seasonal variations)

---

## Known Limitations

1. **Cloud Cover**: Sentinel-2 imagery filters clouds <30% by default. Heavy cloud cover may require manual date selection.
2. **Temporal Resolution**: Sentinel-2 revisit time is 5 days (Europe) to 10 days (tropics) at equator; results depend on image availability.
3. **Small Patches**: Polygons ~0.01 ha may have high false-positive rates; use `min_area_ha=0.1` for greater confidence.
4. **Homogeneous Vegetation**: Dense forests with uniform spectral signature may not show sufficient NDVI change; consider wider time windows.
5. **Shadowing**: Topographic shadows or cloud shadows can be mistaken for vegetation loss; increases false positives in mountainous areas.

---

## Future Enhancements

- [ ] Multi-temporal trend analysis (month-wise loss trajectory)
- [ ] Integration with Sentinel-1 SAR imagery (all-weather capability)
- [ ] Automated date optimization (find images with minimal cloud cover)
- [ ] WebSocket support for real-time progress streaming
- [ ] Batch processing (submit multiple AOIs in single request)
- [ ] Confidence/uncertainty quantification per polygon
- [ ] Integration with change detection models (ML-based)

---

## Contributing

Contributions are welcome! To contribute:

1. Fork the repository
2. Create a feature branch: `git checkout -b feature/my-enhancement`
3. Commit changes: `git commit -m "Add description"`
4. Push to branch: `git push origin feature/my-enhancement`
5. Create Pull Request with detailed description

---

## Citation

If you use this deforestation monitoring system in your research, please cite:

```bibtex
@software{deforestation_monitoring_2024,
  title={Deforestation Monitoring Backend - NDVI-diff Pipeline},
  author={Your Name},
  year={2024},
  url={https://github.com/yourusername/deforestation}
}
```

---

## License

This project is licensed under the **MIT License** - see [LICENSE](./LICENSE) file for details.

---

## Support & Issues

For bug reports, feature requests, or questions:
1. Check existing [GitHub Issues](https://github.com/yourusername/deforestation/issues)
2. Create new issue with:
   - Clear title and description
   - Steps to reproduce (if bug)
   - Expected vs. actual behavior
   - Backend logs (if applicable)
3. For security issues, email privately instead of creating public issue

---

## Acknowledgments

- **Planetary Computer**: Real-time Sentinel-2 satellite imagery via STAC API
- **Scikit-image**: Morphological operations and Otsu thresholding
- **GeoPandas & Rasterio**: Geospatial data handling
- **FastAPI**: Modern Python web framework
