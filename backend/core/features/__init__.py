"""Bốn bộ mô tả: HOG (spatial), HSV vùng (spatial), RootSIFT-VLAD (rootsift), Gabor (texture)."""
from .extractor import EXTRA_EXTRACTORS, extract_features, extract_hog, extract_spatial_hsv

__all__ = ["EXTRA_EXTRACTORS", "extract_features", "extract_hog", "extract_spatial_hsv"]
