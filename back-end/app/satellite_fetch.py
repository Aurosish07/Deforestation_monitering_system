# satellite_fetch.py
"""
Satellite data acquisition layer using Microsoft Planetary Computer.
Queries the STAC API for Sentinel-2 L2A scenes, downloads Red (B04) and NIR (B08)
bands clipped to a bounding box, and saves them as local GeoTIFFs.
"""
import logging
from pathlib import Path
from datetime import datetime, timedelta

import numpy as np
import rasterio
from rasterio.windows import from_bounds
import pystac_client
import planetary_computer
from pyproj import Transformer

logger = logging.getLogger(__name__)

# Planetary Computer STAC endpoint
PC_STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1"

# Sentinel-2 L2A collection ID
COLLECTION = "sentinel-2-l2a"

# Band asset keys for Sentinel-2 L2A on Planetary Computer
BAND_RED = "B04"   # Red band (10m)
BAND_NIR = "B08"   # NIR band (10m)
BAND_GREEN = "B03" # Green band for preview
BAND_BLUE = "B02"  # Blue band for preview

# Minimum bbox span in degrees (~1km) to avoid sub-pixel requests
MIN_BBOX_SPAN = 0.01


def _pad_bbox(bbox: list[float]) -> list[float]:
    """Ensure bbox has a minimum span of ~1km in each direction."""
    w, s, e, n = bbox
    if abs(e - w) < MIN_BBOX_SPAN:
        mid = (w + e) / 2
        w, e = mid - MIN_BBOX_SPAN / 2, mid + MIN_BBOX_SPAN / 2
    if abs(n - s) < MIN_BBOX_SPAN:
        mid = (s + n) / 2
        s, n = mid - MIN_BBOX_SPAN / 2, mid + MIN_BBOX_SPAN / 2
    return [w, s, e, n]


def _reproject_bbox(bbox_4326: list[float], target_crs) -> list[float]:
    """
    Reproject a [west, south, east, north] bbox from EPSG:4326 to the target CRS.
    This is critical because Sentinel-2 COGs are stored in UTM projection.
    """
    transformer = Transformer.from_crs("EPSG:4326", target_crs, always_xy=True)
    x_min, y_min = transformer.transform(bbox_4326[0], bbox_4326[1])
    x_max, y_max = transformer.transform(bbox_4326[2], bbox_4326[3])
    return [min(x_min, x_max), min(y_min, y_max), max(x_min, x_max), max(y_min, y_max)]


def search_sentinel2(bbox: list[float], target_date: str, max_cloud: int = 30, 
                     search_days: int = 30) -> dict | None:
    """
    Search Planetary Computer for the best Sentinel-2 L2A scene.
    
    Args:
        bbox: [west, south, east, north] in EPSG:4326
        target_date: "YYYY-MM-DD" center date to search around
        max_cloud: Maximum cloud cover percentage
        search_days: Number of days before/after target_date to search
        
    Returns:
        Signed STAC item dict, or None if nothing found.
    """
    dt = datetime.strptime(target_date, "%Y-%m-%d")
    start = (dt - timedelta(days=search_days)).strftime("%Y-%m-%d")
    end = (dt + timedelta(days=search_days)).strftime("%Y-%m-%d")
    date_range = f"{start}/{end}"
    
    logger.info(f"STAC search: bbox={bbox}, dates={date_range}, cloud<={max_cloud}%")
    
    catalog = pystac_client.Client.open(
        PC_STAC_URL,
        modifier=planetary_computer.sign_inplace
    )
    
    search = catalog.search(
        collections=[COLLECTION],
        bbox=bbox,
        datetime=date_range,
        query={"eo:cloud_cover": {"lt": max_cloud}},
        sortby=[{"field": "properties.eo:cloud_cover", "direction": "asc"}],
        max_items=5
    )
    
    items = list(search.items())
    
    if not items:
        logger.warning(f"No scenes found for bbox={bbox}, dates={date_range}")
        return None
    
    best = items[0]
    cloud = best.properties.get("eo:cloud_cover", "?")
    logger.info(f"Best scene: {best.id}, cloud_cover={cloud}%, date={best.datetime}")
    return best


