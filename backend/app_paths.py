"""Keep immutable application resources separate from per-user operational data."""
import os
from pathlib import Path

RESOURCE_ROOT = Path(__file__).resolve().parent.parent


def desktop_mode():
    return os.getenv('VISIONWARDEN_DESKTOP') == '1'


def data_root():
    if desktop_mode():
        # Internal validation override; never point a release at developer data.
        override = os.getenv('VISIONWARDEN_DATA_DIR')
        if override:
            return Path(override).absolute()
        local = os.getenv('LOCALAPPDATA')
        if not local:
            raise RuntimeError('No se encontró el directorio de datos de Windows')
        return Path(local)/'VisionWarden'
    return RESOURCE_ROOT/'data_visionwarden'


def credential_service(kind):
    base = f'VisionWarden.{kind}'
    if desktop_mode():
        base += '.Desktop'
        profile = os.getenv('VISIONWARDEN_VALIDATION_PROFILE', '')
        if profile:
            import re
            if not re.fullmatch('[a-f0-9]{32}', profile):
                raise RuntimeError('Perfil de validación inválido')
            base += '.'+profile
    return base
