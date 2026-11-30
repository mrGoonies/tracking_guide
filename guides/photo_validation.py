"""Validación y normalización compartida de evidencia fotográfica."""

import io
import os

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image, ImageOps, UnidentifiedImageError


MAX_PHOTO_MB = 25
MAX_PHOTO_SIZE = MAX_PHOTO_MB * 1024 * 1024
MAX_EVIDENCE_PHOTOS = 5
ALLOWED_IMAGE_FORMATS = {'JPEG', 'PNG', 'WEBP', 'HEIF'}
HEIF_FORMAT = 'HEIF'
HEIC_NAME_SUFFIXES = ('.heic', '.heif')
HEIC_MIME_TYPES = {
    'image/heic',
    'image/heif',
    'image/heic-sequence',
    'image/heif-sequence',
    'image/x-heic',
    'image/x-heif',
}
HEIC_CONVERSION_ERROR = (
    'No pudimos convertir la foto HEIC. Intenta subirla como JPG.'
)
INVALID_IMAGE_ERROR = 'Una de las fotos no contiene una imagen válida.'


def evidence_label(state):
    if state == 'rechazada':
        return 'evidencia del rechazo'
    return 'evidencia de la entrega'


def _validate_image(uploaded_file, label):
    errors = []
    if uploaded_file.size > MAX_PHOTO_SIZE:
        errors.append(f'{label} supera el máximo de {MAX_PHOTO_MB} MB.')

    try:
        uploaded_file.seek(0)
        image = Image.open(uploaded_file)
        image.verify()
        # El MIME informado por el dispositivo puede no coincidir con el
        # contenido (p. ej. image/jpg o application/octet-stream).
        if image.format not in ALLOWED_IMAGE_FORMATS:
            errors.append(f'{label} debe ser una imagen JPG, PNG, WEBP o HEIC.')
    except (UnidentifiedImageError, OSError, SyntaxError):
        errors.append(f'{label} no contiene una imagen válida.')
    finally:
        uploaded_file.seek(0)

    return errors


def _looks_like_heic(uploaded_file):
    name = (getattr(uploaded_file, 'name', '') or '').lower()
    content_type = (
        getattr(uploaded_file, 'content_type', '') or ''
    ).lower()
    return (
        name.endswith(HEIC_NAME_SUFFIXES)
        or content_type in HEIC_MIME_TYPES
    )


def normalize_photo(uploaded_file):
    """
    Convierte HEIC/HEIF a JPEG para que el archivo almacenado sea visible en
    cualquier navegador y pueda procesarse como PDF.

    Devuelve (archivo, error). Los formatos ya soportados pasan sin cambios.
    """
    try:
        uploaded_file.seek(0)
        image = Image.open(uploaded_file)
        if image.format != HEIF_FORMAT:
            return uploaded_file, None

        image = ImageOps.exif_transpose(image)
        if image.mode not in ('RGB', 'L'):
            image = image.convert('RGB')

        buffer = io.BytesIO()
        image.save(buffer, format='JPEG', quality=90, optimize=True)

        original_name = os.path.basename(
            getattr(uploaded_file, 'name', 'foto.heic')
        )
        name = os.path.splitext(original_name)[0] + '.jpg'
        return SimpleUploadedFile(
            name=name,
            content=buffer.getvalue(),
            content_type='image/jpeg',
        ), None
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
        Image.DecompressionBombError,
    ):
        if _looks_like_heic(uploaded_file):
            return None, HEIC_CONVERSION_ERROR
        return None, INVALID_IMAGE_ERROR
    finally:
        try:
            uploaded_file.seek(0)
        except (AttributeError, ValueError):
            pass


def normalize_photos(uploaded_files):
    """Normaliza una lista de archivos y devuelve también los errores."""
    normalized = []
    errors = []
    for uploaded_file in list(uploaded_files or []):
        photo, error = normalize_photo(uploaded_file)
        if error:
            errors.append(error)
        else:
            normalized.append(photo)
    return normalized, errors


def validate_required_evidence(state, guide_photos, evidence_photos):
    """
    Valida presencia, cantidad, tamaño y contenido real.

    Retorna errores separados para que cada interfaz indique exactamente qué
    categoría debe corregirse.
    """
    guide_photos = list(guide_photos or [])
    evidence_photos = list(evidence_photos or [])
    errors = {'foto_guia': [], 'fotos_evidencia': []}

    if len(guide_photos) == 0:
        errors['foto_guia'].append(
            'Falta la foto de la guía de despacho firmada.'
        )
    elif len(guide_photos) > 1:
        errors['foto_guia'].append(
            'Debes adjuntar exactamente una foto de la guía de despacho firmada.'
        )

    label = evidence_label(state)
    if len(evidence_photos) == 0:
        errors['fotos_evidencia'].append(
            f'Falta al menos una foto como {label}.'
        )
    elif len(evidence_photos) > MAX_EVIDENCE_PHOTOS:
        errors['fotos_evidencia'].append(
            f'Puedes adjuntar como máximo {MAX_EVIDENCE_PHOTOS} fotos de {label}.'
        )

    for photo in guide_photos:
        errors['foto_guia'].extend(
            _validate_image(photo, 'La foto de la guía')
        )
    for index, photo in enumerate(evidence_photos, start=1):
        errors['fotos_evidencia'].extend(
            _validate_image(photo, f'La foto de evidencia {index}')
        )

    return {field: messages for field, messages in errors.items() if messages}
