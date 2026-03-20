# utils_geo.py
import json
import geopandas as gpd
import rasterio.features
from shapely.geometry import shape
from datetime import datetime
from pathlib import Path

def raster_mask_to_polygons(mask_arr, transform, crs, min_area_ha=0.01):
    """
    Convert binary mask (numpy 0/1) into GeoDataFrame of polygons.
    - transform: affine transform from raster profile
    - crs: coordinate reference system (e.g., 'EPSG:32644' or src.crs)
    - min_area_ha: minimum polygon area in hectares (filter)
    """
    results = []
    for geom, val in rasterio.features.shapes(mask_arr.astype('uint8'), transform=transform):
        if val == 1:
            poly = shape(geom)
            results.append(poly)
    if len(results) == 0:
        return gpd.GeoDataFrame(columns=['geometry']), 0

    gdf = gpd.GeoDataFrame(geometry=results, crs=crs)
    # area in square meters using projected CRS; if crs is geographic (lon/lat), convert to metric first
    # For simplicity, we compute area in crs units; if crs.is_geographic, convert to EPSG:3857 temporarily
    try:
        # compute area in m^2 if CRS supports (proj)
        gdf['area_m2'] = gdf.geometry.to_crs(epsg=3857).area
    except Exception:
        gdf['area_m2'] = gdf.geometry.area
    gdf['area_ha'] = gdf['area_m2'] / 10000.0
    # filter small polygons
    gdf = gdf[gdf['area_ha'] >= min_area_ha].copy()
    gdf.reset_index(drop=True, inplace=True)
    return gdf, len(gdf)

def save_geojson(gdf, out_path, props=None):
    """
    Save GeoDataFrame as GeoJSON with optional properties (dict).
    """
    if props:
        for k, v in props.items():
            gdf[k] = v
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    gdf.to_file(out_path, driver='GeoJSON')
    return out_path