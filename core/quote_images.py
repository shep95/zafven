"""Safe image intake shared by quotes, chat vision and /imagine.

Decodes uploads with size and decompression-bomb limits and normalizes them to JPEG
for the vision model. Quote cards themselves are drawn by core/quoteimg.py.
"""
from __future__ import annotations

import io
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 20_000_000
MAX_QUOTE_CHARS = 700


class QuoteImageError(ValueError):
    pass


def decode_image(data: bytes):
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise QuoteImageError("Use an image no larger than 8 MB.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as source:
                if source.width * source.height > MAX_PIXELS:
                    raise QuoteImageError("That image is too large to process (20 million pixels maximum).")
                source.seek(0)  # Still frame for animated uploads.
                return ImageOps.exif_transpose(source).convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise QuoteImageError("I couldn't read that image. Try PNG, JPEG, WebP, or GIF.") from exc


def vision_image(data: bytes) -> bytes:
    image = decode_image(data)
    image.thumbnail((2000, 2000))
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=92)
    return output.getvalue()