def download_band(item, band_key: str, bbox: list[float], output_path: str) -> str:
    """
    Download a single band from a STAC item, clipped to the bounding box.
    
    Handles CRS reprojection: the bbox comes in as EPSG:4326 but Sentinel-2
    COGs are stored in UTM. We reproject the bbox to the COG's native CRS
    before computing the pixel window.
    """
    asset = item.assets[band_key]
    href = asset.href
    
    # Pad bbox to ensure minimum size
    bbox = _pad_bbox(bbox)
    
    logger.info(f"Downloading {band_key} from {href[:80]}...")
    
    with rasterio.open(href) as src:
        # CRITICAL: Reproject bbox from EPSG:4326 to the COG's native CRS (UTM)
        native_bbox = _reproject_bbox(bbox, src.crs)
        logger.info(f"  COG CRS: {src.crs}, reprojected bbox: {native_bbox}")
        
        # Calculate the pixel window in native CRS coordinates
        window = from_bounds(
            native_bbox[0], native_bbox[1], 
            native_bbox[2], native_bbox[3], 
            src.transform
        )
        
        # Round and clamp window to valid pixel range
        col_off = int(max(0, round(window.col_off)))
        row_off = int(max(0, round(window.row_off)))
        width = int(max(1, round(window.width)))
        height = int(max(1, round(window.height)))
        
        # Clamp to image dimensions
        width = min(width, src.width - col_off)
        height = min(height, src.height - row_off)
        
        if width <= 0 or height <= 0:
            raise ValueError(
                f"Band {band_key}: bbox does not overlap with this scene. "
                f"Scene bounds: {src.bounds}, requested bbox (native): {native_bbox}"
            )
        
        window = rasterio.windows.Window(col_off, row_off, width, height)
        logger.info(f"  Window: col={col_off}, row={row_off}, w={width}, h={height}")
        
        # Read only the windowed data
        data = src.read(1, window=window)
        
        # Build the output transform for the clipped region
        out_transform = src.window_transform(window)
        
        out_profile = src.profile.copy()
        out_profile.update({
            "driver": "GTiff",
            "height": data.shape[0],
            "width": data.shape[1],
            "count": 1,
            "transform": out_transform
        })
        
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        with rasterio.open(output_path, "w", **out_profile) as dst:
            dst.write(data, 1)
    
    logger.info(f"Saved {band_key} → {output_path} ({data.shape[1]}x{data.shape[0]} px)")
    return output_path


def make_rgb_preview(item, bbox: list[float], output_path: str, scale: float = 0.5) -> str | None:
    """
    Create an RGB preview PNG from B04/B03/B02 bands for the sidebar slider.
    """
    try:
        from PIL import Image

        bbox = _pad_bbox(bbox)

        bands = []
        for bk in [BAND_RED, BAND_GREEN, BAND_BLUE]:
            asset = item.assets[bk]
            with rasterio.open(asset.href) as src:
                # Reproject bbox to COG's native CRS
                native_bbox = _reproject_bbox(bbox, src.crs)
                window = from_bounds(
                    native_bbox[0], native_bbox[1],
                    native_bbox[2], native_bbox[3],
                    src.transform
                )
                col_off = int(max(0, round(window.col_off)))
                row_off = int(max(0, round(window.row_off)))
                width = min(int(max(1, round(window.width))), src.width - col_off)
                height = min(int(max(1, round(window.height))), src.height - row_off)
                window = rasterio.windows.Window(col_off, row_off, width, height)
                band = src.read(1, window=window).astype("float32")
                bands.append(band)
        
        # Simple percentile stretch per band
        def stretch(arr):
            if arr.size == 0:
                return np.zeros_like(arr, dtype="uint8")
            lo, hi = np.percentile(arr, (2, 98))
            arr = np.clip(arr, lo, hi)
            arr = (arr - lo) / (hi - lo + 1e-6)
            return (255 * arr).astype("uint8")
        
        r, g, b = [stretch(band) for band in bands]
        rgb = np.dstack([r, g, b])
        img = Image.fromarray(rgb)
        img = img.resize((int(img.width * scale), int(img.height * scale)))
        
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        img.save(output_path, format="PNG")
        logger.info(f"Preview saved → {output_path}")
        return output_path
    except Exception as e:
        logger.error(f"Preview generation failed: {e}")
        return None


def fetch_pair(bbox: list[float], date_t0: str, date_t1: str, 
               output_dir: str, max_cloud: int = 30) -> dict:
    """
    Orchestrator: fetch Red + NIR bands for two dates, plus RGB previews.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    
    # Search for scenes
    item_t0 = search_sentinel2(bbox, date_t0, max_cloud=max_cloud)
    if item_t0 is None:
        raise ValueError(f"No Sentinel-2 scene found for T0 date={date_t0} in bbox={bbox}. "
                         "Try a wider date range or different area.")
    
    item_t1 = search_sentinel2(bbox, date_t1, max_cloud=max_cloud)
    if item_t1 is None:
        raise ValueError(f"No Sentinel-2 scene found for T1 date={date_t1} in bbox={bbox}. "
                         "Try a wider date range or different area.")
    
    # Download Red and NIR bands for both dates
    t0_red = download_band(item_t0, BAND_RED, bbox, str(out / "t0_B04.tif"))
    t0_nir = download_band(item_t0, BAND_NIR, bbox, str(out / "t0_B08.tif"))
    t1_red = download_band(item_t1, BAND_RED, bbox, str(out / "t1_B04.tif"))
    t1_nir = download_band(item_t1, BAND_NIR, bbox, str(out / "t1_B08.tif"))
    
    # Generate RGB previews
    preview_t0 = make_rgb_preview(item_t0, bbox, str(out / "preview_t0.png"))
    preview_t1 = make_rgb_preview(item_t1, bbox, str(out / "preview_t1.png"))
    
    # Get the raster profile from the T0 red band for CRS/transform info
    with rasterio.open(t0_red) as src:
        t0_profile = dict(src.profile)
        t0_profile["transform"] = src.transform
        t0_profile["crs"] = src.crs
    
    return {
        "t0_red": t0_red,
        "t0_nir": t0_nir,
        "t1_red": t1_red,
        "t1_nir": t1_nir,
        "preview_t0": preview_t0,
        "preview_t1": preview_t1,
        "t0_profile": t0_profile,
        "t0_item": item_t0,
        "t1_item": item_t1
    }

