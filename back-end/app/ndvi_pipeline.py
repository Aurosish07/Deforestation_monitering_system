# ndvi_pipeline.py
import numpy as np
import rasterio
from rasterio.enums import Resampling
from skimage import morphology
from skimage.filters import threshold_otsu

def read_band(tif_path, band_index):
    """Read single band (1-based index) and return float32 array and profile."""
    with rasterio.open(tif_path) as src:
        band = src.read(band_index).astype('float32')
        profile = src.profile
    return band, profile

def compute_ndvi_from_bands(nir, red, eps=1e-6):
    """NDVI calculation: (NIR - RED) / (NIR + RED)"""
    return (nir - red) / (nir + red + eps)

def compute_ndvi_stack(tif_path, red_idx=4, nir_idx=8):
    """
    Read RED and NIR bands (default Sentinel-2 indices: red=4, nir=8).
    Returns ndvi array and raster profile.
    """
    with rasterio.open(tif_path) as src:
        # adjust band indexes if your TIFF uses different ordering
        red = src.read(red_idx).astype('float32')
        nir = src.read(nir_idx).astype('float32')
        profile = src.profile
    ndvi = compute_ndvi_from_bands(nir, red)
    return ndvi, profile

def ndvi_diff_mask(ndvi0, ndvi1, method='threshold', threshold=0.2):
    """
    Create a binary mask of likely loss: ndvi0 - ndvi1 > threshold
    - method options: 'fixed' (use fixed threshold param), 'otsu' (auto threshold)
    """
    diff = ndvi0 - ndvi1
    if method == 'otsu':
        # use Otsu on positive diffs to pick threshold automatically
        positives = diff[diff > 0]
        if positives.size == 0:
            return np.zeros_like(diff, dtype=bool)
        t = threshold_otsu(positives)
    else:
        t = threshold
    mask = diff > t
    return mask.astype('uint8'), diff, t  # return also diff and threshold used

def postprocess_mask(binary_mask, min_area_pixels=64, open_radius=2):
    """
    Morphological cleanup:
     - remove small objects of size < min_area_pixels
     - binary opening to smooth edges
    """
    cleaned = morphology.remove_small_objects(binary_mask.astype(bool), min_size=min_area_pixels)
    # binary opening (erosion then dilation) to remove noise (use morphological disk effect via binary_opening)
    cleaned = morphology.binary_opening(cleaned, morphology.disk(open_radius))
    return cleaned.astype('uint8')