# main.py
import uvicorn
from fastapi import FastAPI, UploadFile, File, BackgroundTasks, HTTPException, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse
from pathlib import Path
import uuid, time, logging, json
from ndvi_pipeline import (
    compute_ndvi_stack,
    compute_ndvi_from_separate_bands,
    ndvi_diff_mask,
    postprocess_mask,
)
from utils_geo import raster_mask_to_polygons, save_geojson
from satellite_fetch import fetch_pair
from PIL import Image
import numpy as np
import rasterio
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class AnalyzeRequestCoords(BaseModel):
    bbox: list[float]
    date_t0: str
    date_t1: str
    threshold: float = 0.2


BASE = Path(__file__).parent
STORAGE = BASE / "storage"
INPUTS = STORAGE / "inputs"
PREVIEWS = STORAGE / "previews"
INCIDENTS = STORAGE / "incidents"
for p in (INPUTS, PREVIEWS, INCIDENTS):
    p.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="NDVI-diff Deforestation Backend")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory index of tasks
INCIDENT_INDEX = {}


def run_satellite_pipeline(
    task_id: str,
    bbox: list[float],
    date_t0: str,
    date_t1: str,
    threshold: float = 0.2,
    min_area_ha: float = 0.01,
):
    """
    Background worker: fetches real Sentinel-2 data from Planetary Computer,
    runs NDVI-diff pipeline, and saves GeoJSON results.
    """
    start = time.time()
    task_dir = INPUTS / task_id

    try:
        # Step 1: Fetch satellite imagery from Planetary Computer
        INCIDENT_INDEX[task_id]["status"] = "processing"
        INCIDENT_INDEX[task_id]["stage"] = "Fetching satellite imagery..."
        logger.info(f"[{task_id}] Fetching Sentinel-2 data from Planetary Computer...")

        sat_data = None
        last_fetch_error = None
        for attempt in range(1, 4):
            try:
                INCIDENT_INDEX[task_id][
                    "stage"
                ] = f"Fetching satellite imagery... (attempt {attempt}/3)"
                sat_data = fetch_pair(
                    bbox, date_t0, date_t1, str(task_dir), max_cloud=30
                )
                break
            except Exception as fetch_err:
                last_fetch_error = fetch_err
                logger.warning(
                    f"[{task_id}] Satellite fetch attempt {attempt}/3 failed: {fetch_err}"
                )
                if attempt < 3:
                    time.sleep(2 * attempt)

        if sat_data is None:
            raise RuntimeError(
                f"Satellite data fetch failed after 3 attempts: {last_fetch_error}"
            )

        # Step 2: Compute NDVI for both dates using separate Red/NIR band files
        INCIDENT_INDEX[task_id]["stage"] = "Computing NDVI..."
        logger.info(f"[{task_id}] Computing NDVI for T0 and T1...")

        ndvi0, prof0 = compute_ndvi_from_separate_bands(
            sat_data["t0_red"], sat_data["t0_nir"]
        )
        ndvi1, prof1 = compute_ndvi_from_separate_bands(
            sat_data["t1_red"], sat_data["t1_nir"]
        )

        # Step 3: Compute NDVI difference mask
        INCIDENT_INDEX[task_id]["stage"] = "Computing vegetation loss mask..."
        logger.info(
            f"[{task_id}] Computing NDVI difference mask (threshold={threshold})..."
        )

        mask_raw, diff, used_threshold = ndvi_diff_mask(
            ndvi0, ndvi1, method="fixed", threshold=threshold
        )

        # Dynamic cleanup: keep small-but-meaningful change patches for small AOIs.
        h, w = mask_raw.shape
        dynamic_min_pixels = max(4, int((h * w) * 0.0015))
        mask_clean = postprocess_mask(
            mask_raw, min_area_pixels=dynamic_min_pixels, open_radius=1
        )

        # Step 4: Polygonize the mask into GeoJSON
        INCIDENT_INDEX[task_id]["stage"] = "Polygonizing results..."
        logger.info(f"[{task_id}] Polygonizing deforestation mask...")

        gdf, n = raster_mask_to_polygons(
            mask_clean, prof0["transform"], prof0["crs"], min_area_ha=min_area_ha
        )

        # Fallback: if fixed threshold produced no polygons, retry with adaptive Otsu threshold.
        if n == 0:
            logger.info(
                f"[{task_id}] No polygons from fixed threshold; retrying with adaptive Otsu threshold..."
            )
            mask_otsu_raw, _, otsu_threshold = ndvi_diff_mask(
                ndvi0, ndvi1, method="otsu", threshold=threshold
            )
            mask_otsu_clean = postprocess_mask(
                mask_otsu_raw,
                min_area_pixels=max(2, dynamic_min_pixels // 2),
                open_radius=1,
            )
            gdf_otsu, n_otsu = raster_mask_to_polygons(
                mask_otsu_clean,
                prof0["transform"],
                prof0["crs"],
                min_area_ha=max(0.001, min_area_ha / 2),
            )
            if n_otsu > 0:
                gdf, n = gdf_otsu, n_otsu
                mask_clean = mask_otsu_clean
                used_threshold = float(otsu_threshold)
                logger.info(
                    f"[{task_id}] Adaptive threshold recovered {n} incident(s), threshold={used_threshold:.4f}"
                )

        # Compute an estimated total loss area directly from raster mask (independent of polygon filtering).
        pixel_area_m2 = abs(float(prof0["transform"].a) * float(prof0["transform"].e))
        total_loss_ha = float(mask_clean.sum() * pixel_area_m2 / 10000.0)

        # Step 5: Save GeoJSON
        incident_geojson_path = INCIDENTS / f"{task_id}_incidents.geojson"
        if n > 0:
            props = {
                "task_id": task_id,
                "created_at": time.time(),
                "threshold": float(used_threshold),
            }
            save_geojson(gdf, str(incident_geojson_path), props=props)
        else:
            empty = {"type": "FeatureCollection", "features": []}
            with open(incident_geojson_path, "w") as f:
                json.dump(empty, f)

        # Step 6: Copy satellite preview PNGs to the previews directory
        preview_t0 = PREVIEWS / f"{task_id}_t0.png"
        preview_t1 = PREVIEWS / f"{task_id}_t1.png"

        import shutil

        if sat_data["preview_t0"]:
            shutil.copy2(sat_data["preview_t0"], str(preview_t0))
        if sat_data["preview_t1"]:
            shutil.copy2(sat_data["preview_t1"], str(preview_t1))

        elapsed = time.time() - start
        logger.info(
            f"[{task_id}] Pipeline complete: {n} incidents detected, est_loss={total_loss_ha:.4f} ha in {elapsed:.1f}s"
        )

        INCIDENT_INDEX[task_id].update(
            {
                "status": "done",
                "n_incidents": n,
                "total_loss_ha": total_loss_ha,
                "geojson": str(incident_geojson_path),
                "preview_t0": str(preview_t0) if preview_t0.exists() else None,
                "preview_t1": str(preview_t1) if preview_t1.exists() else None,
                "runtime_s": elapsed,
                "stage": "Complete",
            }
        )

    except Exception as e:
        elapsed = time.time() - start
        logger.error(f"[{task_id}] Pipeline failed after {elapsed:.1f}s: {e}")
        INCIDENT_INDEX[task_id].update(
            {
                "status": "error",
                "error": str(e),
                "runtime_s": elapsed,
                "stage": "Failed",
            }
        )


@app.post("/api/analyze")
async def analyze_area(req: AnalyzeRequestCoords, background: BackgroundTasks):
    """
    Real satellite analysis endpoint.
    Accepts bbox + dates, fetches Sentinel-2 imagery from Planetary Computer,
    runs NDVI-diff pipeline, and returns results via polling.
    """
    uid = uuid.uuid4().hex

    if len(req.bbox) != 4:
        raise HTTPException(
            status_code=400, detail="bbox must be [west, south, east, north]"
        )

    w, s, e, n = req.bbox
    
    # Auto-correct if user drew box from right-to-left or top-to-bottom
    w, e = min(w, e), max(w, e)
    s, n = min(s, n), max(s, n)
    req.bbox = [w, s, e, n]
    
    if not (-180 <= w <= 180 and -180 <= e <= 180):
        raise HTTPException(
            status_code=400,
            detail=f"Longitude values must be between -180 and 180. Got west={w}, east={e}",
        )
    if not (-90 <= s <= 90 and -90 <= n <= 90):
        raise HTTPException(
            status_code=400,
            detail=f"Latitude values must be between -90 and 90. Got south={s}, north={n}",
        )
    if w >= e or s >= n:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid bbox calculation. Got [{w}, {s}, {e}, {n}]",
        )

    INCIDENT_INDEX[uid] = {
        "status": "queued",
        "task_id": uid,
        "bbox": req.bbox,
        "date_t0": req.date_t0,
        "date_t1": req.date_t1,
        "stage": "Queued for processing",
    }

    background.add_task(
        run_satellite_pipeline, uid, req.bbox, req.date_t0, req.date_t1, req.threshold
    )

    logger.info(
        f"Task {uid} queued: bbox={req.bbox}, dates={req.date_t0}/{req.date_t1}"
    )
    return {
        "task_id": uid,
        "status": "queued",
        "message": "Satellite analysis started.",
    }


@app.get("/task/{task_id}")
async def get_task(task_id: str):
    if task_id not in INCIDENT_INDEX:
        raise HTTPException(status_code=404, detail="Task not found")
    return INCIDENT_INDEX[task_id]


@app.get("/incidents/{task_id}")
async def get_incidents(task_id: str):
    if task_id not in INCIDENT_INDEX:
        raise HTTPException(status_code=404, detail="Task not found")
    entry = INCIDENT_INDEX[task_id]
    if entry.get("status") != "done":
        return entry
    geojson_path = entry.get("geojson")
    return FileResponse(geojson_path, media_type="application/geo+json")


@app.get("/preview/{task_id}/{which}")
async def get_preview(task_id: str, which: str):
    # which = 't0' or 't1'
    entry = INCIDENT_INDEX.get(task_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Task not found")
    p = entry.get(f"preview_{which}")
    if not p:
        raise HTTPException(status_code=404, detail="Preview not found")
    return FileResponse(p, media_type="image/png")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
