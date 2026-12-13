"""Validate the scoped clipboard image input and build Responses content parts."""

from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from dataclasses import dataclass
import hashlib
import re
import struct
from zlib import crc32

MODEL = 'gpt-6.2-sol'
MAX_COUNT = 3
MAX_SIDE = 1024
TOKENS_PER_IMAGE = 4096
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
JPEG_FRAMES = {0xC0, 0xC1, 0xC2}
PNG_DEPTHS = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8}, 4: {8, 16}, 6: {8, 16}}


@dataclass(frozen=True, slots=True)
class ImageInput:
    media_type: str
    data: str
    bytes_count: int
    width: int
    height: int
    sha256: str

    def metadata(self):
        return {'mediaType': self.media_type, 'bytes': self.bytes_count, 'width': self.width,
                'height': self.height, 'sha256': self.sha256}


def _png_dimensions(raw):
    if not raw.startswith(PNG_SIGNATURE):
        return None
    offset = 8
    image_data = False
    dimensions = None
    while offset + 12 <= len(raw):
        length, chunk = struct.unpack_from('>I4s', raw, offset)
        payload = offset + 8
        end = payload + length
        if end + 4 > len(raw) or not re.fullmatch(rb'[A-Za-z]{4}', chunk):
            return None
        if crc32(raw[offset + 4:end]) != struct.unpack_from('>I', raw, end)[0]:
            return None
        if offset == 8:
            if chunk != b'IHDR' or length != 13:
                return None
            width, height, depth, color, compression, filter_mode, interlace = struct.unpack_from('>IIBBBBB', raw, payload)
            if depth not in PNG_DEPTHS.get(color, ()) or compression or filter_mode or interlace not in (0, 1):
                return None
            dimensions = (width, height)
        elif chunk in (b'IHDR', b'acTL', b'fcTL', b'fdAT'):
            return None
        elif chunk == b'IDAT':
            image_data = image_data or length > 0
        elif chunk == b'IEND':
            return dimensions if length == 0 and end + 4 == len(raw) and image_data else None
        offset = end + 4
    return None


def _jpeg_dimensions(raw):
    if not raw.startswith(b'\xff\xd8') or not raw.endswith(b'\xff\xd9'):
        return None
    offset = 2
    dimensions = None
    while offset + 4 < len(raw):
        if raw[offset] != 0xFF:
            return None
        while offset < len(raw) and raw[offset] == 0xFF:
            offset += 1
        if offset + 3 > len(raw):
            return None
        marker = raw[offset]
        offset += 1
        length = struct.unpack_from('>H', raw, offset)[0]
        end = offset + length
        if length < 2 or end > len(raw) - 2:
            return None
        if marker in JPEG_FRAMES:
            if dimensions is not None or length < 11 or raw[offset + 2] != 8:
                return None
            components = raw[offset + 7]
            if components not in (1, 3, 4) or length != 8 + 3 * components:
                return None
            height, width = struct.unpack_from('>HH', raw, offset + 3)
            dimensions = (width, height)
        elif marker == 0xDA:
            return dimensions if length >= 8 and end < len(raw) - 2 else None
        offset = end
    return None


def validate_images(request, config):
    if 'images' not in request:
        return ()
    values = request['images']
    if not isinstance(values, list) or not values:
        raise ValueError('runtime_image_invalid')
    max_bytes = min(48 * 1024, config['maxInputBytes'] // 4)
    if (request['model'] != MODEL or MODEL not in config['prices'] or config['scope'] != 'project8-context-read'
            or not all(config.get(key) for key in ('readTool', 'contextSelection', 'sessionPayload', 'workspaceTools', 'workspaceOrigin'))
            or any(config.get(key) for key in ('selectedWork', 'continuation', 'reviewReasoningEffort', 'reviewProfile'))
            or max_bytes < 1024):
        raise ValueError('runtime_image_unavailable')
    if len(values) > MAX_COUNT:
        raise ValueError('runtime_image_limit')
    remaining = max_bytes
    images = []
    for value in values:
        if not isinstance(value, dict) or set(value) != {'mediaType', 'data'}:
            raise ValueError('runtime_image_invalid')
        media_type, encoded = value['mediaType'], value['data']
        if media_type not in ('image/png', 'image/jpeg') or not isinstance(encoded, str) or not encoded:
            raise ValueError('runtime_image_invalid')
        if len(encoded) > 4 * ((remaining + 2) // 3):
            raise ValueError('runtime_image_limit')
        try:
            raw = b64decode(encoded, validate=True)
        except (Base64Error, ValueError) as error:
            raise ValueError('runtime_image_invalid') from error
        if b64encode(raw).decode('ascii') != encoded:
            raise ValueError('runtime_image_invalid')
        remaining -= len(raw)
        if remaining < 0:
            raise ValueError('runtime_image_limit')
        dimensions = _png_dimensions(raw) if media_type == 'image/png' else _jpeg_dimensions(raw)
        if dimensions is None or not all(dimensions):
            raise ValueError('runtime_image_invalid')
        width, height = dimensions
        if max(width, height) > MAX_SIDE:
            raise ValueError('runtime_image_limit')
        images.append(ImageInput(media_type, encoded, len(raw), width, height, hashlib.sha256(raw).hexdigest()))
    return tuple(images)


def user_content(text, images):
    if not images:
        return text
    return [
        {'type': 'input_text', 'text': text},
        *[{'type': 'input_image', 'image_url': f'data:{image.media_type};base64,{image.data}', 'detail': 'auto'}
          for image in images],
    ]


def token_allowance(images):
    # 1024px per side is at most 1024 32px patches. Reserve four times that.
    return len(images) * TOKENS_PER_IMAGE
