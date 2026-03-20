# main.py
import uvicorn
from fastapi import FastAPI, UploadFile, File, BackgroundTasks, HTTPException
from fastapi.responses import JSONResponse, FileResponse
from pathlib import Path
import uuid, time
from ndvi_pipeline import compute_ndvi_stack, ndvi_diff_mask, postprocess_mask
from utils_geo import raster_mask_to_polygons, save_geojson
from PIL import Image
import numpy as np
import rasterio

BASE = Path(__file__).parent
STORAGE = BASE / 'storage'
INPUTS = STORAGE / 'inputs'
PREVIEWS = STORAGE / 'previews'
INCIDENTS = STORAGE / 'incidents'
for p in (INPUTS, PREVIEWS, INCIDENTS):
    p.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="NDVI-diff Deforestation Backend")

# In-memory index of incidents (simple)
INCIDENT_INDEX = {}

def save_preview_png(tif_path, out_png, red_idx=4, green_idx=3, blue_idx=2, scale=1.0):
    """Save an RGB preview PNG for the tile using selected bands (simple stretch)."""
    with rasterio.open(tif_path) as src:
        r = src.read(red_idx).astype('float32')
        g = src.read(green_idx).astype('float32')
        b = src.read(blue_idx).astype('float32')
        # simple percentile stretch
        def stretch(x):
            lo, hi = np.percentile(x, (2,98))
            x = np.clip(x, lo, hi)
            x = (x - lo) / (hi - lo + 1e-6)
            return (255 * x).astype('uint8')
        rr, gg, bb = stretch(r), stretch(g), stretch(b)
        rgb = np.dstack([rr, gg, bb])
        img = Image.fromarray(rgb)
        img = img.resize((int(img.width*scale), int(img.height*scale)))
        img.save(out_png, format='PNG')

def run_ndvi_workflow(task_id, tif_t0, tif_t1, threshold=0.2, min_area_ha=0.01):
    """
    Synchronous worker that runs NDVI diff on two uploaded TIFFs and stores results.
    Stores preview PNGs and GeoJSON incident file.
    """
    start = time.time()
    try:
        ndvi0, prof0 = compute_ndvi_stack(tif_t0)
        ndvi1, prof1 = compute_ndvi_stack(tif_t1)
    except Exception as e:
        INCIDENT_INDEX[task_id] = {"status":"error", "error": str(e)}
        return

    # compute diff mask
    mask_raw, diff, used_threshold = ndvi_diff_mask(ndvi0, ndvi1, method='fixed', threshold=threshold)
    # postprocess
    mask_clean = postprocess_mask(mask_raw, min_area_pixels=64, open_radius=2)

    # polygonize and filter by area
    gdf, n = raster_mask_to_polygons(mask_clean, prof0['transform'], prof0['crs'], min_area_ha=min_area_ha)

    # save preview images (small) for slider
    preview_t0 = PREVIEWS / f"{task_id}_t0.png"
    preview_t1 = PREVIEWS / f"{task_id}_t1.png"
    try:
        save_preview_png(tif_t0, str(preview_t0), scale=0.25)
        save_preview_png(tif_t1, str(preview_t1), scale=0.25)
    except Exception:
        # non critical if preview fails
        pass

    incident_geojson_path = INCIDENTS / f"{task_id}_incidents.geojson"
    if n > 0:
        props = {"task_id": task_id, "created_at": time.time(), "threshold": float(used_threshold)}
        save_geojson(gdf, str(incident_geojson_path), props=props)
    else:
        # create empty geojson
        empty = {"type":"FeatureCollection","features":[]}
        with open(incident_geojson_path, 'w') as f:
            import json
            json.dump(empty, f)

    INCIDENT_INDEX[task_id] = {
        "status": "done",
        "task_id": task_id,
        "n_incidents": n,
        "geojson": str(incident_geojson_path),
        "preview_t0": str(preview_t0) if preview_t0.exists() else None,
        "preview_t1": str(preview_t1) if preview_t1.exists() else None,
        "runtime_s": time.time() - start
    }

@app.post("/infer")
async def infer_background(background: BackgroundTasks, 
                           t0: UploadFile = File(...), 
                           t1: UploadFile = File(...),
                           threshold: float = 0.2,
                           min_area_ha: float = 0.01):
    """
    Upload two GeoTIFF files (t0 before, t1 after). Returns a task_id. Processing runs in background.
    Query /task/{task_id} for result.
    """
    # save uploaded files
    uid = uuid.uuid4().hex
    t0_path = INPUTS / f"{uid}_t0.tif"
    t1_path = INPUTS / f"{uid}_t1.tif"
    with open(t0_path, "wb") as f:
        f.write(await t0.read())
    with open(t1_path, "wb") as f:
        f.write(await t1.read())
    INCIDENT_INDEX[uid] = {"status":"queued", "task_id": uid}
    # add background task
    background.add_task(run_ndvi_workflow, uid, str(t0_path), str(t1_path), threshold, min_area_ha)
    return {"task_id": uid, "status": "queued"}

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
    return FileResponse(geojson_path, media_type='application/geo+json')

@app.get("/preview/{task_id}/{which}")
async def get_preview(task_id: str, which: str):
    # which = 't0' or 't1'
    entry = INCIDENT_INDEX.get(task_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Task not found")
    p = entry.get(f"preview_{which}")
    if not p:
        raise HTTPException(status_code=404, detail="Preview not found")
    return FileResponse(p, media_type='image/png')

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)